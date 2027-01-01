"""新增功能端到端测试：两页界面、去箭头 SpinBox、IP 重测限制、最长测试时间、停止考试主动通知。

运行：set QT_QPA_PLATFORM=offscreen && python -m unittest tests.test_ui_features -v
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QAbstractSpinBox, QApplication, QLabel, QStackedWidget, QSpinBox
from websockets.sync.client import connect

from app.client_builder import client_expected_hash
from app.config import load_config
from app.ui import MainWindow
from tests.test_qt_e2e import QUESTION_FILE, free_port, hello_payload


class UiFeatureTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([sys.argv[0]])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "config.json"
        self.port = free_port()
        files = [str(QUESTION_FILE.resolve())]
        self.cfg_path.write_text(json.dumps({
            "lan_ip": "127.0.0.1", "port": self.port, "points_per_question": 5,
            "files": files, "active_file": files[0], "initialized": True,
        }, ensure_ascii=False), encoding="utf-8")
        self.win = MainWindow(config_path=self.cfg_path, auto_start=False)
        self.win.port_spin.setValue(self.port)
        self.assertTrue(self.win.start_server(initial_error_ok=True))
        self._commands: queue.Queue = queue.Queue()

    def tearDown(self):
        self.win.bridge.stop()
        self.win.close()
        self.win.deleteLater()
        self.qt.processEvents()
        self.tmp.cleanup()

    # ---- 主线程执行器 ----
    def _run_in_main(self, fn):
        box: dict = {}
        done = threading.Event()

        def wrapper():
            try:
                box["value"] = fn()
            except BaseException as exc:  # noqa: BLE001
                box["error"] = exc
            finally:
                done.set()

        self._commands.put(wrapper)
        if not done.wait(8):
            raise AssertionError("主线程执行超时")
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _run_worker(self, fn, timeout: float = 20):
        errors: list[BaseException] = []
        done = threading.Event()

        def worker():
            try:
                fn()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                done.set()

        timer = QTimer()
        timer.timeout.connect(lambda: self._drain())
        timer.start(10)
        t = threading.Thread(target=worker, daemon=True)
        t.start()
        deadline = time.time() + timeout
        while not done.is_set() and time.time() < deadline:
            self.qt.processEvents()
            time.sleep(0.01)
        timer.stop()
        self._drain()
        t.join(1)
        if errors:
            raise errors[0]
        self.assertTrue(done.is_set(), "E2E 超时")
        self.qt.processEvents()

    def _drain(self):
        while True:
            try:
                fn = self._commands.get_nowait()
            except queue.Empty:
                return
            fn()

    @staticmethod
    def _recv_type(ws, want: str, timeout: float = 5):
        """读取消息直到拿到指定 type（忽略服务端主动推送的 exam_started 等广播）。"""
        deadline = time.time() + timeout
        while time.time() < deadline:
            msg = json.loads(ws.recv(timeout=timeout))
            if msg.get("type") == want:
                return msg
        raise AssertionError(f"没有收到 {want} 类型的消息")

    # ---- 1. 两页布局 / 去箭头 / 设置持久化 ----
    def test_two_pages_spinboxes_and_limit_settings(self):
        win = self.win
        self.assertIsInstance(win.pages, QStackedWidget)
        self.assertEqual(win.pages.count(), 2)
        self.assertEqual(win.pages.currentIndex(), 0)
        self.assertEqual(win.pages.currentWidget(), win.page_manage)

        # 管理页面：考试控制、题库管理、实时状态
        for w in (win.btn_exam, win.points_spin, win.file_combo, win.btn_import, win.btn_remove,
                  win.btn_open_dir, win.bank_info, win.btn_gen, win.exam_hint, win.dash_title,
                  win.dash_sub, win.table):
            self.assertTrue(win.page_manage.isAncestorOf(w), w)
        # 设置页面：网络设置 + 两个新限制
        for w in (win.ip_combo, win.ip_hint, win.port_spin, win.btn_apply_port,
                  win.max_attempts_spin, win.max_minutes_spin, win.shuffle_check):
            self.assertTrue(win.page_settings.isAncestorOf(w), w)

        # 点击导航切换页面并刷新选中样式
        win.nav_settings.click()
        self.assertEqual(win.pages.currentIndex(), 1)
        self.assertEqual(win.pages.currentWidget(), win.page_settings)
        self.assertEqual(win.nav_settings.property("active"), "true")
        self.assertEqual(win.nav_manage.property("active"), "false")
        win.nav_manage.click()
        self.assertEqual(win.pages.currentIndex(), 0)
        self.assertEqual(win.nav_manage.property("active"), "true")

        # 所有 QSpinBox 均无上下箭头
        spins = win.findChildren(QSpinBox)
        self.assertGreaterEqual(len(spins), 4)
        for sp in spins:
            self.assertEqual(sp.buttonSymbols(), QAbstractSpinBox.NoButtons, sp.objectName() or sp.toolTip())
        self.assertEqual(win.points_spin.buttonSymbols(), QAbstractSpinBox.NoButtons)
        self.assertEqual(win.port_spin.buttonSymbols(), QAbstractSpinBox.NoButtons)

        # 默认不限
        self.assertEqual((win.max_attempts_spin.value(), win.max_minutes_spin.value()), (0, 0))
        self.assertEqual((win.service.state.max_attempts_per_ip, win.service.state.max_exam_minutes), (0, 0))

        # 修改设置：立即保存并同步到服务
        win.max_attempts_spin.setValue(3)
        win.max_minutes_spin.setValue(45)
        cfg = load_config(self.cfg_path)
        self.assertEqual((cfg["max_attempts_per_ip"], cfg["max_exam_minutes"]), (3, 45))
        self.assertEqual((win.service.state.max_attempts_per_ip, win.service.state.max_exam_minutes), (3, 45))
        self.assertIn("3", win.limits_hint.text())
        self.assertIn("45", win.limits_hint.text())

        # 范围限制与回到不限
        win.max_attempts_spin.setValue(9999)
        self.assertEqual(win.max_attempts_spin.value(), 999)
        win.max_minutes_spin.setValue(99999)
        self.assertEqual(win.max_minutes_spin.value(), 1440)
        # 设置过数值后仍可调回“不限制”：按钮与直接输入 0 两条路径
        win.btn_attempts_reset.click()
        self.assertEqual(win.max_attempts_spin.value(), 0)
        win.btn_minutes_reset.click()
        self.assertEqual(win.max_minutes_spin.value(), 0)
        cfg = load_config(self.cfg_path)
        self.assertEqual((cfg["max_attempts_per_ip"], cfg["max_exam_minutes"]), (0, 0))
        self.assertEqual((win.service.state.max_attempts_per_ip, win.service.state.max_exam_minutes), (0, 0))
        self.assertIn("不限", win.limits_hint.text())

        # 打乱出题顺序开关：保存、同步到服务、并在重启窗口后保留
        self.assertFalse(win.shuffle_check.isChecked())
        self.assertFalse(win.service.state.shuffle_questions)
        win.shuffle_check.setChecked(True)
        self.assertTrue(load_config(self.cfg_path)["shuffle_questions"])
        self.assertTrue(win.service.state.shuffle_questions)
        win.shuffle_check.setChecked(False)
        self.assertFalse(load_config(self.cfg_path)["shuffle_questions"])
        self.assertFalse(win.service.state.shuffle_questions)
        win.shuffle_check.setChecked(True)
        win.max_attempts_spin.setValue(7)
        win.max_minutes_spin.setValue(90)
        self.assertEqual((win.service.state.max_attempts_per_ip, win.service.state.max_exam_minutes), (7, 90))
        win.max_attempts_spin.setValue(0)
        win.max_minutes_spin.setValue(0)
        self.assertEqual((win.service.state.max_attempts_per_ip, win.service.state.max_exam_minutes), (0, 0))
        cfg = load_config(self.cfg_path)
        self.assertEqual((cfg["max_attempts_per_ip"], cfg["max_exam_minutes"]), (0, 0))

        # 重新打开窗口时载入已保存的限制
        win.max_attempts_spin.setValue(2)
        win.max_minutes_spin.setValue(30)
        win2 = MainWindow(config_path=self.cfg_path, auto_start=False)
        try:
            self.assertEqual((win2.max_attempts_spin.value(), win2.max_minutes_spin.value()), (2, 30))
            self.assertEqual((win2.service.state.max_attempts_per_ip, win2.service.state.max_exam_minutes), (2, 30))
            self.assertTrue(win2.shuffle_check.isChecked())
            self.assertTrue(win2.service.state.shuffle_questions)
        finally:
            win2.bridge.stop()
            win2.close()
            win2.deleteLater()

    # ---- 打开题目文件夹 ----
    def test_open_questions_dir_button(self):
        win = self.win
        self.assertEqual(win.btn_open_dir.text(), "打开题目文件夹")
        self.assertTrue(win.page_manage.isAncestorOf(win.btn_open_dir))
        import app.ui as ui_module
        opened: list[str] = []

        class FakeServices:
            @staticmethod
            def openUrl(url):
                opened.append(url.toLocalFile())
                return True

        original = ui_module.QDesktopServices
        ui_module.QDesktopServices = FakeServices
        try:
            win.btn_open_dir.click()
        finally:
            ui_module.QDesktopServices = original
        self.assertEqual(len(opened), 1)
        from app.paths import questions_dir
        self.assertEqual(Path(opened[0]), questions_dir())
        self.assertTrue(questions_dir().is_dir())
        self.assertIn("已打开题目文件夹", win.statusBar().currentMessage())

    # ---- 内置题库名带“(样例题目)”标记 ----
    def test_sample_question_files_are_marked(self):
        from app.paths import questions_dir
        names = sorted(p.name for p in questions_dir().glob("*.json"))
        self.assertEqual(len(names), 2)
        for name in names:
            self.assertIn("(样例题目)", name)

    # ---- 同一 IP 合并为一行 ----
    def test_same_ip_rows_are_merged(self):
        win = self.win
        svc = win.service
        svc.start_exam(win._questions, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", hello_payload())  # 先通过客户端哈希校验（真实连接由客户端自动上报）
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三"})
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 2})
        svc.client_disconnected("c1")
        svc.client_connected("c2", "10.0.0.5")
        svc.handle("c2", "10.0.0.5", hello_payload())
        svc.client_connected("c3", "10.0.0.6")
        svc.handle("c3", "10.0.0.6", hello_payload())
        win.refresh_table()
        # 同一 IP 只保留一行，且显示最后一次（新连接）的状态
        self.assertEqual(win.table.rowCount(), 2)
        self.assertEqual(sorted(win._row_ids), ["c2", "c3"])
        row = win._row_ids.index("c2")
        texts = [win.table.item(row, c).text() for c in range(5)]
        self.assertEqual(texts[:2], ["张三", "10.0.0.5"])
        self.assertEqual(texts[3], "答题中")
        # 被合并的旧会话不出现在表格里
        self.assertNotIn("c1", win._row_ids)

    # ---- 达到重测上限的会话在表格里标为“次数已用完” ----
    def test_rejected_session_status_in_table(self):
        win = self.win
        svc = win.service
        svc.set_limits(max_attempts_per_ip=1)
        svc.start_exam(win._questions, 5)
        svc.client_connected("c1", "10.0.0.7")
        svc.handle("c1", "10.0.0.7", hello_payload())
        svc.handle("c1", "10.0.0.7", {"type": "set_name", "name": "张三"})
        # 先完成唯一一次作答，再在同一连接上点“重新测试”→ 返回 retest_limit，状态“次数已用完”
        answers = [{"id": q["id"], "answer": q["answer"]} for q in win._questions]
        self.assertEqual(
            svc.handle("c1", "10.0.0.7", {"type": "submit", "answers": answers})[0][1]["type"], "result",
        )
        res = svc.handle("c1", "10.0.0.7", {"type": "retest"})[0][1]
        self.assertEqual(res.get("code"), "retest_limit")
        win.refresh_table()
        self.assertEqual(win.table.rowCount(), 1)
        texts = [win.table.item(0, c).text() for c in range(5)]
        self.assertEqual(texts[3], "次数已用完")

    # ---- 客户端列表新增列：表头、值格式、列宽与布局 ----
    def test_client_table_has_extended_columns_values_and_width(self):
        from datetime import datetime
        from PySide6.QtWidgets import QHeaderView
        from app.ui import CLIENT_TABLE_HEADERS, CLIENT_TABLE_WIDTHS

        win = self.win
        expected_headers = [
            "姓名", "客户端 IP", "测试进度", "状态", "分数",
            "答对题数", "总题数", "剩余次数", "开始时间", "提交/结束时间", "用时",
        ]
        self.assertEqual(list(CLIENT_TABLE_HEADERS), expected_headers)
        self.assertEqual(win.table.columnCount(), 11)
        headers = [win.table.horizontalHeaderItem(c).text() for c in range(win.table.columnCount())]
        self.assertEqual(headers, expected_headers)
        # 姓名列自适应填满，其余列给足宽度并保留手动拖动调整
        hh = win.table.horizontalHeader()
        self.assertEqual(hh.sectionResizeMode(0), QHeaderView.Stretch)
        for col in range(1, 11):
            self.assertEqual(hh.sectionResizeMode(col), QHeaderView.Interactive, col)
            self.assertEqual(win.table.columnWidth(col), CLIENT_TABLE_WIDTHS[col], col)
            self.assertGreaterEqual(win.table.columnWidth(col), 64, col)
        # 默认窗口加宽；列表通栏在控制区下方并占据剩余高度（不再是右半栏里的一条窄表）
        self.assertGreaterEqual(win.width(), 1300)
        self.assertGreaterEqual(win.minimumWidth(), 1180)
        win.show()
        QApplication.processEvents()
        self.assertGreaterEqual(win.table.width(), 900)
        self.assertGreaterEqual(win.table.height(), 220)
        win.hide()

        svc = win.service
        total = len(win._questions)
        svc.set_limits(max_attempts_per_ip=2)
        svc.start_exam(win._questions, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", hello_payload())
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})
        win.refresh_table()
        s = svc.sessions["c1"]
        row = [win.table.item(0, c).text() for c in range(11)]
        self.assertEqual(row[:2], ["张三", "10.0.0.5"])
        self.assertEqual(row[3], "答题中")
        # 答题中：答对题数/提交结束时间/用时暂无数据；总题数已知、剩余次数 2-1=1，开始时间已记录
        self.assertEqual((row[5], row[6], row[7], row[9], row[10]), ("—", str(total), "1", "—", "—"))
        self.assertEqual(row[8], datetime.fromtimestamp(s.started_at).strftime("%H:%M:%S"))
        self.assertEqual(
            win.table.item(0, 8).toolTip(),
            datetime.fromtimestamp(s.started_at).strftime("%Y-%m-%d %H:%M:%S"),
        )

        # 交卷后：答对题数、总题数、开始时间、提交/结束时间、用时全部显示
        answers = [{"id": q["id"], "answer": q["answer"]} for q in win._questions]
        res = svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": answers})[0][1]
        self.assertEqual(res["type"], "result")
        win.refresh_table()
        row = [win.table.item(0, c).text() for c in range(11)]
        self.assertEqual(row[3], "已结束")
        self.assertEqual(row[4], f"分数：{total * 5}")
        self.assertEqual((row[5], row[6]), (str(total), str(total)))
        self.assertEqual(row[7], "1")   # 本轮上限 2 次，已开始 1 次 → 剩余 1 次
        self.assertEqual(row[8], datetime.fromtimestamp(s.started_at).strftime("%H:%M:%S"))
        self.assertEqual(row[9], datetime.fromtimestamp(s.submitted_at).strftime("%H:%M:%S"))
        self.assertRegex(row[10], r"^\d{2}:\d{2}$")
        self.assertEqual(
            win.table.item(0, 9).toolTip(),
            datetime.fromtimestamp(s.submitted_at).strftime("%Y-%m-%d %H:%M:%S"),
        )

    # ---- 设置页：每个开关的功能说明紧跟在对应开关下方 ----
    def test_hints_follow_their_corresponding_controls(self):
        win = self.win
        ex = win.explain_check.parentWidget().layout()
        self.assertEqual(ex.indexOf(win.explain_check) + 1, ex.indexOf(win.explain_hint))
        self.assertEqual(ex.indexOf(win.explain_exhausted_check) + 1, ex.indexOf(win.explain_exhausted_hint))
        self.assertLess(ex.indexOf(win.explain_hint), ex.indexOf(win.explain_exhausted_check))
        itg = win.integrity_check.parentWidget().layout()
        self.assertEqual(itg.indexOf(win.integrity_check) + 1, itg.indexOf(win.integrity_hint))
        self.assertEqual(itg.indexOf(win.block_tampered_check) + 1, itg.indexOf(win.block_tampered_hint))
        self.assertLess(itg.indexOf(win.integrity_hint), itg.indexOf(win.block_tampered_check))

    # ---- 实时状态显示正在测试人数（不是当前测试人姓名） ----
    def test_dashboard_shows_count_of_people_currently_testing(self):
        win = self.win
        svc = win.service
        self.assertEqual(win.dash_title.text(), "正在测试人数：0 人")
        answers = [{"id": q["id"], "answer": q["answer"]} for q in win._questions]
        svc.start_exam(win._questions, 5)
        # 刚连接/等待开始（尚未点开始答题）：不算正在测试
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", hello_payload())
        self.assertEqual(win.dash_title.text(), "正在测试人数：0 人")
        # 开始答题：1 人
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        self.assertEqual(win.dash_title.text(), "正在测试人数：1 人")
        # 第二人开始答题：2 人
        svc.client_connected("c2", "10.0.0.6")
        svc.handle("c2", "10.0.0.6", hello_payload())
        svc.handle("c2", "10.0.0.6", {"type": "set_name", "name": "李四", "new_attempt": True})
        self.assertEqual(win.dash_title.text(), "正在测试人数：2 人")
        # 只连上等待开始/已断开的客户端不计入
        svc.client_connected("c3", "10.0.0.7")
        svc.handle("c3", "10.0.0.7", hello_payload())
        self.assertEqual(win.dash_title.text(), "正在测试人数：2 人")
        # 交卷结束一人：剩 1 人
        svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": answers})
        self.assertEqual(win.dash_title.text(), "正在测试人数：1 人")
        # 另一名正在测试者断开：0 人
        svc.client_disconnected("c2")
        self.assertEqual(win.dash_title.text(), "正在测试人数：0 人")
        # 界面不再显示任何“当前测试人：<姓名>”文本
        self.assertNotIn("当前测试人", win.dash_title.text())

    # ---- 老师停止考试：状态不再停留在“答题中”；客户端自动提交后结算为已结束并显示分数 ----
    def test_stop_exam_does_not_leave_answering_status_and_force_submit_settles(self):
        win = self.win
        svc = win.service
        qs = win._questions
        svc.start_exam(qs, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", hello_payload())
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})
        win.refresh_table()
        self.assertEqual(win.table.item(0, 3).text(), "答题中")
        self.assertEqual(win.dash_title.text(), "正在测试人数：1 人")

        # 老师点击“停止考试”：尚未收到客户端自动交卷前也不应再显示“答题中”
        svc.stop_exam()
        win.refresh_table()
        self.assertEqual(win.table.item(0, 3).text(), "考试已停止")
        self.assertEqual(win.table.item(0, 4).text(), "—")
        self.assertEqual(win.dash_title.text(), "正在测试人数：0 人")

        # 客户端收到 exam_stopped 后立刻 force=true 提交已选答案（部分作答）→ 服务端结算
        answers = [
            {"id": qs[0]["id"], "answer": qs[0]["answer"]},
            {"id": qs[1]["id"], "answer": qs[1]["answer"]},
        ]
        res = svc.handle("c1", "10.0.0.5", {"type": "submit", "force": True, "answers": answers, "elapsed_ms": 5000})[0][1]
        self.assertEqual(res["type"], "result")
        win.refresh_table()
        row = [win.table.item(0, c).text() for c in range(11)]
        self.assertEqual(row[3], "已结束")
        self.assertEqual(row[4], "分数：10")
        self.assertEqual((row[5], row[6]), ("2", str(len(qs))))
        self.assertEqual(row[10], "00:05")
        self.assertNotEqual(row[9], "—")
        rec = win._grade_records()[0]
        self.assertEqual((rec.name, rec.status, rec.score, rec.correct, rec.elapsed_ms), ("张三", "已结束", 10, 2, 5000))

    # ---- 显示顺序按钮：对话框选项、保存并持久化 ----
    def test_display_order_button_opens_dialog_and_saves_mode(self):
        win = self.win
        self.assertEqual(win.btn_display_order.text(), "显示顺序")
        self.assertTrue(win.page_manage.isAncestorOf(win.btn_display_order))
        self.assertIn("显示顺序", win.btn_display_order.toolTip())
        self.assertEqual(load_config(self.cfg_path)["display_order"], "submit_time")

        seen: dict = {}

        def interact():
            seen["visible"] = win.display_order_dialog.isVisible()
            seen["title"] = win.display_order_dialog.windowTitle()
            seen["submit_text"] = win.display_order_submit_radio.text()
            seen["score_text"] = win.display_order_score_radio.text()
            seen["submit_checked"] = win.display_order_submit_radio.isChecked()
            seen["score_checked"] = win.display_order_score_radio.isChecked()
            seen["save_text"] = win.display_order_save_btn.text()
            win.display_order_score_radio.setChecked(True)
            win.display_order_save_btn.click()

        QTimer.singleShot(0, interact)
        win.btn_display_order.click()
        self.assertTrue(seen.get("visible"))
        self.assertEqual(seen.get("title"), "显示顺序")
        self.assertEqual((seen.get("submit_text"), seen.get("score_text")), ("按提交时间显示", "按成绩显示"))
        self.assertEqual((seen.get("submit_checked"), seen.get("score_checked")), (True, False))
        self.assertEqual(seen.get("save_text"), "保存")
        labels = " ".join(lb.text() for lb in win.display_order_dialog.findChildren(QLabel))
        self.assertIn("优先显示最先提交的人", labels)
        self.assertIn("先显示最高分", labels)
        self.assertIn("相同状态显示在一起", labels)
        # 保存后立即写配置并对当前列表生效
        self.assertEqual(load_config(self.cfg_path)["display_order"], "score")
        self.assertEqual(win.cfg["display_order"], "score")
        self.assertIn("按成绩显示", win.statusBar().currentMessage())

        # 再次打开：已选中“按成绩显示”；点取消不改变设置
        def reopen_and_cancel():
            self.assertTrue(win.display_order_score_radio.isChecked())
            self.assertFalse(win.display_order_submit_radio.isChecked())
            win.display_order_cancel_btn.click()

        QTimer.singleShot(0, reopen_and_cancel)
        win.btn_display_order.click()
        self.assertEqual(load_config(self.cfg_path)["display_order"], "score")
        self.assertEqual(win.cfg["display_order"], "score")

    # ---- 同一 IP 正在测试时打开第二个客户端：自动拒绝，列表仍显示第一个客户端进度 ----
    def test_duplicate_client_is_rejected_and_keeps_first_progress(self):
        win = self.win
        svc = win.service
        svc.start_exam(win._questions, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", hello_payload())
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 2})
        win.refresh_table()
        self.assertEqual(win.table.rowCount(), 1)
        self.assertEqual(win.table.item(0, 2).text(), "2/5")

        sent: list = []
        closed: list = []
        orig_send, orig_close = win.bridge.send_json, win.bridge.close_client
        win.bridge.send_json = lambda cid, payload: sent.append((cid, payload)) or True
        win.bridge.close_client = lambda cid, code=1008, reason="": closed.append((cid, code, reason)) or True
        try:
            win._on_client_connected("c2", "10.0.0.5")
        finally:
            win.bridge.send_json, win.bridge.close_client = orig_send, orig_close
        self.assertEqual(sent, [("c2", {
            "type": "error",
            "message": "同一 IP 已有客户端正在测试，请关闭其他客户端后再连接",
            "code": "duplicate_client",
        })])
        self.assertEqual(closed, [("c2", 1008, "duplicate_client")])
        self.assertIn("同一 IP 已有客户端正在测试", win.statusBar().currentMessage())

        win.refresh_table()
        # 第二个客户端不出现在列表，也不覆盖第一个客户端
        self.assertEqual(win.table.rowCount(), 1)
        row = [win.table.item(0, c).text() for c in range(10)]
        self.assertEqual((row[0], row[2], row[3]), ("张三", "2/5", "答题中"))
        self.assertNotIn("c2", win._row_ids)
        self.assertIn("在线客户端 1 人", win.dash_sub.text())
        self.assertIn("正在测试人数：1 人", win.dash_title.text())
        self.assertEqual((svc.sessions["c1"].current_index, svc.sessions["c1"].attempt_counted), (2, True))
        self.assertTrue(svc.sessions["c2"].duplicate_rejected)

    # ---- 显示顺序排序：按提交时间 / 按成绩，测试完成的人在前、同状态排一起 ----
    def test_display_order_sorts_by_submit_time_and_by_score(self):
        win = self.win
        svc = win.service
        qs = win._questions
        total = len(qs)

        def answers_right(k: int) -> list[dict]:
            result = []
            for i, q in enumerate(qs):
                if i < k:
                    ans = q["answer"]
                else:
                    wrong = [o for o in q["options"] if o != q["answer"]]
                    ans = wrong[0] if wrong else q["answer"]
                result.append({"id": q["id"], "answer": ans})
            return result

        svc.start_exam(qs, 5)

        def start(cid: str, ip: str, name: str, now: float) -> None:
            svc.client_connected(cid, ip)
            self.assertEqual(svc.handle(cid, ip, hello_payload())[0][1]["type"], "handshake")
            self.assertEqual(
                svc.handle(cid, ip, {"type": "set_name", "name": name, "new_attempt": True}, now=now)[0][1]["type"],
                "name_ack",
            )

        # 连接顺序：张三、李四、王五（已结束）、赵六、周九（答题中）、钱七（等待开始）
        start("c_zhang", "10.0.0.1", "张三", 10)
        self.assertEqual(
            svc.handle("c_zhang", "10.0.0.1", {"type": "submit", "answers": answers_right(3)}, now=300)[0][1]["score"],
            15,
        )
        start("c_li", "10.0.0.2", "李四", 11)
        self.assertEqual(
            svc.handle("c_li", "10.0.0.2", {"type": "submit", "answers": answers_right(total)}, now=200)[0][1]["score"],
            total * 5,
        )
        start("c_wang", "10.0.0.3", "王五", 12)
        self.assertEqual(
            svc.handle("c_wang", "10.0.0.3", {"type": "submit", "answers": answers_right(1)}, now=100)[0][1]["score"],
            5,
        )
        start("c_zhao", "10.0.0.4", "赵六", 150)
        svc.handle("c_zhao", "10.0.0.4", {"type": "get_question", "index": 1}, now=151)
        start("c_zhou", "10.0.0.5", "周九", 120)
        svc.handle("c_zhou", "10.0.0.5", {"type": "get_question", "index": 1}, now=121)
        svc.client_connected("c_qian", "10.0.0.6")
        self.assertEqual(
            svc.handle("c_qian", "10.0.0.6", {
                "type": "hello", "name": "钱七", "client_hash": client_expected_hash(),
            })[0][1]["type"],
            "handshake",
        )

        # 默认“按提交时间显示”：已结束按提交时间从早到晚（王五 100、李四 200、张三 300），
        # 然后答题中（同状态排一起），最后等待开始
        win.refresh_table()
        names = lambda: [win.table.item(r, 0).text() for r in range(win.table.rowCount())]
        statuses = lambda: [win.table.item(r, 3).text() for r in range(win.table.rowCount())]
        self.assertEqual(names(), ["王五", "李四", "张三", "赵六", "周九", "钱七"])
        self.assertEqual(statuses(), ["已结束", "已结束", "已结束", "答题中", "答题中", "等待开始"])
        self.assertEqual([r.name for r in win._grade_records()], names())

        # 切换到“按成绩显示”：已结束按分数从高到低（李四 25、张三 15、王五 5），
        # 正在测试（答题中）及其他状态仍排在下方，相同状态排在一起
        def choose_score():
            win.display_order_score_radio.setChecked(True)
            win.display_order_save_btn.click()

        QTimer.singleShot(0, choose_score)
        win.btn_display_order.click()
        self.assertEqual(win.cfg["display_order"], "score")
        self.assertEqual(names(), ["李四", "张三", "王五", "赵六", "周九", "钱七"])
        self.assertEqual(statuses(), ["已结束", "已结束", "已结束", "答题中", "答题中", "等待开始"])
        self.assertEqual([r.name for r in win._grade_records()], names())

        # 交卷一人后：余额/分数排序立即更新，新交卷者排到已完成组；再切回按提交时间
        self.assertEqual(
            svc.handle("c_zhao", "10.0.0.4", {"type": "submit", "answers": answers_right(total)}, now=400)[0][1]["score"],
            total * 5,
        )
        win.refresh_table()
        self.assertEqual(names(), ["李四", "赵六", "张三", "王五", "周九", "钱七"])
        self.assertEqual(statuses(), ["已结束", "已结束", "已结束", "已结束", "答题中", "等待开始"])

        def choose_submit_time():
            win.display_order_submit_radio.setChecked(True)
            win.display_order_save_btn.click()

        QTimer.singleShot(0, choose_submit_time)
        win.btn_display_order.click()
        self.assertEqual(win.cfg["display_order"], "submit_time")
        self.assertEqual(names(), ["王五", "李四", "张三", "赵六", "周九", "钱七"])

    # ---- 题目解析开关：勾选后写入配置并同步到服务 ----
    def test_explain_toggle_syncs_config_and_service(self):
        win = self.win
        self.assertFalse(win.explain_check.isChecked())
        self.assertFalse(win.service.state.show_explanation)
        win.explain_check.setChecked(True)
        self.assertTrue(win.service.state.show_explanation)
        self.assertTrue(load_config(self.cfg_path)["show_explanation_after_exam"])
        win.service.client_connected("x", "1.1.1.1")
        msg = win.service.handle("x", "1.1.1.1", {"type": "hello", "client_hash": client_expected_hash()})[0][1]
        self.assertTrue(msg["show_explanation"])
        win.explain_check.setChecked(False)
        self.assertFalse(win.service.state.show_explanation)
        self.assertFalse(load_config(self.cfg_path)["show_explanation_after_exam"])

    # ---- 次数用完后查看解析：复选框、配置与服务端同步 ----
    def test_explain_exhausted_toggle_syncs_config_and_service(self):
        win = self.win
        self.assertFalse(win.explain_exhausted_check.isChecked())
        self.assertFalse(win.service.state.show_explanation_when_attempts_exhausted)
        win.explain_exhausted_check.setChecked(True)
        self.assertTrue(win.service.state.show_explanation_when_attempts_exhausted)
        self.assertTrue(load_config(self.cfg_path)["show_explanation_when_attempts_exhausted"])
        # 旧开关保持关闭
        self.assertFalse(win.service.state.show_explanation)
        win.service.client_connected("x", "1.1.1.1")
        msg = win.service.handle("x", "1.1.1.1", {"type": "hello", "client_hash": client_expected_hash()})[0][1]
        self.assertTrue(msg["show_explanation_when_attempts_exhausted"])
        self.assertIn("explanation_available", msg)
        win.explain_exhausted_check.setChecked(False)
        self.assertFalse(win.service.state.show_explanation_when_attempts_exhausted)
        self.assertFalse(load_config(self.cfg_path)["show_explanation_when_attempts_exhausted"])

    # ---- 回归：配置已开启解析但本轮尚未点“开始考试”，不能查看解析 ----
    def test_explanation_not_available_before_exam_started_in_ui(self):
        errors: list[BaseException] = []

        def worker():
            try:
                # 真实 WebSocket 连接：握手立即下发“不可查看解析”，直连服务端请求也被拒绝
                with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                    ws.send(json.dumps(hello_payload()))
                    hs = self._recv_type(ws, "handshake")
                    assert hs["show_explanation"] is True, hs
                    assert hs["explanation_available"] is False, hs
                    assert hs["running"] is False, hs
                    ws.send(json.dumps({"type": "get_limits"}))
                    limits = self._recv_type(ws, "limits")
                    assert limits["explanation_available"] is False, limits
                    ws.send(json.dumps({"type": "get_explanation", "answers": []}))
                    err = self._recv_type(ws, "error")
                    assert err["message"] == "考试未开始，暂不能查看解析", err
                    assert "items" not in err, err

                    # 开始本轮（进行中）：仍然不可查看，且入口不会出现
                    self._run_in_main(lambda: self.win.btn_exam.click())
                    ws.send(json.dumps({"type": "get_explanation", "answers": []}))
                    err2 = self._recv_type(ws, "error")
                    assert "进行中" in err2["message"], err2

                    # 结束本轮：才允许查看解析
                    self._run_in_main(lambda: self.win.btn_exam.click())
                    ws.send(json.dumps({"type": "get_explanation", "answers": []}))
                    exp = self._recv_type(ws, "explanation")
                    assert exp["total"] > 0, exp
                    assert all(it["explanation"] for it in exp["items"]), exp

                # 勾选/取消解析开关会立即推送在线客户端
                with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                    ws.send(json.dumps(hello_payload()))
                    hs = self._recv_type(ws, "handshake")
                    assert hs["explanation_available"] is True, hs
                    # 切换/更新题库后回到“未开始”：旧轮次的解析权限立即失效
                    self._run_in_main(lambda: self.win._apply_active_file(str(QUESTION_FILE), save=False))
                    assert self._run_in_main(lambda: self.win.service.state.has_started) is True  # 同文件未变化：不打断
                    alt = Path(self.tmp.name) / "另一份题库.json"
                    shutil.copyfile(QUESTION_FILE, alt)
                    self._run_in_main(lambda: self.win._apply_active_file(str(alt), save=False))
                    assert self._run_in_main(lambda: self.win.service.state.has_started) is False
                    assert self._run_in_main(lambda: self.win.service.state.running) is False
                    pushed = self._recv_type(ws, "limits", 6)
                    assert pushed["explanation_available"] is False, pushed
                    ws.send(json.dumps({"type": "get_explanation"}))
                    err = self._recv_type(ws, "error")
                    assert err["message"] == "考试未开始，暂不能查看解析", err
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        # 在主线程里勾选解析开关（触发配置保存与服务同步）
        self.win.explain_check.setChecked(True)
        self.assertTrue(self.win.service.state.show_explanation)
        self.assertFalse(self.win.service.state.running)
        self.assertFalse(self.win.service.state.has_started)
        self._run_worker(worker)
        if errors:
            raise errors[0]

    def test_explain_exhausted_config_loaded_on_startup(self):
        self.cfg_path.write_text(json.dumps({
            "lan_ip": "127.0.0.1", "port": self.port, "points_per_question": 5,
            "files": [], "active_file": "", "initialized": True,
            "show_explanation_when_attempts_exhausted": True,
        }, ensure_ascii=False), encoding="utf-8")
        win2 = MainWindow(config_path=self.cfg_path, auto_start=False)
        try:
            self.assertTrue(win2.explain_exhausted_check.isChecked())
            self.assertTrue(win2.service.state.show_explanation_when_attempts_exhausted)
        finally:
            win2.bridge.stop()
            win2.close()
            win2.deleteLater()

    # ---- 停止考试：已连接客户端无需请求即可立即收到 exam_stopped ----
    def test_exam_stopped_is_pushed_immediately(self):
        errors: list[BaseException] = []
        log: list[str] = []

        def worker():
            try:
                with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                    ws.send(json.dumps({"type": "hello", "client_hash": client_expected_hash()}))
                    assert self._recv_type(ws, "handshake")["type"] == "handshake"
                    self._run_in_main(lambda: self.win.btn_exam.click())
                    ws.send(json.dumps({"type": "set_name", "name": "张三"}))
                    ack = self._recv_type(ws, "name_ack")
                    assert ack["name"] == "张三", ack
                    ws.send(json.dumps({"type": "get_question", "index": 1}))
                    assert self._recv_type(ws, "question")["type"] == "question"
                    log.append("answering before stop")

                    # 服务端点击“停止考试”，客户端不发送任何请求，直接阻塞等待推送
                    self._run_in_main(lambda: self.win.btn_exam.click())
                    pushed = self._recv_type(ws, "exam_stopped")
                    assert pushed["type"] == "exam_stopped" and pushed["message"] == "考试已停止", pushed
                    assert pushed.get("show_explanation") is False and pushed.get("running") is False, pushed
                    assert pushed.get("show_explanation_when_attempts_exhausted") is False, pushed
                    assert pushed.get("explanation_available") is False, pushed
                    log.append("pushed exam_stopped immediately")

                    # 停止后请求仍被拦截
                    ws.send(json.dumps({"type": "get_count"}))
                    assert self._recv_type(ws, "error") == {"type": "error", "message": "考试未开始"}
                    # 按钮恢复为“开始考试”
                    assert self._run_in_main(lambda: self.win.btn_exam.text()) == "开始考试"

                    # 再开始一轮：状态被清空，正常的停止不再误发第二次通知
                    self._run_in_main(lambda: self.win.btn_exam.click())
                    assert self._run_in_main(lambda: self.win.btn_exam.text()) == "停止考试"
                    ws.send(json.dumps({"type": "get_count"}))
                    resumed = self._recv_type(ws, "question_count")
                    assert resumed["type"] == "question_count" and resumed["total"] == 5, resumed
                    assert self._run_in_main(lambda: self.win.service.state.running)
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        self._run_worker(worker)
        if errors:
            raise errors[0]

    # ---- 3. 最长测试时间：定时器到点主动推送 exam_timeout ----
    def test_exam_timeout_is_pushed_by_timer(self):
        errors: list[BaseException] = []
        log: list[str] = []

        def worker():
            try:
                with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                    ws.send(json.dumps({"type": "hello", "client_hash": client_expected_hash()}))
                    assert self._recv_type(ws, "handshake")["type"] == "handshake"
                    # 通过设置页把单次最长测试时间设为 1 分钟（会保存到配置并同步到服务）
                    self._run_in_main(lambda: self.win.max_minutes_spin.setValue(1))
                    self._run_in_main(lambda: self.win.btn_exam.click())
                    ws.send(json.dumps({"type": "set_name", "name": "张三"}))
                    ack = self._recv_type(ws, "name_ack")
                    assert ack["name"] == "张三", ack
                    ws.send(json.dumps({"type": "get_question", "index": 1}))
                    assert self._recv_type(ws, "question")["type"] == "question"
                    log.append("started, waiting for server timeout push")

                    # 把该会话的开始时刻前移 61 秒，模拟已到期；前端句柄在服务 Qt 事件循环里被定时器发现
                    cid = self._run_in_main(lambda: list(self.win.service.sessions)[0])
                    self._run_in_main(lambda: setattr(self.win.service.sessions[cid], "started_at", time.time() - 61))
                    pushed = self._recv_type(ws, "exam_timeout", 6)
                    assert pushed["type"] == "exam_timeout" and pushed["message"] == "考试时间已到", pushed
                    assert pushed["elapsed_ms"] >= 60000, pushed
                    log.append(f"pushed exam_timeout: {pushed}")

                    # 超时后继续答题/提交被拒绝
                    ws.send(json.dumps({"type": "get_question", "index": 2}))
                    assert self._recv_type(ws, "error") == {"type": "error", "message": "考试时间已到"}
                    ws.send(json.dumps({"type": "get_count"}))
                    assert self._recv_type(ws, "error") == {"type": "error", "message": "考试时间已到"}

                    # 服务端表格显示超时状态与 0 分
                    row = self._run_in_main(lambda: self._row_values("first"))
                    assert row == ["张三", "127.0.0.1", "5/5", "已超时", "分数：0"], row
                    log.append(f"timeout row: {row}")
                    cfg = load_config(self.cfg_path)
                    assert cfg["max_exam_minutes"] == 1, cfg
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        self._run_worker(worker)
        if errors:
            raise errors[0]

    def _row_values(self, which: str = "first") -> list[str]:
        cid = list(self.win.service.sessions)[0 if which == "first" else -1]
        row = self.win._row_ids.index(cid)
        return [self.win.table.item(row, c).text() for c in range(5)]

    # ---- 4. 同一 IP 重测次数限制 ----
    def test_same_ip_second_client_rejected_while_first_answering(self):
        errors: list[BaseException] = []
        log: list[str] = []

        def worker():
            try:
                self._run_in_main(lambda: self.win.max_attempts_spin.setValue(1))
                self._run_in_main(lambda: self.win.btn_exam.click())
                with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws1:
                    ws1.send(json.dumps({"type": "hello", "client_hash": client_expected_hash()}))
                    assert self._recv_type(ws1, "handshake")["type"] == "handshake"
                    ws1.send(json.dumps({"type": "set_name", "name": "张三"}))
                    ack = self._recv_type(ws1, "name_ack")
                    assert ack["name"] == "张三", ack
                    log.append("first attempt allowed")
                    with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws2:
                        err = self._recv_type(ws2, "error")
                        assert err["type"] == "error" and err.get("code") == "duplicate_client", err
                        assert "已有客户端正在测试" in err["message"], err
                        log.append(f"second attempt blocked: {err['message']}")
                    # 第一条连接仍可继续答题
                    ws1.send(json.dumps({"type": "get_question", "index": 1}))
                    assert self._recv_type(ws1, "question")["type"] == "question"
                    self._run_in_main(lambda: self.win.btn_exam.click())
                    log.append("first connection unaffected")
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        self._run_worker(worker)
        if errors:
            raise errors[0]


    # ---- 右键原因对话框：可输入/选择预设、新增/删除预设、空输入用默认原因 ----
    def test_reason_dialog_default_preset_add_delete_and_persist(self):
        from app.ui import ReasonDialog, WheelSafeComboBox
        win = self.win
        saved: list[list[str]] = []
        dlg = ReasonDialog(
            win, "断开连接", "确定断开与张三(10.0.0.5)的连接吗", "断开连接原因",
            ["原因A", "原因B"], "默认原因", "确定断开", on_presets_changed=lambda p: saved.append(list(p)),
        )
        self.assertEqual(dlg.windowTitle(), "断开连接")
        self.assertEqual(dlg.heading_label.text(), "确定断开与张三(10.0.0.5)的连接吗")
        self.assertEqual(dlg.reason_label.text(), "断开连接原因")
        self.assertEqual(dlg.input.text(), "")
        self.assertFalse(dlg.preset_combo.isEditable())
        self.assertIsInstance(dlg.preset_combo, WheelSafeComboBox)
        self.assertEqual([dlg.preset_combo.itemText(i) for i in range(dlg.preset_combo.count())], ["原因A", "原因B"])
        wheel_evt = mock.Mock()
        dlg.preset_combo.wheelEvent(wheel_evt)
        wheel_evt.ignore.assert_called_once()
        dlg.confirm_btn.click()
        self.assertEqual(dlg.reason(), "默认原因")

        dlg2 = ReasonDialog(win, "断开连接", "标题", "断开连接原因", ["原因A"], "默认原因", "确定断开")
        dlg2.preset_combo.setCurrentIndex(0)   # 从下拉列表选择预设 → 填入输入框
        self.assertEqual(dlg2.input.text(), "原因A")
        dlg2.confirm_btn.click()
        self.assertEqual(dlg2.reason(), "原因A")

        dlg3 = ReasonDialog(win, "断开连接", "标题", "断开连接原因", ["原因A"], "默认原因", "确定断开")
        dlg3.input.setText("手动输入的原因")
        dlg3.confirm_btn.click()
        self.assertEqual(dlg3.reason(), "手动输入的原因")

        dlg4 = ReasonDialog(
            win, "断开连接", "标题", "断开连接原因", ["旧预设"], "默认原因", "确定断开",
            on_presets_changed=lambda p: saved.append(list(p)),
        )
        with mock.patch("app.ui.QInputDialog.getText", return_value=("新预设", True)):
            dlg4.add_preset_btn.click()
        self.assertEqual(dlg4.presets, ["旧预设", "新预设"])
        self.assertEqual(dlg4.preset_combo.currentText(), "新预设")
        self.assertEqual(dlg4.input.text(), "新预设")
        self.assertEqual(saved[-1], ["旧预设", "新预设"])
        self.assertIn("已新增预设", dlg4.preset_hint.text())
        with mock.patch("app.ui.QInputDialog.getText", return_value=("新预设", True)):
            dlg4.add_preset_btn.click()
        self.assertEqual(dlg4.presets, ["旧预设", "新预设"])
        self.assertIn("已存在", dlg4.preset_hint.text())
        dlg4.delete_preset_btn.click()
        self.assertEqual(dlg4.presets, ["旧预设"])
        self.assertEqual(dlg4.input.text(), "")
        self.assertEqual(saved[-1], ["旧预设"])
        self.assertIn("已删除预设", dlg4.preset_hint.text())

        # 通过 _ask_reason 走真实模态：输入原因 + 空输入默认原因 + 对话内新增预设并持久化到配置
        seen: dict = {}

        def interact_custom():
            d = win.last_reason_dialog
            seen["heading"] = d.heading_label.text()
            seen["default"] = d.default_reason
            d.input.setText("测试原因")
            d.confirm_btn.click()

        QTimer.singleShot(0, interact_custom)
        ok, reason = win._ask_reason(
            "断开连接", "确定断开与张三(10.0.0.5)的连接吗", "断开连接原因", "默认原因", "确定断开",
        )
        self.assertEqual((ok, reason), (True, "测试原因"))
        self.assertEqual(seen["heading"], "确定断开与张三(10.0.0.5)的连接吗")

        QTimer.singleShot(0, lambda: win.last_reason_dialog.confirm_btn.click())
        ok, reason = win._ask_reason("断开连接", "标题", "断开连接原因", "默认原因", "确定断开")
        self.assertEqual((ok, reason), (True, "默认原因"))

        with mock.patch("app.ui.QInputDialog.getText", return_value=("新保存预设", True)):
            def interact_add():
                d = win.last_reason_dialog
                d.add_preset_btn.click()
                d.confirm_btn.click()
            QTimer.singleShot(0, interact_add)
            ok, reason = win._ask_reason("断开连接", "标题", "断开连接原因", "默认原因", "确定")
        self.assertEqual((ok, reason), (True, "新保存预设"))
        self.assertIn("新保存预设", load_config(self.cfg_path)["reason_presets"])

        # 取消对话框不改任何东西
        QTimer.singleShot(0, lambda: win.last_reason_dialog.cancel_btn.click())
        self.assertEqual(win._ask_reason("断开连接", "标题", "断开连接原因", "默认原因"), (False, ""))

    # ---- 列表右键菜单 + 五类操作：载荷/断开/反馈/状态 ----
    def test_client_context_menu_and_teacher_actions(self):
        from app.server_core import (
            DEFAULT_DISCONNECT_REASON, DEFAULT_PERMANENT_BAN_REASON,
            DEFAULT_SUBMIT_REASON, DEFAULT_TEMP_BAN_REASON,
        )

        win = self.win
        svc = win.service
        qs = win._questions
        svc.start_exam(qs, 5)

        def add(cid: str, ip: str, name: str, start: bool = True) -> None:
            svc.client_connected(cid, ip)
            payload = hello_payload()
            payload["name"] = name
            self.assertEqual(svc.handle(cid, ip, payload)[0][1]["type"], "handshake")
            if start:
                svc.handle(cid, ip, {"type": "set_name", "name": name, "new_attempt": True})
                svc.handle(cid, ip, {"type": "get_question", "index": 1})

        add("c1", "10.0.0.5", "张三")
        add("c2", "10.0.0.6", "李四")
        add("c3", "10.0.0.7", "王五")
        add("c4", "10.0.0.8", "赵六")
        add("c5", "10.0.0.9", "钱七", start=False)
        win.refresh_table()

        # 右键菜单项（顺序与文字）
        self.assertEqual(win.table.contextMenuPolicy(), Qt.CustomContextMenu)
        menu = win._build_client_context_menu("c1")
        labels = [a.text() for a in menu.actions() if not a.isSeparator()]
        self.assertEqual(labels, [
            "断开连接", "立即交卷", "设置考试次数", "设置剩余时间",
            "临时封禁该ip", "封禁该ip", "发送消息",
        ])
        self.assertEqual([a.text() for a in menu.actions() if a.isSeparator()], [""])

        ask_calls: list = []
        msg_calls: list = []
        infos: list = []
        warnings: list = []
        sent: list = []
        closed: list = []

        def fake_ask(title, heading, label, default, confirm="确定"):
            ask_calls.append((title, heading, label, default, confirm))
            return True, "老师自定义原因"

        orig_send, orig_close = win.bridge.send_json, win.bridge.close_client
        win._ask_reason = fake_ask
        win.bridge.send_json = lambda cid, payload: sent.append((cid, payload)) or True
        win.bridge.close_client = lambda cid, code=1008, reason="": closed.append((cid, code, reason)) or True
        try:
            with mock.patch("app.ui.QMessageBox.information",
                            side_effect=lambda parent, title, text: infos.append((title, text))), \
                 mock.patch("app.ui.QMessageBox.warning",
                            side_effect=lambda parent, title, text: warnings.append((title, text))):
                # 1) 断开连接
                win._action_disconnect_client("c1")
                self.assertEqual(ask_calls[-1][:4], (
                    "断开连接", "确定断开与张三(10.0.0.5)的连接吗", "断开连接原因", DEFAULT_DISCONNECT_REASON,
                ))
                self.assertEqual(sent[-1], ("c1", {
                    "type": "server_notice", "action": "disconnect",
                    "title": "老师已断开连接", "reason": "老师自定义原因",
                    "detail": "原因：老师自定义原因\n你可以点击“重新连接”重新开始测试，或联系老师。",
                }))
                self.assertEqual(closed[-1], ("c1", 1008, "server_disconnect"))
                self.assertIn("已断开与张三(10.0.0.5)的连接", infos[-1][1])
                self.assertIn("已断开与张三(10.0.0.5)的连接", win.statusBar().currentMessage())

                # 2) 立即交卷：发指令 + 清空剩余次数；模拟客户端 force 提交后结算并带提示
                win._action_force_submit_client("c2")
                self.assertEqual(ask_calls[-1][:4], (
                    "立即交卷", "确定要求李四(10.0.0.6)立即交卷吗", "立即交卷原因", DEFAULT_SUBMIT_REASON,
                ))
                self.assertEqual(sent[-1], ("c2", {
                    "type": "teacher_force_submit", "title": "老师已要求立即交卷", "reason": "老师自定义原因",
                }))
                self.assertIn("立即交卷", infos[-1][1])
                self.assertEqual(svc.remaining_attempts("10.0.0.6"), 0)
                res = svc.handle("c2", "10.0.0.6", {
                    "type": "submit", "force": True, "elapsed_ms": 1000,
                    "answers": [{"id": qs[0]["id"], "answer": qs[0]["answer"]}],
                })[0][1]
                self.assertEqual(res["type"], "result")
                self.assertEqual(res["teacher_title"], "老师已要求立即交卷")
                self.assertEqual(res["teacher_detail"], (
                    "原因：老师自定义原因\n你的答卷已提交，本次成绩 5 分。请联系老师了解后续安排。"
                ))
                self.assertTrue(svc.sessions["c2"].finished)
                self.assertEqual(svc.remaining_attempts("10.0.0.6"), 0)

                # 3) 临时封禁该 ip
                win._action_ban_client("c3", False)
                self.assertEqual(ask_calls[-1][:4], (
                    "临时封禁该ip", "确定临时封禁王五(10.0.0.7)吗", "临时封禁原因", DEFAULT_TEMP_BAN_REASON,
                ))
                self.assertEqual(sent[-1][1]["action"], "temp_ban")
                self.assertEqual(sent[-1][1]["reason"], "老师自定义原因")
                self.assertEqual(sent[-1][1]["title"], "你已被暂时限制连接")
                self.assertEqual(sent[-1][1]["detail"], "原因：老师自定义原因\n本轮考试结束前无法进入答题。如果老师已经解除限制，可以点击“尝试重连”。")
                self.assertEqual(closed[-1], ("c3", 1008, "temp_ban"))
                self.assertEqual(svc.ip_temp_bans["10.0.0.7"], "老师自定义原因")
                self.assertIn("本轮考试结束或开始新一轮后会自动解除", infos[-1][1])
                menu_temp = {a.text(): a for a in win._build_client_context_menu("c3").actions() if not a.isSeparator()}
                self.assertIn("解除临时封禁", menu_temp)
                self.assertTrue(menu_temp["解除临时封禁"].isEnabled())
                win._action_unban_client("c3", False)
                self.assertNotIn("10.0.0.7", svc.ip_temp_bans)
                self.assertIn("已解除对 王五(10.0.0.7) 的临时封禁", infos[-1][1])

                # 4) 永久封禁该 ip
                win._action_ban_client("c4", True)
                self.assertEqual(ask_calls[-1][:4], (
                    "封禁该ip", "确定封禁赵六(10.0.0.8)吗", "封禁原因", DEFAULT_PERMANENT_BAN_REASON,
                ))
                self.assertEqual(sent[-1][1]["action"], "ban_forever")
                self.assertEqual(sent[-1][1]["title"], "你已被限制连接")
                self.assertEqual(sent[-1][1]["detail"], "原因：老师自定义原因\n请联系老师。如果老师已经解除限制，可以点击“尝试重连”。")
                self.assertEqual(closed[-1], ("c4", 1008, "ban_forever"))
                self.assertEqual(svc.ip_permanent_bans["10.0.0.8"], "老师自定义原因")
                self.assertIn("重启服务端后会自动解除", infos[-1][1])
                menu_perm = {a.text(): a for a in win._build_client_context_menu("c4").actions() if not a.isSeparator()}
                self.assertIn("解除封禁", menu_perm)
                self.assertFalse(menu_perm["临时封禁该ip"].isEnabled())
                win._action_unban_client("c4", True)
                self.assertNotIn("10.0.0.8", svc.ip_permanent_bans)
                self.assertIn("已解除对 赵六(10.0.0.8) 的封禁", infos[-1][1])

                # 5) 发送消息
                win._ask_message = lambda label: (msg_calls.append(label) or True, "请认真作答")
                win._action_send_message("c5")
                self.assertEqual(msg_calls[-1], "钱七(10.0.0.9)")
                self.assertEqual(sent[-1], ("c5", {"type": "server_message", "information": "请认真作答"}))
                self.assertEqual(infos[-1], ("操作成功", "消息发送成功"))
                self.assertEqual(win.statusBar().currentMessage(), "消息发送成功")

                # 消息为空 → 警告反馈，不发送
                sent_before = len(sent)
                win._ask_message = lambda label: (True, "   ")
                win._action_send_message("c5")
                self.assertEqual(len(sent), sent_before)
                self.assertIn("消息内容不能为空", warnings[-1][1])

                # 取消原因对话框 → 不发送/不修改
                sent_before, closed_before = len(sent), len(closed)
                win._ask_reason = lambda *a, **k: (False, "")
                win._action_disconnect_client("c5")
                self.assertEqual((len(sent), len(closed)), (sent_before, closed_before))
        finally:
            win.bridge.send_json, win.bridge.close_client = orig_send, orig_close

    def test_reconnected_client_actions_target_live_session_not_old_row(self):
        """列表保留已完成旧行时，客户端重连后右键的断开连接/发送消息应作用于新的在线会话，而非提示离线。"""
        win = self.win
        svc = win.service
        qs = win._questions
        svc.start_exam(qs, 5)
        ip = "10.0.0.5"
        svc.client_connected("c1", ip)
        p1 = hello_payload()
        p1["name"] = "张三"
        self.assertEqual(svc.handle("c1", ip, p1)[0][1]["type"], "handshake")
        svc.handle("c1", ip, {"type": "set_name", "name": "张三", "new_attempt": True})
        answers = [{"id": q["id"], "answer": q["answer"]} for q in qs]
        res = svc.handle("c1", ip, {"type": "submit", "answers": answers})[0][1]
        self.assertEqual((res["type"], res["score"]), ("result", 25))
        svc.client_disconnected("c1")
        # 学生重新打开/刷新客户端：新会话 c2 已在线（握手沿用姓名），尚未开始新的作答
        svc.client_connected("c2", ip)
        p2 = hello_payload()
        p2["name"] = "张三"
        hs = svc.handle("c2", ip, p2)[0][1]
        self.assertEqual((hs["type"], hs["name"]), ("handshake", "张三"))
        self.assertTrue(svc.sessions["c2"].connected)
        win.refresh_table()
        # 列表按既有规则仍显示 c1 的已完成成绩行（行 id 仍是旧会话 c1）
        self.assertEqual(win._row_ids, ["c1"])
        self.assertEqual((win.table.item(0, 0).text(), win.table.item(0, 3).text()), ("张三", "已结束"))
        # 但右键操作解析到同一 IP 当前在线的 c2
        self.assertEqual(win._resolve_action_session("c1").client_id, "c2")
        self.assertEqual(win._resolve_action_cid("c1"), "c2")
        menu = {a.text(): a for a in win._build_client_context_menu("c1").actions() if not a.isSeparator()}
        self.assertIn("断开连接", menu)

        sent: list = []
        closed: list = []
        infos: list = []
        warnings: list = []
        orig_send, orig_close = win.bridge.send_json, win.bridge.close_client
        win.bridge.send_json = lambda cid, payload: sent.append((cid, payload)) or True
        win.bridge.close_client = lambda cid, code=1008, reason="": closed.append((cid, code, reason)) or True
        win._ask_message = lambda label: (True, "请认真作答")
        win._ask_reason = lambda *a, **k: (True, "测试原因")
        try:
            with mock.patch("app.ui.QMessageBox.information",
                            side_effect=lambda parent, title, text: infos.append((title, text))), \
                 mock.patch("app.ui.QMessageBox.warning",
                            side_effect=lambda parent, title, text: warnings.append((title, text))):
                # 用列表行的旧 id 调用：发送消息实际发给在线 c2
                win._action_send_message("c1")
                self.assertEqual(sent[-1], ("c2", {"type": "server_message", "information": "请认真作答"}))
                self.assertNotIn("离线", infos[-1][1])
                self.assertEqual(warnings, [])
                # 用列表行的旧 id 调用：断开连接实际断开在线 c2
                win._action_disconnect_client("c1")
                self.assertEqual(sent[-1][0], "c2")
                self.assertEqual(sent[-1][1]["action"], "disconnect")
                self.assertEqual(closed[-1], ("c2", 1008, "server_disconnect"))
                self.assertIn("已断开与张三(10.0.0.5)的连接", infos[-1][1])
                self.assertNotIn("离线", infos[-1][1])
                self.assertTrue(svc.sessions["c2"].kicked_by_teacher)
                self.assertFalse(svc.sessions["c1"].kicked_by_teacher)
                self.assertEqual(warnings, [])
        finally:
            win.bridge.send_json, win.bridge.close_client = orig_send, orig_close

    def test_force_submit_on_waiting_client_only_notifies_teacher(self):
        """对尚未开始答题的在线客户端点击“立即交卷”：不向客户端发送任何提示，只在服务端弹窗告知老师。"""
        win = self.win
        svc = win.service
        svc.start_exam(win._questions, 5)
        ip = "10.0.0.9"
        svc.client_connected("c1", ip)
        hp = hello_payload()
        hp["name"] = "等待考生"
        self.assertEqual(svc.handle("c1", ip, hp)[0][1]["type"], "handshake")
        sent: list = []
        infos: list = []
        warnings: list = []
        orig_send = win.bridge.send_json
        win.bridge.send_json = lambda cid, payload: sent.append((cid, payload)) or True
        win._ask_reason = lambda *a, **k: (True, "测试交卷")
        try:
            with mock.patch("app.ui.QMessageBox.information",
                            side_effect=lambda parent, title, text: infos.append((title, text))), \
                 mock.patch("app.ui.QMessageBox.warning",
                            side_effect=lambda parent, title, text: warnings.append((title, text))):
                win._action_force_submit_client("c1")
            self.assertEqual(sent, [])   # 未开始答题：不向客户端发送任何消息/提示层
            self.assertEqual(warnings, [])
            self.assertEqual(len(infos), 1)
            self.assertIn("等待考生", infos[0][1])
            self.assertIn("尚未开始答题", infos[0][1])
            self.assertIn("无需交卷", infos[0][1])
            self.assertEqual(win.statusBar().currentMessage(), infos[0][1])
            # 原“立即交卷”服务端状态仍保留：该 IP 本轮不能再开始新测试
            self.assertEqual(svc.remaining_attempts(ip), 0)
            self.assertIn(ip, svc.ip_retest_cleared)
        finally:
            win.bridge.send_json = orig_send


class ThemeAndFontTests(unittest.TestCase):
    """浅色固定配色、下拉列表可读性、标准粗体字重回归（防止深色模式白底白字）。"""

    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([sys.argv[0]])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "config.json"
        qdir = ROOT / "questions"
        files = [str((qdir / n).resolve()) for n in ("信息技术基础(样例题目).json", "网络与安全(样例题目).json")]
        self.cfg_path.write_text(json.dumps({
            "lan_ip": "127.0.0.1", "port": 7891, "points_per_question": 1,
            "shuffle_questions": True, "show_explanation_after_exam": True,
            "files": files, "active_file": files[0], "initialized": True,
        }, ensure_ascii=False), encoding="utf-8")
        self.windows: list[MainWindow] = []

    def tearDown(self):
        for win in self.windows:
            win.bridge.stop()
            win.close()
            win.deleteLater()
        self.qt.processEvents()
        self.tmp.cleanup()

    def _new_window(self) -> MainWindow:
        win = MainWindow(config_path=self.cfg_path, auto_start=False)
        self.windows.append(win)
        return win

    def test_forced_light_theme_keeps_combo_items_and_checks_readable(self):
        from PySide6.QtGui import QColor, QFont, QPalette

        # 模拟 Windows 深色模式给应用注入的深色原生调色板（白字 + 黑底）
        dark = self.qt.palette()
        for role in (QPalette.WindowText, QPalette.Text, QPalette.ButtonText, QPalette.ToolTipText):
            dark.setColor(role, QColor("#ffffff"))
        for role in (QPalette.Base, QPalette.Window, QPalette.Button, QPalette.ToolTipBase):
            dark.setColor(role, QColor("#000000"))
        self.qt.setPalette(dark)
        self.qt.setFont(QFont("Microsoft YaHei UI", 9))
        win = self._new_window()

        pal = self.qt.palette()
        self.assertEqual(pal.color(QPalette.Text), QColor("#1f2d49"))
        self.assertEqual(pal.color(QPalette.ButtonText), QColor("#1f2d49"))
        self.assertEqual(pal.color(QPalette.WindowText), QColor("#000000"))
        self.assertEqual(pal.color(QPalette.Base), QColor("#ffffff"))
        self.assertEqual(pal.color(QPalette.Window), QColor("#f3f6fb"))
        self.assertEqual(pal.color(QPalette.Disabled, QPalette.Text), QColor("#94a3b8"))

        # 两个题库都在下拉列表里，且每项都有明确的前景/背景色
        combo = win.file_combo
        self.assertEqual(combo.count(), 2)
        self.assertEqual(combo.currentText(), "信息技术基础(样例题目).json")
        for row in range(combo.count()):
            self.assertTrue(combo.itemText(row).endswith(".json"))
            self.assertEqual(combo.itemData(row, Qt.ForegroundRole), QColor("#1f2d49"))
            self.assertEqual(combo.itemData(row, Qt.BackgroundRole), QColor("#ffffff"))
            self.assertEqual(combo.model().index(row, 0).data(Qt.ForegroundRole), QColor("#1f2d49"))
            self.assertEqual(combo.model().index(row, 0).data(Qt.BackgroundRole), QColor("#ffffff"))
        self.assertEqual(combo.palette().color(QPalette.ButtonText), QColor("#1f2d49"))
        self.assertEqual(combo.view().palette().color(QPalette.Base), QColor("#ffffff"))
        self.assertEqual(win.shuffle_check.palette().color(QPalette.WindowText), QColor("#1f2d49"))

    def test_section_titles_use_standard_bold_weight(self):
        import re
        from PySide6.QtGui import QFont
        from PySide6.QtWidgets import QGroupBox

        import app.ui as ui_module
        weights = set(re.findall(r"font-weight:\s*(\d+)", ui_module.STYLE))
        self.assertTrue(weights)
        self.assertLessEqual(weights, {"700"})  # 只使用常规 400 与标准粗体 700，不出现 600/800 等非标准字重
        win = self._new_window()
        groups = {g.title(): g for g in win.findChildren(QGroupBox)}
        for title in ("出题顺序", "题目解析", "考试限制", "题库管理", "客户端完整性校验"):
            self.assertIn(title, groups)
            font = groups[title].font()
            # 控件实际请求标准 Bold(700)：在装有雅黑等字体的机器上可精确匹配到粗体字形。
            # 不断言 QFontInfo：offscreen 测试平台没有字体目录，无法解析实际字体。
            self.assertEqual(font.weight(), QFont.Weight.Bold, title)
            self.assertTrue(font.bold(), title)
            self.assertGreaterEqual(font.weight(), 700, title)

    # ---- 客户端完整性校验设置项 ----
    def test_integrity_settings_exist_and_sync(self):
        win = self._new_window()
        # 两个新复选框位于设置页，默认勾选（保持原校验行为并开启篡改后禁连）
        for w in (win.integrity_check, win.block_tampered_check, win.integrity_hint, win.block_tampered_hint):
            self.assertTrue(win.page_settings.isAncestorOf(w), w)
        self.assertEqual(win.integrity_check.text(), "是否开启客户端完整性校验")
        self.assertEqual(win.block_tampered_check.text(), "检测到篡改单轮考试禁止再次连接")
        self.assertTrue(win.integrity_check.isChecked())
        self.assertTrue(win.block_tampered_check.isChecked())
        self.assertTrue(win.service.state.verify_integrity)
        self.assertTrue(win.service.state.block_tampered_reconnect)
        # 取消勾选：立即保存到配置并同步到服务
        win.integrity_check.setChecked(False)
        self.assertIs(load_config(self.cfg_path)["client_integrity_check"], False)
        self.assertFalse(win.service.state.verify_integrity)
        win.block_tampered_check.setChecked(False)
        self.assertIs(load_config(self.cfg_path)["block_tampered_reconnect"], False)
        self.assertFalse(win.service.state.block_tampered_reconnect)
        # 重新勾选
        win.integrity_check.setChecked(True)
        self.assertIs(load_config(self.cfg_path)["client_integrity_check"], True)
        self.assertTrue(win.service.state.verify_integrity)
        # 其它设置变化不影响这两个开关
        win.shuffle_check.setChecked(True)
        self.assertTrue(win.service.state.verify_integrity)
        self.assertFalse(win.service.state.block_tampered_reconnect)

    def test_integrity_settings_persist_across_restart(self):
        from tests.test_qt_e2e import free_port
        port = free_port()
        self.cfg_path.write_text(json.dumps({
            "lan_ip": "127.0.0.1", "port": port, "points_per_question": 5,
            "files": [str(QUESTION_FILE.resolve())], "active_file": str(QUESTION_FILE.resolve()),
            "initialized": True, "client_integrity_check": False, "block_tampered_reconnect": False,
        }, ensure_ascii=False), encoding="utf-8")
        win2 = MainWindow(config_path=self.cfg_path, auto_start=False)
        try:
            self.assertFalse(win2.integrity_check.isChecked())
            self.assertFalse(win2.block_tampered_check.isChecked())
            self.assertFalse(win2.service.state.verify_integrity)
            self.assertFalse(win2.service.state.block_tampered_reconnect)
        finally:
            win2.bridge.stop()
            win2.close()
            win2.deleteLater()
        # 旧配置没有这两个键：默认开启
        self.cfg_path.write_text(json.dumps({
            "lan_ip": "127.0.0.1", "port": port, "points_per_question": 5,
            "files": [str(QUESTION_FILE.resolve())], "active_file": str(QUESTION_FILE.resolve()),
            "initialized": True,
        }, ensure_ascii=False), encoding="utf-8")
        win3 = MainWindow(config_path=self.cfg_path, auto_start=False)
        try:
            self.assertTrue(win3.integrity_check.isChecked())
            self.assertTrue(win3.block_tampered_check.isChecked())
            self.assertTrue(win3.service.state.verify_integrity)
            self.assertTrue(win3.service.state.block_tampered_reconnect)
        finally:
            win3.bridge.stop()
            win3.close()
            win3.deleteLater()

    # ---- 客户端防截屏设置项：默认关闭；开关保存/同步/实时推送/状态提示 ----
    def test_screenshot_guard_setting_sync_push_and_persist(self):
        win = self._new_window()
        svc = win.service
        self.assertTrue(win.page_settings.isAncestorOf(win.screenshot_check))
        self.assertTrue(win.page_settings.isAncestorOf(win.screenshot_hint))
        self.assertEqual(win.screenshot_check.text(), "是否开启客户端防截屏")
        self.assertFalse(win.screenshot_check.isChecked())
        self.assertFalse(svc.state.prevent_screenshot)
        self.assertIs(load_config(self.cfg_path)["prevent_screenshot"], False)
        # 连接一个已通过完整性校验的客户端（hello_payload 默认地址哈希；动态 provider 兼容缺省 ws_url）
        svc.client_connected("c1", "10.0.0.5")
        hp = hello_payload()
        hp["name"] = "张三"
        hs = svc.handle("c1", "10.0.0.5", hp)[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertIs(hs["prevent_screenshot"], False)
        sent: list = []
        orig_send = win.bridge.send_json
        win.bridge.send_json = lambda cid, payload: sent.append((cid, payload)) or True
        try:
            win.screenshot_check.setChecked(True)
            self.assertIs(load_config(self.cfg_path)["prevent_screenshot"], True)
            self.assertTrue(svc.state.prevent_screenshot)
            self.assertTrue(any(
                cid == "c1" and msg.get("type") == "limits" and msg.get("prevent_screenshot") is True
                for cid, msg in sent
            ))
            self.assertIn("已开启客户端防截屏", win.statusBar().currentMessage())
            # 客户端上报触发截屏保护：服务端记录次数/方式，老师状态栏提示
            win._on_message("c1", "10.0.0.5", {"type": "screenshot_attempt", "method": "PrintScreen"})
            s = svc.sessions["c1"]
            self.assertEqual((s.screenshot_attempts, s.last_screenshot_method), (1, "PrintScreen"))
            status = win.statusBar().currentMessage()
            self.assertIn("张三", status)
            self.assertIn("防截屏", status)
            self.assertIn("PrintScreen", status)
            # 新窗口从配置恢复为开启
            win2 = self._new_window()
            self.assertTrue(win2.screenshot_check.isChecked())
            self.assertTrue(win2.service.state.prevent_screenshot)
            # 关闭：保存并实时推送 False；不再记录新的截屏上报
            sent.clear()
            win.screenshot_check.setChecked(False)
            self.assertIs(load_config(self.cfg_path)["prevent_screenshot"], False)
            self.assertFalse(svc.state.prevent_screenshot)
            self.assertTrue(any(
                cid == "c1" and msg.get("type") == "limits" and msg.get("prevent_screenshot") is False
                for cid, msg in sent
            ))
            self.assertIn("已关闭客户端防截屏", win.statusBar().currentMessage())
            win._on_message("c1", "10.0.0.5", {"type": "screenshot_attempt", "method": "Win+Shift+S"})
            self.assertEqual((s.screenshot_attempts, s.last_screenshot_method), (1, "PrintScreen"))
            self.assertIn("已关闭客户端防截屏", win.statusBar().currentMessage())
        finally:
            win.bridge.send_json = orig_send

    def test_add_attempts_and_time_dialogs_and_actions(self):
        from app.ui import AmountDialog
        win = self._new_window()
        svc = win.service
        svc.set_limits(max_attempts_per_ip=1, max_exam_minutes=1)
        svc.start_exam(win._questions, 5)
        ip = "10.0.0.5"
        svc.client_connected("c1", ip)
        hp = hello_payload()
        hp["name"] = "张三"
        self.assertEqual(svc.handle("c1", ip, hp)[0][1]["type"], "handshake")
        svc.handle("c1", ip, {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.handle("c1", ip, {"type": "get_question", "index": 1})
        s = svc.sessions["c1"]
        self.assertEqual(svc.remaining_attempts(ip), 0)

        # 弹窗外观/默认值：次数默认 1 次，时间默认 1 分钟
        dlg = AmountDialog(
            win, "设置考试次数", "设置张三(10.0.0.5)的考试次数", "剩余次数：0 次",
            "设置次数（正数增加，负数减少）：", 1, "次", "确定设置", minimum=-999, maximum=999,
        )
        self.assertEqual(dlg.windowTitle(), "设置考试次数")
        self.assertEqual(dlg.heading_label.text(), "设置张三(10.0.0.5)的考试次数")
        self.assertEqual(dlg.info_label.text(), "剩余次数：0 次")
        self.assertEqual(dlg.amount_label.text(), "设置次数（正数增加，负数减少）：")
        self.assertEqual((dlg.amount_spin.value(), dlg.amount_spin.suffix()), (1, " 次"))
        self.assertEqual((dlg.amount_spin.minimum(), dlg.amount_spin.maximum()), (-999, 999))
        dlg.amount_spin.setValue(3)
        dlg.confirm_btn.click()
        self.assertEqual(dlg.amount(), 3)
        dlg2 = AmountDialog(
            win, "设置剩余时间", "设置张三(10.0.0.5)的剩余时间", "剩余时间：01:00",
            "设置时间（正数增加，负数减少）：", 1, "分钟", "确定设置", minimum=-1440, maximum=1440,
        )
        self.assertEqual(dlg2.windowTitle(), "设置剩余时间")
        self.assertEqual(dlg2.heading_label.text(), "设置张三(10.0.0.5)的剩余时间")
        self.assertEqual(dlg2.info_label.text(), "剩余时间：01:00")
        self.assertEqual(dlg2.amount_label.text(), "设置时间（正数增加，负数减少）：")
        self.assertEqual((dlg2.amount_spin.value(), dlg2.amount_spin.suffix()), (1, " 分钟"))
        self.assertEqual((dlg2.amount_spin.minimum(), dlg2.amount_spin.maximum()), (-1440, 1440))
        dlg2.amount_spin.setValue(-2)
        dlg2.confirm_btn.click()
        self.assertEqual(dlg2.amount(), -2)

        menu = {a.text(): a for a in win._build_client_context_menu("c1").actions() if not a.isSeparator()}
        self.assertIn("设置考试次数", menu)
        self.assertIn("设置剩余时间", menu)

        sent: list = []
        infos: list = []
        warnings: list = []
        calls: list = []
        orig_send = win.bridge.send_json
        win.bridge.send_json = lambda cid, payload: sent.append((cid, payload)) or True
        try:
            win._ask_amount = lambda *args, **kwargs: (calls.append((args, kwargs)) or 2)
            with mock.patch("app.ui.QMessageBox.information",
                            side_effect=lambda parent, title, text: infos.append((title, text))), \
                 mock.patch("app.ui.QMessageBox.warning",
                            side_effect=lambda parent, title, text: warnings.append((title, text))):
                win._action_add_attempts("c1")
                ask_args, ask_kwargs = calls[-1]
                self.assertEqual(ask_args, (
                    "设置考试次数", "设置张三(10.0.0.5)的考试次数", "剩余次数：0 次",
                    "设置次数（正数增加，负数减少）：", 1, "次", "确定设置",
                ))
                self.assertEqual(ask_kwargs, {"minimum": -999, "maximum": 999})
                self.assertEqual(svc.remaining_attempts(ip), 2)
                self.assertIn("已为张三(10.0.0.5)设置考试次数 +2 次", infos[-1][1])
                self.assertIn("当前剩余次数：2 次", infos[-1][1])
                self.assertTrue(any(
                    cid == "c1" and msg.get("type") == "limits" and msg.get("remaining_attempts") == 2
                    for cid, msg in sent
                ))
                win.refresh_table()
                row = [win.table.item(0, c).text() for c in range(11)]
                self.assertEqual(row[7], "2")

                # 设置负数次数：减少剩余次数（-1 次），并立即推送新的剩余次数
                sent.clear()
                win._ask_amount = lambda *args, **kwargs: (calls.append((args, kwargs)) or -1)
                win._action_add_attempts("c1")
                self.assertEqual(calls[-1][0][4], 1)
                self.assertEqual(calls[-1][1], {"minimum": -999, "maximum": 999})
                self.assertEqual(svc.remaining_attempts(ip), 1)
                self.assertIn("已为张三(10.0.0.5)设置考试次数 -1 次", infos[-1][1])
                self.assertIn("当前剩余次数：1 次", infos[-1][1])
                self.assertTrue(any(
                    cid == "c1" and msg.get("type") == "limits" and msg.get("remaining_attempts") == 1
                    for cid, msg in sent
                ))
                win.refresh_table()
                row = [win.table.item(0, c).text() for c in range(11)]
                self.assertEqual(row[7], "1")

                before_rem = svc.remaining_seconds(s, time.time())
                sent.clear()
                win._ask_amount = lambda *args, **kwargs: (calls.append((args, kwargs)) or 2)
                win._action_add_time("c1")
                ask_args, ask_kwargs = calls[-1]
                self.assertEqual(ask_args[0], "设置剩余时间")
                self.assertEqual(ask_args[1], "设置张三(10.0.0.5)的剩余时间")
                self.assertTrue(ask_args[2].startswith("剩余时间："))
                self.assertEqual(ask_args[3:], ("设置时间（正数增加，负数减少）：", 1, "分钟", "确定设置"))
                self.assertEqual(ask_kwargs, {"minimum": -1440, "maximum": 1440})
                self.assertGreater(s.extra_time_seconds, 0)
                after_rem = svc.remaining_seconds(s, time.time())
                self.assertGreaterEqual(after_rem, (before_rem or 0) + 119)
                self.assertIn("已为张三(10.0.0.5)设置剩余时间 +2 分钟", infos[-1][1])
                self.assertIn("当前剩余时间：", infos[-1][1])
                self.assertTrue(any(
                    cid == "c1" and msg.get("type") == "limits"
                    and isinstance(msg.get("remaining_seconds"), int)
                    and msg["remaining_seconds"] >= (before_rem or 0) + 119
                    for cid, msg in sent
                ))
                self.assertEqual(warnings, [])

                # 设置负数时间：减少剩余时间（-1 分钟），并立即推送新的倒计时
                before_neg = svc.remaining_seconds(s, time.time())
                sent.clear()
                win._ask_amount = lambda *args, **kwargs: (calls.append((args, kwargs)) or -1)
                win._action_add_time("c1")
                self.assertEqual(calls[-1][0][4], 1)
                self.assertEqual(calls[-1][1], {"minimum": -1440, "maximum": 1440})
                after_neg = svc.remaining_seconds(s, time.time())
                self.assertLessEqual(after_neg, (before_neg or 0) - 58)
                self.assertIn("已为张三(10.0.0.5)设置剩余时间 -1 分钟", infos[-1][1])
                self.assertTrue(any(
                    cid == "c1" and msg.get("type") == "limits"
                    and isinstance(msg.get("remaining_seconds"), int)
                    and msg["remaining_seconds"] <= (before_neg or 0) - 58
                    for cid, msg in sent
                ))
                self.assertEqual(warnings, [])
                extra_after_neg = s.extra_time_seconds

                # 取消输入：不修改次数/时间
                win._ask_amount = lambda *args, **kwargs: None
                win._action_add_attempts("c1")
                win._action_add_time("c1")
                self.assertEqual(svc.remaining_attempts(ip), 1)
                self.assertEqual(s.extra_time_seconds, extra_after_neg)
        finally:
            win.bridge.send_json = orig_send


if __name__ == "__main__":
    unittest.main()
