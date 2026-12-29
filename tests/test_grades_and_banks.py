"""新增功能测试：成绩导出为 xlsx、questions 文件夹自动识别题库、导入=复制到 questions。

运行：set QT_QPA_PLATFORM=offscreen && python -m unittest tests.test_grades_and_banks -v
"""
from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

import app.grades as grades_module
from app.client_builder import client_expected_hash
from app.grades import (
    COLUMNS,
    STATUS_ANSWERING,
    STATUS_FINISHED,
    STATUS_REJECTED,
    STATUS_TIMEOUT,
    GradeRecord,
    read_back_rows,
    write_grades_xlsx,
)
from app.ui import MainWindow

SAMPLE_FILE = ROOT / "questions" / "信息技术基础(样例题目).json"
OTHER_FILE = ROOT / "questions" / "网络与安全(样例题目).json"


def _sample_questions() -> list[dict]:
    return json.loads(SAMPLE_FILE.read_text(encoding="utf-8"))


def _sample_answers(questions: list[dict], right: int) -> list[dict]:
    """构造作答：前 right 题答对，其余故意答错（选一个错误选项）。"""
    out = []
    for i, q in enumerate(questions):
        if i < right:
            ans = q["answer"]
        else:
            ans = next(o for o in q["options"] if o != q["answer"])
        out.append({"id": q["id"], "answer": ans})
    return out


class GradesXlsxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def _records(self) -> list[GradeRecord]:
        return [
            GradeRecord(seq=1, name="张三", ip="10.0.0.5", status=STATUS_FINISHED, score=15, correct=3, total=5,
                        points_per_question=5, progress="5/5", started_at=1766925600.0, submitted_at=1766925665.0,
                        elapsed_ms=65000, integrity="校验通过"),
            GradeRecord(seq=2, name="李四", ip="10.0.0.6", status=STATUS_TIMEOUT, score=0, correct=0, total=5,
                        points_per_question=5, progress="5/5", started_at=1766925600.0, submitted_at=1766925720.0,
                        elapsed_ms=120000, integrity="未校验"),
            GradeRecord(seq=3, name="王五", ip="10.0.0.7", status=STATUS_ANSWERING, total=5,
                        points_per_question=5, progress="2/5", started_at=1766925610.0, integrity="校验通过"),
            GradeRecord(seq=4, name="赵六", ip="10.0.0.8", status=STATUS_REJECTED, total=5,
                        points_per_question=5, progress="—", integrity="检测到篡改"),
        ]

    def test_write_and_read_back_full_table(self):
        when = datetime(2026, 12, 28, 20, 50, 0)
        out = self.dir / "成绩.xlsx"
        summary = write_grades_xlsx(out, self._records(), exported_at=when, title="信息技术基础(样例题目) · 考试成绩表")
        self.assertEqual(summary.path, out)
        self.assertEqual(summary.rows, 4)
        self.assertEqual(out.read_bytes()[:2], b"PK")  # xlsx 是 zip 容器
        wb = load_workbook(out)
        try:
            self.assertEqual(wb.sheetnames, ["成绩表"])
            ws = wb["成绩表"]
            headers = [c.value for c in ws[3]]
            self.assertEqual(headers, [name for _, name, _ in COLUMNS])
            # 需求：导出的成绩表不显示“状态”“测试进度”（也不应再有已交卷/已结束之类的状态统计）
            self.assertNotIn("状态", headers)
            self.assertNotIn("测试进度", headers)
            self.assertNotIn("进度", headers)
            self.assertEqual(len(headers), 11)
            self.assertEqual(headers, ["序号", "姓名", "客户端 IP", "分数", "答对题数", "总题数", "每题分数", "开始时间", "提交/结束时间", "用时", "客户端完整性校验"])
            self.assertEqual(ws["A1"].value, "信息技术基础(样例题目) · 考试成绩表")
            self.assertIn("2026-12-28 20:50:00", ws["A2"].value)
            self.assertIn("考生人数：4", ws["A2"].value)
            self.assertNotIn("已交卷", ws["A2"].value)
            self.assertNotIn("已结束", ws["A2"].value)
            self.assertEqual(ws.freeze_panes, "A4")
            self.assertEqual(ws.auto_filter.ref, "A3:K7")
            self.assertEqual(ws.max_row, 7)
            self.assertEqual(ws.max_column, 11)
            rows = read_back_rows(out)
            self.assertEqual(len(rows), 4)
            self.assertTrue(all(len(r) == 11 for r in rows))
            first = dict(zip(headers, rows[0]))
            self.assertEqual(first["序号"], 1)
            self.assertEqual(first["姓名"], "张三")
            self.assertEqual(first["客户端 IP"], "10.0.0.5")
            self.assertEqual(first["分数"], 15)
            self.assertEqual(first["答对题数"], 3)
            self.assertEqual(first["总题数"], 5)
            self.assertEqual(first["每题分数"], 5)
            self.assertEqual(first["用时"], "01:05")
            self.assertEqual(first["客户端完整性校验"], "校验通过")
            self.assertNotIn("客户端会话 ID", headers)
            self.assertEqual([dict(zip(headers, r))["客户端完整性校验"] for r in rows], ["校验通过", "未校验", "校验通过", "检测到篡改"])
            self.assertEqual(first["开始时间"], datetime.fromtimestamp(1766925600.0))
            self.assertEqual(first["提交/结束时间"], datetime.fromtimestamp(1766925665.0))
            # 分数/答对题数列是数值而不是文本，便于 Excel 求和/排序（移除状态/进度列后：分数在 D、答对在 E）
            self.assertEqual(ws["D4"].data_type, "n")
            self.assertEqual(ws["E4"].data_type, "n")
            # 超时：0 分、用时 02:00；表格里不出现“已超时”等状态文字
            second = dict(zip(headers, rows[1]))
            self.assertEqual((second["姓名"], second["分数"], second["用时"]), ("李四", 0, "02:00"))
            # 未交卷/被拒绝：没有分数、没有结束时间，用 — 占位
            for idx in (2, 3):
                row = dict(zip(headers, rows[idx]))
                self.assertEqual(row["分数"], "—")
                self.assertEqual(row["答对题数"], "—")
                self.assertIsNone(row["提交/结束时间"])
                self.assertEqual(row["用时"], "—")
            # 整个工作簿任何单元格都不应包含状态/进度文本
            all_text = "\n".join(str(v) for r in ws.iter_rows(values_only=True) for v in r if v is not None)
            for forbidden in ("已结束", "已超时", "答题中", "次数已用完", "已断开", "测试进度", "状态", "已拒绝（篡改）", "客户端会话 ID"):
                self.assertNotIn(forbidden, all_text, forbidden)
            # 表头样式：深蓝底、白色粗体
            self.assertTrue(ws["A3"].font.bold)
            self.assertEqual(ws["A3"].fill.fgColor.rgb[-6:], "1E40AF")
        finally:
            wb.close()

    def test_empty_records_writes_header_only(self):
        out = self.dir / "空.xlsx"
        summary = write_grades_xlsx(out, [], exported_at=datetime(2026, 1, 2, 3, 4, 5))
        self.assertEqual(summary.rows, 0)
        wb = load_workbook(out)
        try:
            ws = wb.active
            self.assertEqual(ws.max_row, 3)
            self.assertEqual(ws.max_column, len(COLUMNS))
            self.assertIsNone(ws.auto_filter.ref)
            self.assertIn("考生人数：0", ws["A2"].value)
        finally:
            wb.close()
        self.assertEqual(read_back_rows(out), [])

    def test_suffix_appended_when_missing(self):
        summary = write_grades_xlsx(self.dir / "没有后缀", self._records()[:1])
        self.assertEqual(summary.path.name, "没有后缀.xlsx")
        self.assertTrue(summary.path.is_file())
        self.assertFalse((self.dir / "没有后缀").exists())
        # 已带 .xlsx 不重复追加
        summary2 = write_grades_xlsx(self.dir / "已带后缀.XLSX", self._records()[:1])
        self.assertEqual(summary2.path.name, "已带后缀.XLSX")

    def test_special_names_stored_as_plain_text(self):
        tricky = ['=HYPERLINK("http://evil")', "+1+1", "-2+3", "@SUM(A1:A2)", "张三<script>"]
        recs = [
            GradeRecord(seq=i + 1, name=name, ip=f"10.0.0.{i + 1}", status=STATUS_FINISHED, score=5, correct=1,
                        total=1, points_per_question=5, progress="1/1", integrity="校验通过")
            for i, name in enumerate(tricky)
        ]
        out = self.dir / "特殊姓名.xlsx"
        write_grades_xlsx(out, recs)
        wb = load_workbook(out)
        try:
            ws = wb.active
            for i, name in enumerate(tricky):
                cell = ws.cell(row=4 + i, column=2)
                self.assertEqual(cell.value, name)
                self.assertEqual(cell.data_type, "s", name)  # 绝不能是公式 f
        finally:
            wb.close()
        self.assertEqual([r[1] for r in read_back_rows(out)], tricky)

    def test_failed_write_keeps_existing_file_and_leaves_no_temp(self):
        out = self.dir / "已存在.xlsx"
        out.write_bytes(b"OLD-CONTENT")
        with mock.patch.object(grades_module, "load_workbook", side_effect=OSError("simulated failure")):
            with self.assertRaises(OSError):
                write_grades_xlsx(out, self._records())
        self.assertEqual(out.read_bytes(), b"OLD-CONTENT")
        self.assertEqual([p.name for p in self.dir.iterdir()], ["已存在.xlsx"])

    def test_write_into_unwritable_location_raises_oserror(self):
        blocker = self.dir / "not_a_dir"
        blocker.write_text("x", encoding="utf-8")
        with self.assertRaises(OSError):
            write_grades_xlsx(blocker / "成绩.xlsx", self._records())

    def test_elapsed_formatting(self):
        cases = [(0, "00:00"), (999, "00:00"), (1000, "00:01"), (59_999, "00:59"), (60_000, "01:00"),
                 (3_599_000, "59:59"), (3_600_000, "60:00"), (None, "—"), (-5, "—")]
        for ms, want in cases:
            rec = GradeRecord(seq=1, name="a", ip="1.1.1.1", status=STATUS_FINISHED, elapsed_ms=ms)
            self.assertEqual(grades_module.build_rows([rec])[0][COLUMNS.index(("elapsed", "用时", 12))], want, ms)


class _QtCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([sys.argv[0]])


class GradeExportUiTests(_QtCase):
    """成绩导出按钮：位置、空状态、取消、成功导出、失败提示。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.qdir = self.base / "questions"
        self.qdir.mkdir()
        shutil.copy2(SAMPLE_FILE, self.qdir / SAMPLE_FILE.name)
        self.patch = mock.patch("app.ui.questions_dir", return_value=self.qdir)
        self.patch.start()
        self.cfg_path = self.base / "config.json"
        self.cfg_path.write_text(json.dumps({
            "lan_ip": "127.0.0.1", "port": 7891, "points_per_question": 5,
            "files": [], "active_file": "", "initialized": True,
        }, ensure_ascii=False), encoding="utf-8")
        self.win = MainWindow(config_path=self.cfg_path, auto_start=False)

    def tearDown(self):
        self.win.bridge.stop()
        self.win.close()
        self.win.deleteLater()
        self.qt.processEvents()
        self.patch.stop()
        self.tmp.cleanup()

    def _hello(self, svc, cid: str, ip: str):
        """模拟真实客户端连接后先发带自身哈希的 hello（服务端启用完整性校验）。"""
        return svc.handle(cid, ip, {"type": "hello", "client_hash": client_expected_hash()})[0][1]

    def _submit(self, svc, cid: str, ip: str, name: str, right: int, now: float | None = None):
        qs = self.win._questions
        svc.client_connected(cid, ip)
        self.assertEqual(self._hello(svc, cid, ip)["type"], "handshake")
        svc.handle(cid, ip, {"type": "set_name", "name": name}, now=now)
        for i in range(1, len(qs) + 1):
            svc.handle(cid, ip, {"type": "get_question", "index": i}, now=now)
        return svc.handle(cid, ip, {"type": "submit", "answers": _sample_answers(qs, right), "elapsed_ms": 65000}, now=now)[0][1]

    def test_button_placed_on_manage_page(self):
        self.assertEqual(self.win.btn_export.text(), "导出成绩")
        self.assertTrue(self.win.page_manage.isAncestorOf(self.win.btn_export))
        self.assertIn("Excel", self.win.btn_export.toolTip())

    def test_empty_state_shows_info_and_does_not_open_dialog(self):
        with mock.patch.object(QFileDialog, "getSaveFileName", side_effect=AssertionError("不应弹出保存对话框")) as dlg, \
             mock.patch.object(QMessageBox, "information", return_value=QMessageBox.Ok) as info:
            self.win.btn_export.click()
        dlg.assert_not_called()
        info.assert_called_once()
        self.assertIn("暂无可导出的成绩", info.call_args.args[1])

    def test_cancel_save_dialog_writes_nothing(self):
        self._submit(self.win.service, "c1", "10.0.0.5", "张三", 3)
        with mock.patch.object(QFileDialog, "getSaveFileName", return_value=("", "")) as dlg, \
             mock.patch.object(QMessageBox, "warning", side_effect=AssertionError("不应警告")) as warn:
            self.win.btn_export.click()
        dlg.assert_called_once()
        self.assertTrue(dlg.call_args.args[2].endswith(".xlsx"))
        self.assertEqual(dlg.call_args.args[3].startswith("Excel"), True)
        warn.assert_not_called()
        self.assertEqual(list(self.base.rglob("*.xlsx")), [])

    def test_export_click_writes_valid_xlsx_with_current_scores(self):
        svc = self.win.service
        self.win.btn_exam.click()  # 开始考试
        self.assertEqual(self._submit(svc, "c1", "10.0.0.5", "张三", 3)["score"], 15)
        self.assertEqual(self._submit(svc, "c2", "10.0.0.6", "李四", 5)["score"], 25)
        svc.client_connected("c3", "10.0.0.7")
        self.assertEqual(self._hello(svc, "c3", "10.0.0.7")["type"], "handshake")
        svc.handle("c3", "10.0.0.7", {"type": "set_name", "name": "王五"})
        svc.handle("c3", "10.0.0.7", {"type": "get_question", "index": 1})
        svc.handle("c3", "10.0.0.7", {"type": "get_question", "index": 2})
        self.assertEqual([self.win.table.item(r, 0).text() for r in range(self.win.table.rowCount())], ["张三", "李四", "王五"])
        out = self.base / "导出目录" / "我的成绩.xlsx"
        shown: list[str] = []

        def fake_exec(box):
            shown.append(box.text())
            return 0

        with mock.patch.object(QFileDialog, "getSaveFileName", return_value=(str(out), "")) as dlg, \
             mock.patch.object(QMessageBox, "exec", fake_exec), \
             mock.patch.object(QMessageBox, "warning", side_effect=AssertionError("不应警告")):
            self.win.btn_export.click()
        dlg.assert_called_once()
        # 默认文件名：generated 目录下的 成绩表_日期_时间.xlsx（此处只检查目录创建与命名）
        self.assertTrue(out.is_file())
        self.assertEqual(len(shown), 1)
        self.assertIn(str(out), shown[0])
        self.assertIn("共 3 条记录", shown[0])
        self.assertIn("成绩已导出", self.win.statusBar().currentMessage())
        wb = load_workbook(out)
        try:
            ws = wb.active
            headers = [c.value for c in ws[3]]
            rows = [dict(zip(headers, r)) for r in read_back_rows(out)]
            self.assertEqual(len(rows), 3)
            # 已交卷的排在前面（按原列表顺序：张三、李四），答题中的王五排最后
            self.assertEqual([r["姓名"] for r in rows], ["张三", "李四", "王五"])
            self.assertEqual([r["分数"] for r in rows], [15, 25, "—"])
            self.assertEqual([r["答对题数"] for r in rows], [3, 5, "—"])
            self.assertNotIn("状态", headers)
            self.assertNotIn("测试进度", headers)
            self.assertEqual([r["总题数"] for r in rows], [5, 5, 5])
            self.assertEqual([r["每题分数"] for r in rows], [5, 5, 5])
            self.assertEqual(rows[0]["用时"], "01:05")
            self.assertEqual(rows[2]["用时"], "—")
            self.assertIn("考试成绩表", ws["A1"].value)
            self.assertIn("信息技术基础(样例题目)", ws["A1"].value)
            self.assertEqual(ws.max_row, 6)
        finally:
            wb.close()

    def test_same_ip_merged_row_exported_once_and_unfinished_not_graded(self):
        svc = self.win.service
        svc.start_exam(self.win._questions, 5)
        svc.client_connected("old", "10.0.0.5")
        self._hello(svc, "old", "10.0.0.5")
        svc.handle("old", "10.0.0.5", {"type": "set_name", "name": "张三"})
        svc.client_disconnected("old")
        svc.client_connected("new", "10.0.0.5")  # 同一 IP 刷新：新会话继承作答进度
        self._hello(svc, "new", "10.0.0.5")
        svc.client_connected("gone", "10.0.0.9")
        self._hello(svc, "gone", "10.0.0.9")
        svc.handle("gone", "10.0.0.9", {"type": "set_name", "name": "赵六"})
        svc.handle("gone", "10.0.0.9", {"type": "get_question", "index": 1})
        svc.client_disconnected("gone")
        self.win.refresh_table()
        records = self.win._grade_records()
        # 两个 IP 各一行：10.0.0.5 是正在答题的新会话，10.0.0.9 的最后会话已断开
        self.assertEqual([r.ip for r in records], ["10.0.0.5", "10.0.0.9"])
        self.assertEqual(records[0].status, "答题中")
        self.assertEqual(records[0].name, "张三")
        self.assertIsNone(records[0].score)
        self.assertIsNone(records[0].correct)
        self.assertEqual(records[1].status, "已断开")
        self.assertEqual(records[1].progress, "1/5")
        self.assertIsNone(records[1].score)
        # 导出的表格里同样只有这两行，未交卷者没有分数
        out = self.base / "未交卷.xlsx"
        with mock.patch.object(QFileDialog, "getSaveFileName", return_value=(str(out), "")), \
             mock.patch.object(QMessageBox, "exec", lambda box: 0):
            self.win.btn_export.click()
        rows = [dict(zip([n for _, n, _ in COLUMNS], r)) for r in read_back_rows(out)]
        # 导出的表格里不包含状态/进度列；未交卷者没有分数（内部记录仍保留状态/进度用于界面与排序）
        self.assertEqual([(r["姓名"], r["分数"]) for r in rows], [("张三", "—"), ("赵六", "—")])
        self.assertEqual(set(rows[0]), {"序号", "姓名", "客户端 IP", "分数", "答对题数", "总题数", "每题分数", "开始时间", "提交/结束时间", "用时", "客户端完整性校验"})

    def test_export_failure_shows_warning_not_crash(self):
        self._submit(self.win.service, "c1", "10.0.0.5", "张三", 3)
        blocker = self.base / "blocker"
        blocker.write_text("x", encoding="utf-8")
        with mock.patch.object(QFileDialog, "getSaveFileName", return_value=(str(blocker / "成绩.xlsx"), "")), \
             mock.patch.object(QMessageBox, "exec", side_effect=AssertionError("失败时不应弹成功框")), \
             mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok) as warn:
            self.win.btn_export.click()
        warn.assert_called_once()
        self.assertEqual(warn.call_args.args[1], "导出失败")
        self.assertIn("导出成绩失败", self.win.statusBar().currentMessage())
        # 失败后按钮仍可继续使用，原有记录未丢
        self.assertEqual(len(self.win._grade_records()), 1)


class QuestionBankAutoTests(_QtCase):
    """questions 文件夹即题库：启动自动识别、运行中自动刷新、导入=复制、删除=从文件夹移除。"""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.qdir = self.base / "questions"
        self.qdir.mkdir()
        shutil.copy2(SAMPLE_FILE, self.qdir / SAMPLE_FILE.name)
        self.patch = mock.patch("app.ui.questions_dir", return_value=self.qdir)
        self.patch.start()
        self.cfg_path = self.base / "config.json"
        self.cfg_path.write_text(json.dumps({
            "lan_ip": "127.0.0.1", "port": 7891, "points_per_question": 5,
            "files": [], "active_file": "", "initialized": True,
        }, ensure_ascii=False), encoding="utf-8")
        self.windows: list[MainWindow] = []

    def tearDown(self):
        for win in self.windows:
            win.bridge.stop()
            win.close()
            win.deleteLater()
        self.qt.processEvents()
        self.patch.stop()
        self.tmp.cleanup()

    def _new_window(self) -> MainWindow:
        win = MainWindow(config_path=self.cfg_path, auto_start=False)
        self.windows.append(win)
        return win

    def _wait_until(self, predicate, timeout: float = 6.0, what: str = ""):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.qt.processEvents()
            if predicate():
                return
            time.sleep(0.02)
        self.qt.processEvents()
        self.assertTrue(predicate(), f"等待超时：{what}")

    def _combo_names(self, win: MainWindow) -> list[str]:
        return [win.file_combo.itemText(i) for i in range(win.file_combo.count())]

    def _write_questions(self, path: Path, count: int) -> None:
        raw = []
        for i in range(count):
            raw.append({"id": i + 1, "question": f"自动识别测试题 {i + 1}？", "options": ["A选项", "B选项"],
                        "answer": "A选项", "explanation": "解析"})
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")

    def test_startup_discovers_questions_without_importing(self):
        shutil.copy2(OTHER_FILE, self.qdir / OTHER_FILE.name)
        win = self._new_window()
        self.assertEqual(self._combo_names(win), sorted([SAMPLE_FILE.name, OTHER_FILE.name]))
        self.assertEqual(win.cfg["files"], win._scan_question_files())
        self.assertEqual(len(win._questions), 5)
        self.assertEqual(win.file_combo.currentText(), SAMPLE_FILE.name)
        self.assertEqual(win.service.state.questions, win._questions)
        self.assertEqual(win.cfg["active_file"], str((self.qdir / SAMPLE_FILE.name).resolve()))

    def test_startup_ignores_non_json_and_recovers_missing_saved_file(self):
        (self.qdir / "说明.txt").write_text("不是题库", encoding="utf-8")
        (self.qdir / "子目录").mkdir()
        (self.qdir / "子目录" / "嵌套.json").write_text("[]", encoding="utf-8")
        # 配置里保存的是别处旧路径（换电脑/文件已删）：自动回退到文件夹里实际存在的题库
        self.cfg_path.write_text(json.dumps({
            "lan_ip": "127.0.0.1", "port": 7891, "points_per_question": 5,
            "files": ["D:\\旧的电脑\\questions\\不存在.json"], "active_file": "D:\\旧的电脑\\questions\\不存在.json",
            "initialized": True,
        }, ensure_ascii=False), encoding="utf-8")
        win = self._new_window()
        self.assertEqual(self._combo_names(win), [SAMPLE_FILE.name])
        self.assertEqual(win.cfg["active_file"], str((self.qdir / SAMPLE_FILE.name).resolve()))
        self.assertEqual(len(win._questions), 5)

    def test_dropping_json_file_into_folder_updates_combo_automatically(self):
        win = self._new_window()
        self.assertEqual(self._combo_names(win), [SAMPLE_FILE.name])
        self.win_started = win.btn_exam.click()  # 开始考试，验证新增别的题库不打断当前考试
        self.assertTrue(win.service.state.running)
        shutil.copy2(OTHER_FILE, self.qdir / OTHER_FILE.name)
        self._wait_until(lambda: len(self._combo_names(win)) == 2, what="放入新题库后下拉列表自动出现")
        self.assertEqual(self._combo_names(win), sorted([SAMPLE_FILE.name, OTHER_FILE.name]))
        self.assertEqual(win.file_combo.currentText(), SAMPLE_FILE.name)
        self.assertEqual(len(win._questions), 5)
        self.assertTrue(win.service.state.running)
        self.assertIn(str((self.qdir / OTHER_FILE.name).resolve()), win.cfg["files"])
        # 直接选中新题库即可下发（无需导入）
        win.file_combo.setCurrentIndex(self._combo_names(win).index(OTHER_FILE.name))
        self.assertEqual(len(win._questions), 6)
        self.assertEqual(win.service.state.questions, win._questions)
        self.assertFalse(win.service.state.running)  # 切换题库会结束当前考试

    def test_deleting_active_file_externally_falls_back_to_remaining(self):
        shutil.copy2(OTHER_FILE, self.qdir / OTHER_FILE.name)
        win = self._new_window()
        self.assertEqual(len(win._questions), 5)
        win.btn_exam.click()
        self.assertTrue(win.service.state.running)
        (self.qdir / SAMPLE_FILE.name).unlink()
        self._wait_until(lambda: self._combo_names(win) == [OTHER_FILE.name], what="外部删除后下拉列表自动移除")
        self.assertEqual(win.file_combo.currentText(), OTHER_FILE.name)
        self.assertEqual(len(win._questions), 6)
        self.assertFalse(win.service.state.running)  # 当前题库被删，考试结束
        self.assertEqual(win.service.state.questions, win._questions)
        # 再删除最后一个：列表为空并提示
        (self.qdir / OTHER_FILE.name).unlink()
        self._wait_until(lambda: win.file_combo.count() == 0, what="全部删除后列表为空")
        self.assertEqual(win._questions, [])
        self.assertEqual(win.service.state.questions, [])
        self.assertIn("还没有题目文件", win.bank_info.text())

    def test_editing_active_file_in_place_is_reloaded(self):
        win = self._new_window()
        self.assertEqual(len(win._questions), 5)
        win.btn_exam.click()
        self._write_questions(self.qdir / SAMPLE_FILE.name, 3)
        self._wait_until(lambda: len(win._questions) == 3, what="原地修改题库后自动重新加载")
        self.assertEqual(len(win.service.state.questions), 3)
        self.assertEqual(win._questions[0]["question"], "自动识别测试题 1？")
        self.assertFalse(win.service.state.running)

    def test_import_button_copies_files_into_questions_folder(self):
        win = self._new_window()
        src_dir = self.base / "外部题库"
        src_dir.mkdir()
        new_bank = src_dir / "新导入题库.json"
        self._write_questions(new_bank, 4)
        bad = src_dir / "坏题库.json"
        bad.write_text("{not json", encoding="utf-8")
        warnings: list[tuple] = []
        with mock.patch.object(QFileDialog, "getOpenFileNames", return_value=([str(new_bank), str(bad)], "")) as dlg, \
             mock.patch.object(QMessageBox, "warning", side_effect=lambda *a, **k: warnings.append(a) or QMessageBox.Ok):
            win.btn_import.click()
        dlg.assert_called_once()
        copied = self.qdir / new_bank.name
        self.assertTrue(copied.is_file())
        self.assertEqual(copied.read_bytes(), new_bank.read_bytes())  # 是复制，原文件保留
        self.assertTrue(new_bank.is_file())
        self.assertFalse((self.qdir / bad.name).exists())  # 非法题库不复制
        self.assertEqual(len(warnings), 1)
        self.assertIn(bad.name, warnings[0][2])
        self.assertEqual(self._combo_names(win), sorted([SAMPLE_FILE.name, new_bank.name]))
        self.assertIn(str(copied.resolve()), win.cfg["files"])
        self.assertIn("已复制 1 个题目文件", win.statusBar().currentMessage())
        # 复制进来的文件不改变当前选择，但可直接从下拉框选中使用
        self.assertEqual(win.file_combo.currentText(), SAMPLE_FILE.name)
        win.file_combo.setCurrentIndex(self._combo_names(win).index(new_bank.name))
        self.assertEqual(len(win._questions), 4)

    def test_import_into_empty_folder_selects_first_imported(self):
        (self.qdir / SAMPLE_FILE.name).unlink()
        win = self._new_window()
        self.assertEqual(win.file_combo.count(), 0)
        src = self.base / "第一份.json"
        self._write_questions(src, 2)
        with mock.patch.object(QFileDialog, "getOpenFileNames", return_value=([str(src)], "")):
            win.btn_import.click()
        self.assertEqual(self._combo_names(win), ["第一份.json"])
        self.assertEqual(win.file_combo.currentText(), "第一份.json")
        self.assertEqual(len(win._questions), 2)
        self.assertEqual(win.service.state.questions, win._questions)

    def test_import_same_name_different_content_gets_new_name_and_identical_is_skipped(self):
        win = self._new_window()
        src_dir = self.base / "别的文件夹"
        src_dir.mkdir()
        other_version = src_dir / SAMPLE_FILE.name
        self._write_questions(other_version, 2)  # 同名但内容不同
        original_bytes = (self.qdir / SAMPLE_FILE.name).read_bytes()
        with mock.patch.object(QFileDialog, "getOpenFileNames", return_value=([str(other_version)], "")):
            win.btn_import.click()
        # 不覆盖原题库，自动改名保存
        self.assertEqual((self.qdir / SAMPLE_FILE.name).read_bytes(), original_bytes)
        renamed = self.qdir / f"{SAMPLE_FILE.stem} (2){SAMPLE_FILE.suffix}"
        self.assertTrue(renamed.is_file())
        self.assertEqual(renamed.read_bytes(), other_version.read_bytes())
        self.assertEqual(win.file_combo.count(), 2)
        self.assertIn("自动改名", win.statusBar().currentMessage())
        # 完全相同的文件再次导入：提示已在文件夹中，不产生副本
        again = src_dir / "副本.json"
        shutil.copy2(OTHER_FILE, again)
        with mock.patch.object(QFileDialog, "getOpenFileNames", return_value=([str(again)], "")):
            win.btn_import.click()
        self.assertTrue((self.qdir / "副本.json").is_file())
        with mock.patch.object(QFileDialog, "getOpenFileNames", return_value=([str(self.qdir / "副本.json")], "")):
            win.btn_import.click()
        self.assertIn("已在 questions 文件夹中", win.statusBar().currentMessage())
        self.assertEqual(win.file_combo.count(), 3)
        self.assertEqual(len(list(self.qdir.glob("*.json"))), 3)

    def test_delete_button_removes_selected_file_only_after_confirmation(self):
        shutil.copy2(OTHER_FILE, self.qdir / OTHER_FILE.name)
        win = self._new_window()
        target = self.qdir / SAMPLE_FILE.name
        self.assertEqual(win.btn_remove.text(), "删除选中")
        # 选“否”：不删除
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.No) as ask:
            win.btn_remove.click()
        ask.assert_called_once()
        self.assertIn(SAMPLE_FILE.name, ask.call_args.args[2])
        self.assertTrue(target.is_file())
        self.assertEqual(win.file_combo.count(), 2)
        # 选“是”：从 questions 删除并刷新列表
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            win.btn_remove.click()
        self.assertFalse(target.exists())
        self.assertEqual(self._combo_names(win), [OTHER_FILE.name])
        self.assertEqual(win.file_combo.currentText(), OTHER_FILE.name)
        self.assertEqual(len(win._questions), 6)
        self.assertIn("已删除题目文件", win.statusBar().currentMessage())
        self.assertEqual([p.name for p in self.qdir.iterdir()], [OTHER_FILE.name])
        # 文件夹为空时点击删除：安全无操作
        (self.qdir / OTHER_FILE.name).unlink()
        self._wait_until(lambda: win.file_combo.count() == 0, what="外部删除后列表为空")
        win.btn_remove.click()
        self.assertEqual(win.file_combo.count(), 0)

    def test_delete_failure_shows_warning(self):
        win = self._new_window()
        target = self.qdir / SAMPLE_FILE.name
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.Yes), \
             mock.patch.object(Path, "unlink", side_effect=PermissionError("被占用")), \
             mock.patch.object(QMessageBox, "warning", return_value=QMessageBox.Ok) as warn:
            win.btn_remove.click()
        warn.assert_called_once()
        self.assertEqual(warn.call_args.args[1], "删除失败")
        self.assertTrue(target.is_file())
        self.assertEqual(win.file_combo.count(), 1)

    def test_new_window_remembers_last_selected_bank(self):
        shutil.copy2(OTHER_FILE, self.qdir / OTHER_FILE.name)
        win = self._new_window()
        win.file_combo.setCurrentIndex(self._combo_names(win).index(OTHER_FILE.name))
        self.assertEqual(win.cfg["active_file"], str((self.qdir / OTHER_FILE.name).resolve()))
        win2 = self._new_window()
        self.assertEqual(win2.file_combo.currentText(), OTHER_FILE.name)
        self.assertEqual(len(win2._questions), 6)


if __name__ == "__main__":
    unittest.main()
