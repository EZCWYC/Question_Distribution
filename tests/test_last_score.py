"""回归测试：测试完成后重新打开/刷新客户端，主界面仍显示“上一轮得分”。

服务端按 IP 记录本轮最近一次已完成（交卷/超时）测试的得分，随 handshake 等限制载荷下发；
客户端用服务端下发的 last_score 回显，不依赖内存里的旧状态。
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.client_builder import client_expected_hash, generate_client
from app.server_core import ExamService

SAMPLE = [
    {"id": 1, "question": "q1", "options": ["a", "b"], "answer": "a"},
    {"id": 2, "question": "q2", "options": ["a", "b"], "answer": "b"},
    {"id": 3, "question": "q3", "options": ["a", "b"], "answer": "a"},
]


def _svc() -> ExamService:
    svc = ExamService()
    svc.start_exam(SAMPLE, 5)
    return svc


def _hello(svc: ExamService, cid: str, ip: str) -> dict:
    svc.client_connected(cid, ip)
    return svc.handle(cid, ip, {"type": "hello"})[0][1]


def _start(svc: ExamService, cid: str, ip: str, name: str = "张三") -> dict:
    return svc.handle(cid, ip, {"type": "set_name", "name": name, "new_attempt": True})[0][1]


def _submit(svc: ExamService, cid: str, ip: str, answers: list[dict], now: float | None = None) -> dict:
    return svc.handle(cid, ip, {"type": "submit", "answers": answers, "elapsed_ms": 1234}, now=now)[0][1]


ALL_RIGHT = [{"id": 1, "answer": "a"}, {"id": 2, "answer": "b"}, {"id": 3, "answer": "a"}]
TWO_RIGHT = [{"id": 1, "answer": "a"}, {"id": 2, "answer": "b"}, {"id": 3, "answer": "b"}]


class LastScoreTests(unittest.TestCase):
    def test_fresh_handshake_has_no_last_score(self):
        svc = _svc()
        hs = _hello(svc, "c1", "10.0.0.5")
        self.assertEqual(hs["type"], "handshake")
        self.assertIn("last_score", hs)
        self.assertIsNone(hs["last_score"])

    def test_after_submit_new_connection_same_ip_receives_last_score(self):
        svc = _svc()
        _hello(svc, "c1", "10.0.0.5")
        _start(svc, "c1", "10.0.0.5")
        res = _submit(svc, "c1", "10.0.0.5", TWO_RIGHT)
        self.assertEqual(res["type"], "result")
        self.assertEqual(res["score"], 10)
        self.assertEqual(res["last_score"], 10)
        self.assertEqual(svc.ip_last_scores, {"10.0.0.5": 10})

        # 模拟“关闭客户端后重新打开”：同一 IP 建立全新连接，握手直接带回上一轮得分
        svc.client_disconnected("c1")
        hs = _hello(svc, "c2", "10.0.0.5")
        self.assertEqual(hs["type"], "handshake")
        self.assertEqual(hs["last_score"], 10)
        # 未完成的重新连接也能看到
        limits = svc.handle("c2", "10.0.0.5", {"type": "get_limits"})[0][1]
        self.assertEqual(limits["last_score"], 10)
        # 其他 IP 不受影响
        self.assertIsNone(_hello(svc, "other", "10.0.0.6")["last_score"])

    def test_last_score_survives_teacher_stop_and_is_sent_to_connected_clients(self):
        svc = _svc()
        _hello(svc, "c1", "10.0.0.5")
        _start(svc, "c1", "10.0.0.5")
        _submit(svc, "c1", "10.0.0.5", ALL_RIGHT)
        stopped = svc.stop_exam()
        payload = next(p for cid, p in stopped if cid == "c1")
        self.assertEqual(payload["type"], "exam_stopped")
        self.assertEqual(payload["last_score"], 15)
        hs = _hello(svc, "c2", "10.0.0.5")
        self.assertEqual(hs["last_score"], 15)

    def test_timeout_records_zero_as_last_score(self):
        svc = _svc()
        svc.set_limits(max_exam_minutes=1)
        t0 = 1000.0
        _hello(svc, "c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True}, now=t0)
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1}, now=t0 + 1)
        out = svc.check_timeouts(now=t0 + 61)
        msg = dict(out)["c1"]
        self.assertEqual(msg["type"], "exam_timeout")
        self.assertEqual(msg["last_score"], 0)
        self.assertEqual(svc.ip_last_scores, {"10.0.0.5": 0})
        hs = _hello(svc, "c2", "10.0.0.5")
        self.assertEqual(hs["last_score"], 0)

    def test_new_round_clears_previous_last_score(self):
        svc = _svc()
        _hello(svc, "c1", "10.0.0.5")
        _start(svc, "c1", "10.0.0.5")
        _submit(svc, "c1", "10.0.0.5", ALL_RIGHT)
        self.assertEqual(_hello(svc, "c2", "10.0.0.5")["last_score"], 15)
        # 老师重新开始一轮：上一轮成绩作废
        svc.start_exam(SAMPLE, 5)
        self.assertEqual(svc.ip_last_scores, {})
        hs = svc.handle("c2", "10.0.0.5", {"type": "hello"})[0][1]
        self.assertIsNone(hs["last_score"])
        notif = dict(svc.exam_started_notifications())["c2"]
        self.assertIsNone(notif["last_score"])

    def test_reset_exam_round_also_clears_last_score(self):
        """切换题库 / 界面“应用并重启监听”都会调用 reset_exam_round：同样清空上一轮得分。"""
        svc = _svc()
        _hello(svc, "c1", "10.0.0.5")
        _start(svc, "c1", "10.0.0.5")
        _submit(svc, "c1", "10.0.0.5", ALL_RIGHT)
        self.assertEqual(svc.ip_last_scores, {"10.0.0.5": 15})
        svc.reset_exam_round()
        self.assertEqual(svc.ip_last_scores, {})
        self.assertIsNone(_hello(svc, "c2", "10.0.0.5")["last_score"])

    def test_retest_keeps_last_score_until_new_attempt_finishes(self):
        svc = _svc()
        _hello(svc, "c1", "10.0.0.5")
        _start(svc, "c1", "10.0.0.5")
        _submit(svc, "c1", "10.0.0.5", TWO_RIGHT)
        self.assertEqual(svc.ip_last_scores, {"10.0.0.5": 10})
        # 重新测试开始：上一轮得分仍保留（新成绩出来前不凭空消失）
        ack = svc.handle("c1", "10.0.0.5", {"type": "retest"})[0][1]
        self.assertEqual(ack["type"], "retest_ack")
        self.assertEqual(ack["last_score"], 10)
        # 新的一次交卷后覆盖为最新得分
        res = _submit(svc, "c1", "10.0.0.5", ALL_RIGHT)
        self.assertEqual(res["score"], 15)
        self.assertEqual(res["last_score"], 15)
        self.assertEqual(svc.ip_last_scores, {"10.0.0.5": 15})
        self.assertEqual(_hello(svc, "c2", "10.0.0.5")["last_score"], 15)

    def test_last_score_is_memory_only_and_cleared_after_server_restart(self):
        """上一轮得分只在本次服务端运行期间保存在内存；重启服务端后不再保留/显示上一轮得分。"""
        svc = _svc()
        _hello(svc, "c1", "10.0.0.5")
        _start(svc, "c1", "10.0.0.5")
        _submit(svc, "c1", "10.0.0.5", TWO_RIGHT)
        self.assertEqual(svc.ip_last_scores, {"10.0.0.5": 10})
        # 同一服务端进程内：刷新/重新打开客户端仍回显上一轮得分
        self.assertEqual(_hello(svc, "c2", "10.0.0.5")["last_score"], 10)

        # 重启服务端（新的服务实例/新进程）：内存记录为空，握手不再回显上一轮得分
        svc2 = _svc()
        self.assertEqual(svc2.ip_last_scores, {})
        hs = _hello(svc2, "c9", "10.0.0.5")
        self.assertEqual(hs["type"], "handshake")
        self.assertIsNone(hs["last_score"])
        self.assertIsNone(_hello(svc2, "other", "10.0.0.6")["last_score"])

        # 同一进程内老师开始新一轮：同样清空上一轮得分
        svc.start_exam(SAMPLE, 5)
        self.assertEqual(svc.ip_last_scores, {})
        hs2 = _hello(svc, "c3", "10.0.0.5")
        self.assertIsNone(hs2["last_score"])

    def test_mainwindow_does_not_write_last_scores_file_and_clears_legacy_file(self):
        """MainWindow：交卷不写 last_scores.json（旧版残留文件启动时清理），重启服务端后不显示上一轮得分。"""
        import json as _json
        import os
        import tempfile

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        from app.ui import MainWindow

        qt = QApplication.instance() or QApplication([sys.argv[0]])
        with tempfile.TemporaryDirectory() as d:
            cfg_path = Path(d) / "config.json"
            cfg_path.write_text(_json.dumps({
                "lan_ip": "127.0.0.1", "port": 7899, "points_per_question": 5,
                "files": [], "active_file": "", "initialized": True,
            }, ensure_ascii=False), encoding="utf-8")
            legacy = Path(d) / "last_scores.json"
            legacy.write_text(_json.dumps({"10.0.0.5": 15}), encoding="utf-8")  # 旧版本残留

            win = MainWindow(config_path=cfg_path, auto_start=False)
            try:
                # 启动即清理旧版持久化文件，不加载其中旧成绩
                self.assertFalse(legacy.exists())
                self.assertEqual(win.service.ip_last_scores, {})
                svc = win.service
                good = client_expected_hash()
                svc.start_exam(SAMPLE, 5)
                svc.client_connected("c1", "10.0.0.5")
                svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三", "client_hash": good})
                svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
                res = svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": ALL_RIGHT})[0][1]
                self.assertEqual((res["type"], res["score"], res["last_score"]), ("result", 15, 15))
                self.assertEqual(svc.ip_last_scores, {"10.0.0.5": 15})
                # 交卷后不写出任何持久化文件（旧版路径与 data/ 下都不应出现）
                self.assertFalse(legacy.exists())
                self.assertFalse((Path(d) / "data" / "last_scores.json").exists())
            finally:
                win.bridge.stop()
                win.close()
                win.deleteLater()
                qt.processEvents()

            # 重启服务端（同一配置目录重新创建 MainWindow）：不保留/不显示上一轮得分
            win2 = MainWindow(config_path=cfg_path, auto_start=False)
            try:
                self.assertEqual(win2.service.ip_last_scores, {})
                win2.service.client_connected("c9", "10.0.0.5")
                hs = win2.service.handle("c9", "10.0.0.5", {"type": "hello", "client_hash": client_expected_hash()})[0][1]
                self.assertEqual(hs["type"], "handshake")
                self.assertIsNone(hs["last_score"])
                # 客户端重新打开（刷新手势）：不显示“上一轮得分”
                self.assertEqual(win2.service.ip_last_scores, {})
            finally:
                win2.bridge.stop()
                win2.close()
                win2.deleteLater()
                qt.processEvents()

    def test_tampered_or_rejected_client_does_not_change_last_score(self):
        svc = ExamService(expected_client_hash=client_expected_hash())
        svc.set_limits(block_tampered_reconnect=False)  # 单独验证“篡改不覆盖 last_score”，允许同 IP 原版重连
        svc.start_exam(SAMPLE, 5)
        cid, ip = "good", "10.0.0.5"
        svc.client_connected(cid, ip)
        good_hash = client_expected_hash()
        svc.handle(cid, ip, {"type": "hello", "client_hash": good_hash})
        svc.handle(cid, ip, {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.handle(cid, ip, {"type": "submit", "answers": ALL_RIGHT})
        self.assertEqual(svc.ip_last_scores, {ip: 15})
        # 被拒的篡改客户端不写入也不覆盖 last_score
        svc.client_connected("bad", ip)
        bad = svc.handle("bad", ip, {"type": "hello", "client_hash": "0" * 64})[0][1]
        self.assertEqual(bad["code"], "client_tampered")
        svc.handle("bad", ip, {"type": "submit", "answers": ALL_RIGHT})
        self.assertEqual(svc.ip_last_scores, {ip: 15})
        svc.client_disconnected("bad")
        svc.client_connected("again", ip)
        hs = svc.handle("again", ip, {"type": "hello", "client_hash": good_hash})[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertEqual(hs["last_score"], 15)


class ClientLastScoreRenderingTests(unittest.TestCase):
    """客户端源码检查：last_score 会覆盖本地上一轮得分；重新加载初始状态为空，完全依赖握手回显。"""

    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.html = generate_client("127.0.0.1", 7891, self._tmp.name).read_text(encoding="utf-8")

    def test_template_applies_server_last_score(self):
        self.assertIn('if (Object.prototype.hasOwnProperty.call(msg, "last_score")) {', self.html)
        self.assertIn("state.lastScore = (typeof msg.last_score === \"number\" && isFinite(msg.last_score)) ? msg.last_score : null;", self.html)
        # 初始 lastScore 为 null（新页面没有本地记忆），只能由服务端握手恢复
        self.assertIn("lastScore: null,         // 上一轮得分，用于主界面展示", self.html)
        self.assertIn("renderLastScore();", self.html)
        self.assertIn("els.lastScoreNum.textContent = String(state.lastScore);", self.html)
        # 不接受 localStorage/sessionStorage 之类的本地持久化假象：完全以服务端为准
        self.assertNotIn("localStorage", self.html)
        self.assertNotIn("sessionStorage", self.html)


class ClientListKeepsLastResultTests(unittest.TestCase):
    """回归：完成测试后学生重新打开客户端（同 IP 新连接），服务端“客户端列表”仍显示上一轮的成绩/状态。"""

    @classmethod
    def setUpClass(cls):
        import os
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PySide6.QtWidgets import QApplication
        cls.qt = QApplication.instance() or QApplication([sys.argv[0]])

    def setUp(self):
        import json as _json
        import tempfile
        from app.ui import MainWindow

        self._tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self._tmp.name) / "config.json"
        self.cfg_path.write_text(_json.dumps({
            "lan_ip": "127.0.0.1", "port": 7899, "points_per_question": 5,
            "max_attempts_per_ip": 1, "files": [], "active_file": "", "initialized": True,
        }, ensure_ascii=False), encoding="utf-8")
        self.win = MainWindow(config_path=self.cfg_path, auto_start=False)
        self.win.btn_exam.click()  # 开始考试
        self.svc = self.win.service
        self.ip = "10.0.0.5"
        self.full = len(self.win._questions) * self.win.points_spin.value()
        self.assertTrue(self.svc.state.running)

    def tearDown(self):
        self.win.bridge.stop()
        self.win.close()
        self.win.deleteLater()
        self.qt.processEvents()
        self._tmp.cleanup()

    def _hello(self, cid: str) -> dict:
        from tests.test_qt_e2e import hello_payload
        self.svc.client_connected(cid, self.ip)
        hs = self.svc.handle(cid, self.ip, hello_payload())[0][1]
        self.assertEqual(hs["type"], "handshake", hs)
        return hs

    def _finish_first_attempt(self) -> dict:
        from tests.test_qt_e2e import hello_payload  # noqa: F401
        self._hello("c1")
        ack = self.svc.handle("c1", self.ip, {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]
        self.assertEqual(ack["type"], "name_ack", ack)
        answers = [{"id": q["id"], "answer": q["answer"]} for q in self.win._questions]
        res = self.svc.handle("c1", self.ip, {"type": "submit", "answers": answers})[0][1]
        self.assertEqual(res["type"], "result", res)
        self.assertEqual(res["score"], self.full)
        self.win.refresh_table()
        return res

    def _row(self) -> list[str]:
        self.assertEqual(self.win.table.rowCount(), 1)
        return [self.win.table.item(0, c).text() for c in range(5)]

    def test_finished_row_kept_after_client_reconnect_and_teacher_stop(self):
        self._finish_first_attempt()
        expected = ["张三", self.ip, f"{len(self.win._questions)}/{len(self.win._questions)}", "已结束", f"分数：{self.full}"]
        self.assertEqual(self._row(), expected)
        # 客户端关闭
        self.svc.client_disconnected("c1")
        self.win.refresh_table()
        self.assertEqual(self._row(), expected)
        # 老师点击“停止考试”
        self.win.btn_exam.click()
        self.assertFalse(self.svc.state.running)
        self.win.refresh_table()
        self.assertEqual(self._row(), expected)
        # 学生重新打开客户端：同 IP 新连接握手成功，但尚未开始新一轮作答
        hs = self._hello("c2")
        self.assertEqual(hs["last_score"], self.full)
        self.win.refresh_table()
        # 服务端客户端列表仍显示上一轮的成绩/状态，而不是变成空白的“等待开始/已连接”
        self.assertEqual(self._row(), expected)
        # 在线人数仍按实际连接统计（同一 IP 只算 1 人），已提交仍为 1 人
        self.assertIn("在线客户端 1 人", self.win.dash_sub.text())
        self.assertIn("已提交 1 人", self.win.dash_sub.text())
        # 此时导出成绩表也能带上该 IP 的上一轮得分（未因重连变成“未交卷”）
        records = self.win._grade_records()
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0].name, records[0].score, records[0].status), ("张三", self.full, "已结束"))

    def test_rejected_retest_does_not_wipe_displayed_last_score(self):
        self._finish_first_attempt()
        expected = self._row()
        # 允许 1 次的设置下，同 IP 重连后点开始答题 → 服务端返回次数用完
        hs = self._hello("c2")
        self.assertEqual(hs["remaining_attempts"], 0)
        res = self.svc.handle("c2", self.ip, {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]
        self.assertEqual(res.get("code"), "retest_limit")
        self.win.refresh_table()
        # 客户端列表仍保留上一轮成绩（被拒的重试不算一次新的有效测试）
        self.assertEqual(self._row(), expected)
        self.assertEqual(len(self.svc.ip_last_scores), 1)
        self.assertEqual(self.svc.ip_last_scores[self.ip], self.full)

    def test_new_allowed_attempt_replaces_old_result_in_list(self):
        self._finish_first_attempt()
        # 允许重测一次
        self.win.max_attempts_spin.setValue(2)
        hs = self._hello("c2")
        self.assertEqual(hs["remaining_attempts"], 1)
        ack = self.svc.handle("c2", self.ip, {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]
        self.assertEqual(ack["type"], "name_ack", ack)
        self.svc.handle("c2", self.ip, {"type": "get_question", "index": 1})
        self.win.refresh_table()
        row = self._row()
        self.assertEqual(row[:2], ["张三", self.ip])
        self.assertEqual(row[3], "答题中")       # 真正开始了新一轮作答 → 替换旧成绩行
        self.assertEqual(row[4], "—")
        self.assertNotEqual(row[3], "已结束")
        # 新一轮交卷后显示新的成绩
        answers = [{"id": q["id"], "answer": next(o for o in q["options"] if o != q["answer"])} for q in self.win._questions]
        res = self.svc.handle("c2", self.ip, {"type": "submit", "answers": answers})[0][1]
        self.assertEqual(res["score"], 0)
        self.win.refresh_table()
        self.assertEqual(self._row()[3:], ["已结束", "分数：0"])

    def test_tampered_reconnect_does_not_erase_finished_row(self):
        from app.server_core import ExamService  # noqa: F401
        self._finish_first_attempt()
        # 同 IP 一个篡改客户端（已输入姓名）连入：校验失败但姓名已保存，列表显示该会话的姓名与“检测到篡改”
        self.svc.client_connected("evil", self.ip)
        bad = self.svc.handle("evil", self.ip, {"type": "hello", "name": "篡改者", "client_hash": "0" * 64})[0][1]
        self.assertEqual(bad["code"], "client_tampered")
        self.win.refresh_table()
        row = self._row()
        self.assertEqual((row[0], row[1], row[3], row[4]), ("篡改者", self.ip, "检测到篡改", "—"))

    def test_tampered_reconnect_without_name_shows_tampered_not_old_score(self):
        """篡改连接未带姓名：覆盖显示为“检测到篡改”，不应再显示旧成绩（完整记录另有篡改测试覆盖）。"""
        self._finish_first_attempt()
        self.svc.client_connected("evil", self.ip)
        bad = self.svc.handle("evil", self.ip, {"type": "hello", "client_hash": "0" * 64})[0][1]
        self.assertEqual(bad["code"], "client_tampered")
        self.win.refresh_table()
        row = self._row()
        self.assertEqual((row[3], row[4]), ("检测到篡改", "—"))
        # last_score 本身不被篡改覆盖
        self.assertEqual(self.svc.ip_last_scores[self.ip], self.full)


if __name__ == "__main__":
    unittest.main()
