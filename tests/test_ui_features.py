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
        svc.client_connected("c2", "10.0.0.7")
        svc.handle("c2", "10.0.0.7", hello_payload())
        res = svc.handle("c2", "10.0.0.7", {"type": "set_name", "name": "李四"})[0][1]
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
            "答对题数", "总题数", "开始时间", "提交/结束时间", "用时",
        ]
        self.assertEqual(list(CLIENT_TABLE_HEADERS), expected_headers)
        self.assertEqual(win.table.columnCount(), 10)
        headers = [win.table.horizontalHeaderItem(c).text() for c in range(win.table.columnCount())]
        self.assertEqual(headers, expected_headers)
        # 姓名列自适应填满，其余列给足宽度并保留手动拖动调整
        hh = win.table.horizontalHeader()
        self.assertEqual(hh.sectionResizeMode(0), QHeaderView.Stretch)
        for col in range(1, 10):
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
        svc.start_exam(win._questions, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", hello_payload())
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})
        win.refresh_table()
        s = svc.sessions["c1"]
        row = [win.table.item(0, c).text() for c in range(10)]
        self.assertEqual(row[:2], ["张三", "10.0.0.5"])
        self.assertEqual(row[3], "答题中")
        # 答题中：答对题数/提交结束时间/用时暂无数据；总题数已知，开始时间已记录
        self.assertEqual((row[5], row[6], row[8], row[9]), ("—", str(total), "—", "—"))
        self.assertEqual(row[7], datetime.fromtimestamp(s.started_at).strftime("%H:%M:%S"))
        self.assertEqual(
            win.table.item(0, 7).toolTip(),
            datetime.fromtimestamp(s.started_at).strftime("%Y-%m-%d %H:%M:%S"),
        )

        # 交卷后：答对题数、总题数、开始时间、提交/结束时间、用时全部显示
        answers = [{"id": q["id"], "answer": q["answer"]} for q in win._questions]
        res = svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": answers})[0][1]
        self.assertEqual(res["type"], "result")
        win.refresh_table()
        row = [win.table.item(0, c).text() for c in range(10)]
        self.assertEqual(row[3], "已结束")
        self.assertEqual(row[4], f"分数：{total * 5}")
        self.assertEqual((row[5], row[6]), (str(total), str(total)))
        self.assertEqual(row[7], datetime.fromtimestamp(s.started_at).strftime("%H:%M:%S"))
        self.assertEqual(row[8], datetime.fromtimestamp(s.submitted_at).strftime("%H:%M:%S"))
        self.assertRegex(row[9], r"^\d{2}:\d{2}$")
        self.assertEqual(
            win.table.item(0, 8).toolTip(),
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
    def test_retest_limit_blocks_extra_connection_from_same_ip(self):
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
                        ws2.send(json.dumps({"type": "hello", "client_hash": client_expected_hash()}))
                        assert self._recv_type(ws2, "handshake")["type"] == "handshake"
                        ws2.send(json.dumps({"type": "set_name", "name": "李四"}))
                        err = self._recv_type(ws2, "error")
                        assert err["type"] == "error" and err.get("code") == "retest_limit", err
                        assert "重测次数" in err["message"], err
                        log.append(f"second attempt blocked: {err['message']}")
                        ws2.send(json.dumps({"type": "get_question", "index": 1}))
                        err2 = self._recv_type(ws2, "error")
                        assert err2["type"] == "error" and err2.get("code") == "retest_limit", err2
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


if __name__ == "__main__":
    unittest.main()
