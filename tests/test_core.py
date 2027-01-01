"""核心逻辑单元测试：python -m unittest discover -s tests -v"""
from __future__ import annotations

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.client_builder import build_client_html, client_template_path, generate_client, read_ws_url
from app.config import DEFAULT_CONFIG, DEFAULT_REASON_PRESETS, load_config, save_config
from app.questions import QuestionFileError, explanation_question, load_questions, normalize_questions, public_question
from app.server_core import (
    DEFAULT_DISCONNECT_REASON,
    DEFAULT_PERMANENT_BAN_REASON,
    DEFAULT_SUBMIT_REASON,
    DEFAULT_TEMP_BAN_REASON,
    DUPLICATE_CLIENT,
    DUPLICATE_CLIENT_CODE,
    EXAM_STOPPED,
    NOT_STARTED,
    TIME_UP,
    ExamService,
)

SAMPLE = [
    {"id": 1, "question": "以下哪个是WinUI3的命名空间?", "options": ["Microsoft.UI.Xaml", "System.Windows", "QtWidgets"], "answer": "Microsoft.UI.Xaml"},
    {"id": 2, "question": "HTML 超链接标签？", "options": ["<a>", "<p>"], "answer": "<a>"},
    {"id": 3, "question": "IP 位于哪一层？", "options": ["网络层", "应用层"], "answer": "网络层"},
]


def fresh_service(points: int = 5) -> ExamService:
    svc = ExamService()
    svc.start_exam(SAMPLE, points)
    svc.client_connected("c1", "192.168.1.20")
    return svc


class QuestionsTests(unittest.TestCase):
    def test_normalize_ok(self):
        qs = normalize_questions(SAMPLE)
        self.assertEqual(len(qs), 3)
        self.assertEqual(qs[0]["answer"], "Microsoft.UI.Xaml")

    def test_public_question_removes_answer(self):
        q = public_question(SAMPLE[0])
        self.assertNotIn("answer", q)
        self.assertEqual(set(q), {"id", "question", "options"})

    def test_normalize_keeps_explanation(self):
        with_explain = [dict(SAMPLE[0], explanation=" 解析内容 "), dict(SAMPLE[1])]
        qs = normalize_questions(with_explain)
        self.assertEqual(qs[0]["explanation"], "解析内容")
        self.assertEqual(qs[1]["explanation"], "")
        self.assertEqual(set(qs[0]), {"id", "question", "options", "answer", "explanation"})
        bad = normalize_questions([dict(SAMPLE[0], explanation=123)])
        self.assertEqual(bad[0]["explanation"], "")

    def test_explanation_question_keys(self):
        q = explanation_question(dict(SAMPLE[0], explanation="解析"))
        self.assertEqual(set(q), {"id", "question", "options", "answer", "explanation"})
        self.assertEqual(q["answer"], SAMPLE[0]["answer"])
        self.assertEqual(q["explanation"], "解析")

    def test_sample_files_have_explanation(self):
        for p in sorted((ROOT / "questions").glob("*.json")):
            for q in load_questions(p):
                self.assertTrue(q["explanation"].strip(), f"{p.name} 第 {q['id']} 题缺少解析")

    def test_bad_inputs(self):
        cases = [
            {"not": "list"},
            [],
            [{"id": 1, "question": "q", "options": ["a"], "answer": "a"}],
            [{"id": 1, "question": "q", "options": ["a", "b"], "answer": "c"}],
            [{"id": 1, "question": "q", "options": ["a", "a"], "answer": "a"}],
            [{"id": True, "question": "q", "options": ["a", "b"], "answer": "a"}],
            [{"id": 1, "question": "", "options": ["a", "b"], "answer": "a"}],
            [{"id": 1, "question": "q", "options": ["a", "b"], "answer": "a"},
             {"id": 1, "question": "q2", "options": ["a", "b"], "answer": "b"}],
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                with self.assertRaises(QuestionFileError):
                    normalize_questions(raw)

    def test_load_sample_files(self):
        for p in sorted((ROOT / "questions").glob("*.json")):
            qs = load_questions(p)
            self.assertGreater(len(qs), 0)
        first = load_questions(ROOT / "questions" / "信息技术基础(样例题目).json")
        self.assertEqual(first[0]["question"], "以下哪个是WinUI3的命名空间?")


class ConfigTests(unittest.TestCase):
    def test_roundtrip_and_fallback(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub" / "config.json"
            cfg = dict(DEFAULT_CONFIG, port=9000, points_per_question=4, lan_ip="192.168.1.2", files=["a.json"], active_file="a.json")
            save_config(p, cfg)
            loaded = load_config(p)
            self.assertEqual(loaded["port"], 9000)
            self.assertEqual(loaded["lan_ip"], "192.168.1.2")
            p.write_text("{broken", encoding="utf-8")
            self.assertEqual(load_config(p)["port"], 7891)
            p.write_text(json.dumps({"port": -1, "points_per_question": 0}), encoding="utf-8")
            loaded = load_config(p)
            self.assertEqual(loaded["port"], 7891)
            self.assertEqual(loaded["points_per_question"], 1)

    def test_exam_limit_keys(self):
        # 默认不限
        self.assertEqual((DEFAULT_CONFIG["max_attempts_per_ip"], DEFAULT_CONFIG["max_exam_minutes"]), (0, 0))
        # 客户端完整性校验与篡改后禁连：默认都开启
        self.assertIs(DEFAULT_CONFIG["client_integrity_check"], True)
        self.assertIs(DEFAULT_CONFIG["block_tampered_reconnect"], True)
        # 客户端防截屏：默认关闭，可单独开启
        self.assertIs(DEFAULT_CONFIG["prevent_screenshot"], False)
        self.assertEqual(DEFAULT_CONFIG["display_order"], "submit_time")
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            self.assertEqual(load_config(p)["max_attempts_per_ip"], 0)
            self.assertEqual(load_config(p)["max_exam_minutes"], 0)
            fresh = load_config(p)
            self.assertIs(fresh["client_integrity_check"], True)
            self.assertIs(fresh["block_tampered_reconnect"], True)
            self.assertIs(fresh["prevent_screenshot"], False)
            self.assertEqual(fresh["display_order"], "submit_time")
            # 旧配置缺少新键：默认不限
            p.write_text(json.dumps({"port": 9000, "points_per_question": 2}), encoding="utf-8")
            old = load_config(p)
            self.assertEqual((old["max_attempts_per_ip"], old["max_exam_minutes"]), (0, 0))
            # 旧配置缺少新键：完整性校验与禁连回退为开启
            self.assertIs(old["client_integrity_check"], True)
            self.assertIs(old["block_tampered_reconnect"], True)
            self.assertIs(old["prevent_screenshot"], False)
            self.assertEqual(old["display_order"], "submit_time")
            # 显式关闭后保存并读回 False
            save_config(p, dict(DEFAULT_CONFIG, client_integrity_check=False, block_tampered_reconnect=False))
            off = load_config(p)
            self.assertIs(off["client_integrity_check"], False)
            self.assertIs(off["block_tampered_reconnect"], False)
            # 防截屏：开启/关闭都能保存并读回
            save_config(p, dict(DEFAULT_CONFIG, prevent_screenshot=True))
            self.assertIs(load_config(p)["prevent_screenshot"], True)
            save_config(p, dict(DEFAULT_CONFIG, prevent_screenshot=False))
            self.assertIs(load_config(p)["prevent_screenshot"], False)
            # 显示顺序：合法值保存并读回；非法值回退默认“按提交时间显示”
            save_config(p, dict(DEFAULT_CONFIG, display_order="score"))
            self.assertEqual(load_config(p)["display_order"], "score")
            for bad in ("", "unknown", None, 123, ["score"]):
                save_config(p, dict(DEFAULT_CONFIG, display_order=bad))
                self.assertEqual(load_config(p)["display_order"], "submit_time", bad)
            # 合法值保存并读出
            cfg = dict(DEFAULT_CONFIG, max_attempts_per_ip=3, max_exam_minutes=45)
            save_config(p, cfg)
            loaded = load_config(p)
            self.assertEqual((loaded["max_attempts_per_ip"], loaded["max_exam_minutes"]), (3, 45))
            # 非法值回退为不限
            for bad_ip, bad_min in [(-1, -5), ("abc", "x"), (1000, 1441), (None, [])]:
                with self.subTest(bad_ip=bad_ip, bad_min=bad_min):
                    cfg = dict(DEFAULT_CONFIG, max_attempts_per_ip=bad_ip, max_exam_minutes=bad_min)
                    save_config(p, cfg)
                    loaded = load_config(p)
                    self.assertEqual((loaded["max_attempts_per_ip"], loaded["max_exam_minutes"]), (0, 0))

    def test_reason_presets_default_and_persistence(self):
        self.assertEqual(DEFAULT_CONFIG["reason_presets"], list(DEFAULT_REASON_PRESETS))
        self.assertTrue(DEFAULT_REASON_PRESETS)
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "config.json"
            fresh = load_config(p)
            self.assertEqual(fresh["reason_presets"], list(DEFAULT_REASON_PRESETS))
            # 旧配置缺少键 → 使用默认预设
            p.write_text(json.dumps({"port": 9000}), encoding="utf-8")
            self.assertEqual(load_config(p)["reason_presets"], list(DEFAULT_REASON_PRESETS))
            # 自定义预设：去空白、去重、过滤非字符串/超长（200 字以上）
            custom = ["  原因A  ", "", "原因B", "原因A", 123, "x" * 201, "原因C"]
            save_config(p, dict(DEFAULT_CONFIG, reason_presets=custom))
            loaded = load_config(p)
            self.assertEqual(loaded["reason_presets"], ["原因A", "原因B", "原因C"])
            # 非列表值回退默认
            p.write_text(json.dumps({"reason_presets": "bad"}), encoding="utf-8")
            self.assertEqual(load_config(p)["reason_presets"], list(DEFAULT_REASON_PRESETS))


class ServiceTests(unittest.TestCase):
    def test_handshake_and_lock_before_start(self):
        svc = ExamService()
        svc.client_connected("c1", "192.168.1.20")
        out = svc.handle("c1", "192.168.1.20", {"type": "hello"})
        self.assertEqual(out[0][1]["type"], "handshake")
        self.assertEqual(out[0][1]["client_ip"], "192.168.1.20")
        for req in ({"type": "get_count"}, {"type": "get_question", "index": 1},
                    {"type": "submit", "answers": [{"id": 1, "answer": "x"}]}):
            with self.subTest(req=req):
                res = svc.handle("c1", "192.168.1.20", req)[0][1]
                self.assertEqual(res, {"type": "error", "message": NOT_STARTED})
        self.assertEqual(NOT_STARTED, "考试未开始")

    def test_question_flow_and_no_answer_leak(self):
        svc = fresh_service(5)
        count = svc.handle("c1", "ip", {"type": "get_count"})[0][1]
        self.assertEqual((count["type"], count["total"]), ("question_count", 3))
        for i in range(1, 4):
            res = svc.handle("c1", "ip", {"type": "get_question", "index": i})[0][1]
            self.assertEqual(res["type"], "question")
            self.assertEqual(res["index"], i)
            self.assertEqual(res["total"], 3)
            self.assertNotIn("answer", json.dumps(res, ensure_ascii=False))
            self.assertNotIn("Microsoft.UI.Xaml\", \"answer", json.dumps(res))
            self.assertEqual(svc.sessions["c1"].current_index, i)
        for bad in ({"type": "get_question", "index": 0}, {"type": "get_question", "index": 4},
                    {"type": "get_question", "index": "1"}, {"type": "get_question", "index": True}):
            with self.subTest(bad=bad):
                self.assertEqual(svc.handle("c1", "ip", bad)[0][1]["type"], "error")

    def test_name(self):
        svc = fresh_service()
        ack = svc.handle("c1", "ip", {"type": "set_name", "name": " 张三 "})[0][1]
        self.assertEqual((ack["type"], ack["name"]), ("name_ack", "张三"))
        self.assertEqual(svc.sessions["c1"].name, "张三")
        self.assertEqual(svc.handle("c1", "ip", {"type": "set_name", "name": "   "})[0][1]["type"], "error")
        # 未开始时也可以握手，但姓名不改变考试数据
        s2 = ExamService()
        s2.client_connected("x", "1.1.1.1")
        s2.handle("x", "1.1.1.1", {"type": "set_name", "name": "李四"})
        self.assertEqual(s2.sessions["x"].name, "李四")

    def test_submit_scoring_and_guards(self):
        svc = fresh_service(5)
        good = [{"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 2, "answer": "<a>"}, {"id": 3, "answer": "应用层"}]
        bad_cases = [
            {"type": "submit", "answers": "x"},
            {"type": "submit", "answers": []},
            {"type": "submit", "answers": good[:2]},
            {"type": "submit", "answers": good + [{"id": 2, "answer": "<a>"}]},
            {"type": "submit", "answers": good[:2] + [{"id": 99, "answer": "x"}]},
            {"type": "submit", "answers": good[:2] + [{"answer": "x"}]},
        ]
        for req in bad_cases:
            with self.subTest(req=req):
                res = svc.handle("c1", "ip", req)[0][1]
                self.assertEqual(res["type"], "error")
                self.assertFalse(svc.sessions["c1"].finished)
        res = svc.handle("c1", "ip", {"type": "submit", "answers": good, "ip": "192.168.1.20", "elapsed_ms": 1500})[0][1]
        self.assertEqual(res["type"], "result")
        self.assertEqual(res["score"], 10)
        self.assertEqual(res["correct"], 2)
        self.assertEqual(res["total"], 3)
        self.assertEqual(res["message"], "测试结束")
        self.assertEqual(res["elapsed_ms"], 1500)
        self.assertEqual(res["ip"], "192.168.1.20")
        s = svc.sessions["c1"]
        self.assertTrue(s.finished)
        self.assertEqual((s.current_index, s.answered, s.score), (3, 3, 10))
        # 重复提交被拒绝
        self.assertEqual(svc.handle("c1", "ip", {"type": "submit", "answers": good})[0][1]["type"], "error")

    def test_unanswered_counts_wrong(self):
        svc = fresh_service(2)
        res = svc.handle("c1", "ip", {"type": "submit", "answers": [
            {"id": 1, "answer": ""}, {"id": 2, "answer": " "}, {"id": 3, "answer": "网络层"}]})[0][1]
        self.assertEqual((res["correct"], res["score"]), (1, 2))

    def test_stop_blocks_and_restart_resets(self):
        svc = fresh_service(5)
        svc.handle("c1", "ip", {"type": "set_name", "name": "张三"})
        svc.handle("c1", "ip", {"type": "get_question", "index": 2})
        svc.client_connected("c2", "192.168.1.30")
        svc.handle("c2", "192.168.1.30", {"type": "submit", "answers": [
            {"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 2, "answer": "<a>"}, {"id": 3, "answer": "网络层"}]})
        self.assertEqual(svc.sessions["c2"].score, 15)
        svc.stop_exam()
        for req in ({"type": "get_count"}, {"type": "get_question", "index": 1}, {"type": "submit", "answers": []}):
            self.assertEqual(svc.handle("c1", "ip", req)[0][1], {"type": "error", "message": NOT_STARTED})
        self.assertEqual(svc.handle("c1", "ip", {"type": "hello"})[0][1]["type"], "handshake")
        svc.start_exam(SAMPLE, 3)
        for s in svc.sessions.values():
            self.assertEqual((s.score, s.current_index, s.finished, s.name), (0, 0, False, ""))
        res = svc.handle("c1", "ip", {"type": "submit", "answers": [
            {"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 2, "answer": "<a>"}, {"id": 3, "answer": "网络层"}]})[0][1]
        self.assertEqual(res["score"], 9)

    def test_bad_messages(self):
        svc = fresh_service()
        self.assertEqual(svc.handle("c1", "ip", "x")[0][1]["type"], "error")
        self.assertEqual(svc.handle("c1", "ip", {"type": 1})[0][1]["type"], "error")
        self.assertEqual(svc.handle("c1", "ip", {"type": "nope"})[0][1]["type"], "error")
        self.assertEqual(svc.handle("c1", "ip", {"type": "ping"})[0][1]["type"], "pong")
        self.assertFalse(svc.sessions["c1"].finished)

    def test_disconnect(self):
        svc = fresh_service()
        svc.client_disconnected("c1")
        self.assertFalse(svc.sessions["c1"].connected)

    def test_stop_exam_returns_broadcast_for_connected_only(self):
        svc = fresh_service()
        svc.client_connected("c2", "192.168.1.30")
        svc.client_disconnected("c2")
        out = svc.stop_exam()
        self.assertEqual(len(out), 1)
        cid, payload = out[0]
        self.assertEqual(cid, "c1")
        # 停止消息带最新状态，客户端无需再请求即可把主界面切成“考试已结束”
        self.assertEqual((payload["type"], payload["message"]), ("exam_stopped", EXAM_STOPPED))
        self.assertEqual(payload["running"], False)
        self.assertEqual(EXAM_STOPPED, "考试已停止")
        self.assertFalse(svc.state.running)
        # 再次停止只通知仍连接的会话；是否广播由调用方（UI）根据停止前是否 running 决定
        self.assertEqual([c for c, _ in svc.stop_exam()], ["c1"])

    def test_force_submit_after_stop_settles_partial_answers(self):
        """老师停止考试：客户端带 force=true 立刻提交已选答案（可部分作答），服务端结算成绩。"""
        svc = ExamService()
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello"})
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})
        svc.stop_exam()
        self.assertFalse(svc.state.running)
        # 停止后未带 force 的普通提交仍按“考试未开始”拒绝
        normal = svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": [{"id": 1, "answer": "a"}]})[0][1]
        self.assertEqual(normal, {"type": "error", "message": NOT_STARTED})
        # force=true 部分作答：q1/q3 正确、q2 未答、q99 未知（忽略）→ 2 题正确 10 分
        res = svc.handle("c1", "10.0.0.5", {"type": "submit", "force": True, "elapsed_ms": 12345, "answers": [
            {"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 3, "answer": "网络层"},
            {"id": 99, "answer": "x"}, {"id": 2, "answer": ""},
        ]})[0][1]
        self.assertEqual(res["type"], "result")
        self.assertTrue(res["forced"])
        self.assertEqual((res["correct"], res["total"], res["score"], res["elapsed_ms"]), (2, 3, 10, 12345))
        s = svc.sessions["c1"]
        self.assertTrue(s.finished)
        self.assertFalse(s.timed_out)
        self.assertEqual((s.correct, s.score, s.answered), (2, 10, 2))
        self.assertEqual(s.answers, {1: "Microsoft.UI.Xaml", 3: "网络层"})
        self.assertIsNotNone(s.submitted_at)
        self.assertEqual(svc.ip_last_scores, {"10.0.0.5": 10})
        self.assertEqual(svc.ip_last_answers, {"10.0.0.5": {1: "Microsoft.UI.Xaml", 3: "网络层"}})
        # 重复强制提交被拒绝
        again = svc.handle("c1", "10.0.0.5", {"type": "submit", "force": True, "answers": []})[0][1]
        self.assertEqual(again, {"type": "error", "message": "答案已提交，请勿重复提交"})

    def test_force_submit_after_stop_allows_empty_answers_zero_score(self):
        svc = ExamService()
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello"})
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.stop_exam()
        res = svc.handle("c1", "10.0.0.5", {"type": "submit", "force": True, "answers": []})[0][1]
        self.assertEqual((res["type"], res["forced"], res["score"], res["correct"]), ("result", True, 0, 0))
        self.assertTrue(svc.sessions["c1"].finished)
        self.assertEqual(svc.ip_last_scores, {"10.0.0.5": 0})

    def test_force_flag_while_running_or_without_attempt_is_not_a_bypass(self):
        svc = ExamService()
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello"})
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        # 考试仍在进行：force=true 也不能跳过正常提交校验（必须答满全部题目）
        res = svc.handle("c1", "10.0.0.5", {"type": "submit", "force": True, "answers": [{"id": 1, "answer": "Microsoft.UI.Xaml"}]})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertIn("应为 3 题", res["message"])
        self.assertFalse(svc.sessions["c1"].finished)
        # 未开始作答的等待会话：停止后也不能强制结算
        svc.client_connected("c2", "10.0.0.6")
        svc.handle("c2", "10.0.0.6", {"type": "hello"})
        svc.stop_exam()
        res2 = svc.handle("c2", "10.0.0.6", {"type": "submit", "force": True, "answers": []})[0][1]
        self.assertEqual(res2["type"], "error")
        self.assertFalse(svc.sessions["c2"].finished)

    def test_duplicate_client_same_ip_rejected_while_testing(self):
        """同一 IP 正在测试时再打开第二个客户端：自动拒绝第二个连接，且不影响第一个的进度/计次。"""
        svc = ExamService()
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello"})
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 2})
        self.assertEqual(svc.sessions["c1"].current_index, 2)

        svc.client_connected("c2", "10.0.0.5")
        s2 = svc.sessions["c2"]
        self.assertTrue(s2.duplicate_rejected)
        self.assertFalse(s2.attempt_counted)
        self.assertFalse(svc.should_push(s2))
        expected = {"type": "error", "message": DUPLICATE_CLIENT, "code": DUPLICATE_CLIENT_CODE}
        for msg in ({"type": "get_name"}, {"type": "hello"}, {"type": "get_question", "index": 1}):
            with self.subTest(msg=msg):
                self.assertEqual(svc.handle("c2", "10.0.0.5", msg), [("c2", expected)])
        # 第一个客户端进度、姓名、计次完全不受影响
        c1 = svc.sessions["c1"]
        self.assertEqual((c1.current_index, c1.name, c1.attempt_counted, c1.duplicate_rejected), (2, "张三", True, False))
        self.assertEqual(svc.ip_attempts, {"10.0.0.5": 1})

        # 其它 IP 不受影响
        svc.client_connected("c3", "10.0.0.6")
        self.assertFalse(svc.sessions["c3"].duplicate_rejected)
        self.assertEqual(svc.handle("c3", "10.0.0.6", {"type": "hello"})[0][1]["type"], "handshake")

        # 第一个客户端断开（刷新/关闭）后，同 IP 新连接可正常重连并继承进度
        svc.client_disconnected("c1")
        svc.client_connected("c4", "10.0.0.5")
        self.assertFalse(svc.sessions["c4"].duplicate_rejected)
        self.assertEqual((svc.sessions["c4"].current_index, svc.sessions["c4"].attempt_counted), (2, True))

    def test_preexisting_second_tab_is_marked_duplicate_when_first_starts(self):
        """测试开始前已打开两个同 IP 客户端：第一个开始测试时把另一个标为重复，进度行不被其覆盖。"""
        svc = ExamService()
        svc.start_exam(SAMPLE, 5)
        for cid in ("c1", "c2"):
            svc.client_connected(cid, "10.0.0.5")
            svc.handle(cid, "10.0.0.5", {"type": "hello"})
        self.assertFalse(svc.sessions["c2"].duplicate_rejected)  # 都还没开始测试
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})
        self.assertTrue(svc.sessions["c2"].duplicate_rejected)
        self.assertEqual(svc.sessions["c1"].current_index, 1)
        out = svc.handle("c2", "10.0.0.5", {"type": "get_name"})[0][1]
        self.assertEqual(out, {"type": "error", "message": DUPLICATE_CLIENT, "code": DUPLICATE_CLIENT_CODE})
        self.assertEqual(svc.sessions["c1"].current_index, 1)

    def test_ip_attempt_limit(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=2)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("a1", "10.0.0.1")
        svc.client_connected("b1", "10.0.0.2")

        ack1 = svc.handle("a1", "10.0.0.1", {"type": "set_name", "name": "甲"})[0][1]
        self.assertEqual((ack1["type"], ack1["name"]), ("name_ack", "甲"))
        self.assertEqual(svc.ip_attempts["10.0.0.1"], 1)
        # 同一连接重复请求不重复计数
        svc.handle("a1", "10.0.0.1", {"type": "get_count"})
        svc.handle("a1", "10.0.0.1", {"type": "get_question", "index": 1})
        self.assertEqual(svc.ip_attempts["10.0.0.1"], 1)

        # 完成/离开第一场后，同一 IP 的第 2 次（重测）允许（同一 IP 同时只允许一个正在测试的连接）
        svc.sessions["a1"].finished = True
        svc.client_disconnected("a1")
        svc.client_connected("a2", "10.0.0.1")
        ack = svc.handle("a2", "10.0.0.1", {"type": "set_name", "name": "乙"})[0][1]
        self.assertEqual((ack["type"], ack["name"]), ("name_ack", "乙"))
        self.assertEqual(svc.ip_attempts["10.0.0.1"], 2)

        # 同一 IP 的第 3 次被拒绝，且带 retest_limit 标记
        svc.sessions["a2"].finished = True
        svc.client_disconnected("a2")
        svc.client_connected("a3", "10.0.0.1")
        for req in ({"type": "set_name", "name": "丙"}, {"type": "get_count"}, {"type": "get_question", "index": 1}):
            with self.subTest(req=req):
                res = svc.handle("a3", "10.0.0.1", req)[0][1]
                self.assertEqual(res["type"], "error")
                self.assertEqual(res["code"], "retest_limit")
                self.assertIn("本轮测试次数已用完", res["message"])
        self.assertEqual(svc.ip_attempts["10.0.0.1"], 2)
        self.assertFalse(svc.sessions["a3"].attempt_counted)
        self.assertIsNone(svc.sessions["a3"].started_at)

        # 不同 IP 不受影响
        self.assertEqual(svc.handle("b1", "10.0.0.2", {"type": "set_name", "name": "丁"})[0][1]["type"], "name_ack")

        # 已拒绝的会话在老师重新开始新一轮后可以参加
        svc.start_exam(SAMPLE, 5)
        self.assertEqual(svc.ip_attempts, {})
        ack3 = svc.handle("a3", "10.0.0.1", {"type": "set_name", "name": "丙"})[0][1]
        self.assertEqual((ack3["type"], ack3["name"]), ("name_ack", "丙"))
        self.assertEqual(svc.ip_attempts["10.0.0.1"], 1)

    def test_ip_attempt_limit_zero_means_unlimited(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=0)
        svc.start_exam(SAMPLE, 5)
        for i in range(12):
            cid = f"c{i}"
            svc.client_connected(cid, "10.0.0.9")
            self.assertEqual(svc.handle(cid, "10.0.0.9", {"type": "get_count"})[0][1]["type"], "question_count")
            # 每场结束并断开后才开始下一场（同一 IP 同时只允许一个正在测试的连接）
            svc.sessions[cid].finished = True
            svc.client_disconnected(cid)
        self.assertEqual(svc.ip_attempts["10.0.0.9"], 12)

    def test_exam_time_limit_per_session(self):
        svc = ExamService()
        svc.set_limits(max_exam_minutes=1)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.1")
        svc.client_connected("c2", "10.0.0.2")
        t0 = 1000.0
        self.assertEqual(svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "甲"}, now=t0)[0][1]["type"], "name_ack")
        self.assertEqual(svc.sessions["c1"].started_at, t0)
        self.assertEqual(svc.check_timeouts(now=t0 + 59), [])
        self.assertEqual(svc.handle("c1", "10.0.0.1", {"type": "get_question", "index": 1}, now=t0 + 59)[0][1]["type"], "question")
        # 第二位考生在 t0+30 开始，单独计时
        self.assertEqual(svc.handle("c2", "10.0.0.2", {"type": "set_name", "name": "乙"}, now=t0 + 30)[0][1]["type"], "name_ack")
        self.assertEqual(svc.sessions["c1"].started_at, t0)
        self.assertEqual(svc.sessions["c2"].started_at, t0 + 30)

        # 到点：check_timeouts 返回主动推送，只包含第一位
        out = svc.check_timeouts(now=t0 + 60)
        self.assertEqual(len(out), 1)
        cid, payload = out[0]
        self.assertEqual(cid, "c1")
        self.assertEqual(payload["type"], "exam_timeout")
        self.assertEqual(payload["message"], TIME_UP)
        self.assertEqual(payload["elapsed_ms"], 60000)
        s1 = svc.sessions["c1"]
        self.assertTrue(s1.finished and s1.timed_out)
        self.assertEqual((s1.score, s1.correct, s1.answered, s1.current_index), (0, 0, 0, 3))
        # 再次检查不重复推送（第二位尚未到期）
        self.assertEqual(svc.check_timeouts(now=t0 + 61), [])
        # 超时后后续请求被拒绝；第二位仍可答题
        self.assertEqual(svc.handle("c1", "10.0.0.1", {"type": "get_question", "index": 2}, now=t0 + 61)[0][1],
                         {"type": "error", "message": TIME_UP})
        self.assertEqual(svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": []}, now=t0 + 61)[0][1],
                         {"type": "error", "message": TIME_UP})
        self.assertEqual(svc.handle("c2", "10.0.0.2", {"type": "get_question", "index": 1}, now=t0 + 61)[0][1]["type"], "question")
        self.assertFalse(svc.sessions["c2"].finished)

        # 请求到达时刚好到期：直接返回时间到并标记结束
        res = svc.handle("c2", "10.0.0.2", {"type": "get_count"}, now=t0 + 91)[0][1]
        self.assertEqual(res, {"type": "error", "message": TIME_UP})
        self.assertTrue(svc.sessions["c2"].timed_out)

        # 老师重新开始：清空超时状态与计时
        svc.start_exam(SAMPLE, 5)
        self.assertEqual(svc.check_timeouts(now=t0 + 999), [])
        for s in svc.sessions.values():
            self.assertEqual((s.finished, s.timed_out, s.started_at, s.attempt_counted), (False, False, None, False))

    def test_exam_time_limit_zero_means_unlimited(self):
        svc = ExamService()
        svc.set_limits(max_exam_minutes=0)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.1")
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "甲"}, now=10.0)
        self.assertEqual(svc.check_timeouts(now=10.0 + 365 * 24 * 3600), [])
        self.assertFalse(svc.sessions["c1"].finished)

    def test_same_ip_reuses_name_within_same_exam(self):
        svc = ExamService()
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.1")
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"})
        # 同 IP 断线重连：握手直接带回姓名，客户端无需再次输入
        svc.client_disconnected("c1")
        svc.client_connected("c2", "10.0.0.1")
        hs = svc.handle("c2", "10.0.0.1", {"type": "hello"})[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertEqual(hs["name"], "张三")
        # 重新输入姓名只覆盖姓名，不影响考试数据
        self.assertEqual(svc.handle("c2", "10.0.0.1", {"type": "set_name", "name": "张三丰"})[0][1]["name"], "张三丰")
        # 不同 IP 不会继承别人的姓名
        svc.client_connected("c3", "10.0.0.9")
        self.assertEqual(svc.handle("c3", "10.0.0.9", {"type": "hello"})[0][1]["name"], "")
        # 新一轮考试清空姓名缓存
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c4", "10.0.0.1")
        self.assertEqual(svc.handle("c4", "10.0.0.1", {"type": "hello"})[0][1]["name"], "")

    def test_same_ip_reconnect_keeps_progress_without_new_attempt(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=1)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.1")
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"})
        svc.handle("c1", "10.0.0.1", {"type": "get_question", "index": 2})
        self.assertEqual(svc.ip_attempts["10.0.0.1"], 1)
        # 刷新页面：旧连接断开，新连接继承进度，且不额外消耗次数（上限为 1 仍可用）
        svc.client_disconnected("c1")
        svc.client_connected("c2", "10.0.0.1")
        self.assertEqual(svc.ip_attempts["10.0.0.1"], 1)
        res = svc.handle("c2", "10.0.0.1", {"type": "get_count"})[0][1]
        self.assertEqual(res["type"], "question_count", res)
        self.assertEqual(svc.sessions["c2"].name, "张三")
        self.assertEqual(svc.sessions["c2"].current_index, 2)

    def test_retest_message_and_remaining_attempts(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=2)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.1")
        ack = svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"})[0][1]
        self.assertEqual(ack["remaining_attempts"], 1)
        # 正常交卷
        res = svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [
            {"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 2, "answer": "<a>"}, {"id": 3, "answer": "网络层"}]})[0][1]
        self.assertEqual(res["type"], "result")
        self.assertEqual(res["remaining_attempts"], 1)
        # 点击“重新测试”：直接开始第二次，剩余次数归零
        again = svc.handle("c1", "10.0.0.1", {"type": "retest"})[0][1]
        self.assertEqual(again["type"], "retest_ack", again)
        self.assertEqual(again["remaining_attempts"], 0)
        self.assertEqual(again["name"], "张三")
        self.assertFalse(svc.sessions["c1"].finished)
        self.assertEqual((svc.sessions["c1"].score, svc.sessions["c1"].current_index), (0, 0))
        # 次数用完后再点重新测试被拒绝
        svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [
            {"id": 1, "answer": "x"}, {"id": 2, "answer": "x"}, {"id": 3, "answer": "x"}]})
        blocked = svc.handle("c1", "10.0.0.1", {"type": "retest"})[0][1]
        self.assertEqual(blocked["type"], "error")
        self.assertEqual(blocked["code"], "retest_limit")
        # 未开始考试时不能重新测试
        svc.stop_exam()
        self.assertEqual(svc.handle("c1", "10.0.0.1", {"type": "retest"})[0][1],
                         {"type": "error", "message": NOT_STARTED})

    def test_rejected_session_does_not_start_timer(self):
        """次数用完后重新打开客户端：不进入题目，也不该让服务端替它计时。"""
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=1, max_exam_minutes=1)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.1")
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"}, now=100.0)
        svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [
            {"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 2, "answer": "<a>"}, {"id": 3, "answer": "网络层"}]}, now=120.0)
        # 重新打开客户端（新连接，被拒）
        svc.client_disconnected("c1")
        svc.client_connected("c2", "10.0.0.1")
        hs = svc.handle("c2", "10.0.0.1", {"type": "hello"}, now=200.0)[0][1]
        self.assertEqual(hs["remaining_attempts"], 0)
        self.assertIsNone(hs["remaining_seconds"])
        res = svc.handle("c2", "10.0.0.1", {"type": "set_name", "name": "张三"}, now=200.0)[0][1]
        self.assertEqual(res["code"], "retest_limit")
        s2 = svc.sessions["c2"]
        self.assertTrue(s2.rejected)
        # 关键：被拒后没有开始时刻，服务端不会继续计时/超时
        self.assertIsNone(s2.started_at)
        self.assertFalse(s2.attempt_counted)
        self.assertIsNone(svc.remaining_seconds(s2, now=200.0))
        self.assertEqual(svc.check_timeouts(now=1000.0), [])
        self.assertFalse(s2.finished)
        self.assertFalse(s2.timed_out)
        # 被拒会话后续请求仍返回次数上限，不进入题目流程
        for req in ({"type": "get_count"}, {"type": "get_question", "index": 1},
                    {"type": "submit", "answers": []}):
            with self.subTest(req=req):
                out = svc.handle("c2", "10.0.0.1", req, now=1000.0)[0][1]
                self.assertEqual(out["code"], "retest_limit")
        self.assertEqual(svc.ip_attempts["10.0.0.1"], 1)

    def test_exam_started_notifications_reset_clients(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=1)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.1")
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"})
        svc.client_connected("c2", "10.0.0.2")
        svc.client_disconnected("c2")
        # 未开始新一轮时推送的是当前剩余次数（c1 已用掉 1 次）
        self.assertEqual([cid for cid, _ in svc.exam_started_notifications()], ["c1"])
        svc.client_connected("c3", "10.0.0.3")
        # 老师开始新一轮：次数清零后推送，所有在线客户端恢复可用
        svc.start_exam(SAMPLE, 5)
        out = svc.exam_started_notifications()
        self.assertEqual(sorted(cid for cid, _ in out), ["c1", "c3"])
        for _cid, payload in out:
            self.assertEqual(payload["type"], "exam_started")
            self.assertEqual(payload["remaining_attempts"], 1)
            self.assertEqual(payload["used_attempts"], 0)
            self.assertTrue(payload["running"])

    def test_shuffle_questions_order(self):
        svc = ExamService()
        svc.set_limits(shuffle_questions=True)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.1")
        svc.handle("c1", "10.0.0.1", {"type": "get_count"})
        order = list(svc.sessions["c1"].order)
        self.assertEqual(sorted(order), [0, 1, 2])
        # 客户端看到的题号仍是 1..N 递增，内容按该考生自己的顺序
        ids = []
        for i in range(1, 4):
            res = svc.handle("c1", "10.0.0.1", {"type": "get_question", "index": i})[0][1]
            self.assertEqual((res["type"], res["index"], res["total"]), ("question", i, 3))
            ids.append(res["question"]["id"])
        self.assertEqual(ids, [SAMPLE[i]["id"] for i in order])
        # 同一考生重复请求同一题号：内容稳定
        first = svc.handle("c1", "10.0.0.1", {"type": "get_question", "index": 1})[0][1]
        self.assertEqual(first["question"]["id"], ids[0])
        # 关闭打乱：按题库原顺序
        svc.set_limits(shuffle_questions=False)
        svc.client_connected("c2", "10.0.0.2")
        svc.handle("c2", "10.0.0.2", {"type": "get_count"})
        self.assertEqual(svc.sessions["c2"].order, [0, 1, 2])
        # 重新开始考试会重新生成顺序
        svc.set_limits(shuffle_questions=True)
        svc.start_exam(SAMPLE, 5)
        for s in svc.sessions.values():
            self.assertEqual(s.order, [])

    def test_shuffle_gives_different_order_per_student(self):
        svc = ExamService()
        svc.set_limits(shuffle_questions=True, max_attempts_per_ip=0)
        svc.start_exam(SAMPLE * 40, 5)  # 120 题，顺序几乎不可能完全一致
        orders = []
        for i in range(6):
            cid = f"c{i}"
            svc.client_connected(cid, f"10.0.0.{i + 1}")
            svc.handle(cid, f"10.0.0.{i + 1}", {"type": "get_count"})
            orders.append(tuple(svc.sessions[cid].order))
        self.assertEqual(len(set(orders)), len(orders))
        for o in orders:
            self.assertEqual(len(set(o)), len(o))
            self.assertEqual(sorted(o), list(range(len(SAMPLE) * 40)))

    def test_retest_after_timeout_is_allowed(self):
        """超时自动结算后，只要还有剩余次数，重新测试必须可用。"""
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=3, max_exam_minutes=1)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.1")
        t0 = 100.0
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"}, now=t0)
        svc.handle("c1", "10.0.0.1", {"type": "get_question", "index": 1}, now=t0 + 5)
        out = svc.check_timeouts(now=t0 + 61)
        self.assertEqual(len(out), 1)
        payload = out[0][1]
        self.assertEqual(payload["type"], "exam_timeout")
        # 超时推送里带剩余次数（3 次上限，已用 1 次 → 还剩 2 次）
        self.assertEqual(payload["remaining_attempts"], 2)
        self.assertTrue(svc.sessions["c1"].timed_out)

        # 超时后直接点“重新测试”：允许，并重新计时
        ack = svc.handle("c1", "10.0.0.1", {"type": "retest"}, now=t0 + 70)[0][1]
        self.assertEqual(ack["type"], "retest_ack", ack)
        self.assertEqual(ack["remaining_attempts"], 1)
        s = svc.sessions["c1"]
        self.assertEqual((s.finished, s.timed_out, s.current_index, s.score), (False, False, 0, 0))
        self.assertEqual(s.started_at, t0 + 70)
        self.assertEqual(svc.handle("c1", "10.0.0.1", {"type": "get_question", "index": 1}, now=t0 + 71)[0][1]["type"], "question")

        # 超时后回到主界面再点“开始答题”（带 new_attempt）：同样允许
        svc.check_timeouts(now=t0 + 200)  # 第二次又超时
        self.assertTrue(svc.sessions["c1"].timed_out)
        res = svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三", "new_attempt": True}, now=t0 + 300)[0][1]
        self.assertEqual(res["type"], "name_ack")
        self.assertEqual(res["remaining_attempts"], 0)
        self.assertEqual(svc.sessions["c1"].started_at, t0 + 300)
        self.assertFalse(svc.sessions["c1"].timed_out)

        # 次数用尽后再想重测：拒绝，且保留状态不被重新计时
        svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [
            {"id": 1, "answer": "x"}, {"id": 2, "answer": "x"}, {"id": 3, "answer": "x"}]}, now=t0 + 320)
        blocked = svc.handle("c1", "10.0.0.1", {"type": "retest"}, now=t0 + 330)[0][1]
        self.assertEqual(blocked["code"], "retest_limit")
        self.assertIsNone(svc.sessions["c1"].started_at)

    def test_new_attempt_flag_resets_finished_round(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=2)
        svc.start_exam(SAMPLE, 10)
        svc.client_connected("c1", "10.0.0.1")
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"})
        res = svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [
            {"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 2, "answer": "<a>"}, {"id": 3, "answer": "网络层"}]})[0][1]
        self.assertEqual((res["type"], res["score"]), ("result", 30))
        self.assertEqual(res["remaining_attempts"], 1)
        # 交卷后回到主界面再点开始（new_attempt）：清空上一轮，允许第二次
        ack = svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]
        self.assertEqual(ack["type"], "name_ack")
        self.assertEqual(ack["remaining_attempts"], 0)
        s = svc.sessions["c1"]
        self.assertEqual((s.finished, s.score, s.current_index), (False, 0, 0))
        # 不带 new_attempt 的普通改名不清空已交卷状态
        svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [
            {"id": 1, "answer": "x"}, {"id": 2, "answer": "x"}, {"id": 3, "answer": "x"}]})
        self.assertTrue(svc.sessions["c1"].finished)
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "李四"})
        self.assertTrue(svc.sessions["c1"].finished)

    def test_limits_message(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=3, max_exam_minutes=2)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.1")
        t0 = 500.0
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"}, now=t0)
        t0 += 30
        msg = svc.handle("c1", "10.0.0.1", {"type": "get_limits"}, now=t0)[0][1]
        self.assertEqual(msg["type"], "limits")
        self.assertEqual((msg["max_attempts"], msg["used_attempts"], msg["remaining_attempts"]), (3, 1, 2))
        self.assertEqual((msg["max_exam_minutes"], msg["remaining_seconds"]), (2, 90))
        self.assertTrue(msg["running"])

    def test_limits_message_reports_remaining_time(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=3, max_exam_minutes=2)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.1")
        t0 = 500.0
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"}, now=t0)
        t0 += 30
        msg = svc.handle("c1", "10.0.0.1", {"type": "get_limits"}, now=t0)[0][1]
        self.assertEqual(msg["type"], "limits")
        self.assertEqual(msg["max_attempts"], 3)
        self.assertEqual(msg["used_attempts"], 1)
        self.assertEqual(msg["remaining_attempts"], 2)
        self.assertEqual(msg["max_exam_minutes"], 2)
        self.assertEqual(msg["remaining_seconds"], 90)
        self.assertTrue(msg["running"])
        # 不限时不限次：剩余字段为 None
        svc.set_limits(max_attempts_per_ip=0, max_exam_minutes=0)
        msg = svc.handle("c1", "10.0.0.1", {"type": "get_limits"}, now=t0)[0][1]
        self.assertIsNone(msg["remaining_attempts"])
        self.assertIsNone(msg["remaining_seconds"])
        # 剩余秒数不为负
        svc.set_limits(max_exam_minutes=1)
        msg = svc.handle("c1", "10.0.0.1", {"type": "get_limits"}, now=t0 + 9999)[0][1]
        self.assertEqual(msg["remaining_seconds"], 0)

    def test_get_explanation_gate_and_payload(self):
        qs = [dict(SAMPLE[0], explanation="WinUI3 命名空间"), dict(SAMPLE[1], explanation="超链接标签")]
        svc = ExamService()
        svc.start_exam(qs, 5)
        svc.client_connected("c1", "10.0.0.1")
        # 默认关闭：返回错误
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": []})[0][1]
        self.assertEqual(res["type"], "error")
        svc.set_limits(show_explanation=True)
        # 考试进行中：不提供解析
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": []})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertIn("进行中", res["message"])
        # 交卷后结束考试：可查看解析，答案以服务端已提交的为准
        svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [
            {"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 2, "answer": "<p>"}]})
        svc.stop_exam()
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": []})[0][1]
        self.assertEqual(res["type"], "explanation")
        self.assertEqual(res["total"], 2)
        first, second = res["items"]
        self.assertEqual((first["index"], first["your_answer"], first["correct"]), (1, "Microsoft.UI.Xaml", True))
        self.assertEqual(first["answer"], "Microsoft.UI.Xaml")
        self.assertEqual(first["explanation"], "WinUI3 命名空间")
        self.assertEqual((second["index"], second["your_answer"], second["answer"], second["correct"]),
                         (2, "<p>", "<a>", False))
        # 客户端额外上报的答案不覆盖服务端权威答案
        spoof = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": [
            {"id": 2, "answer": "<a>"}]})[0][1]
        self.assertFalse(spoof["items"][1]["correct"])
        # 未开启时即使结束也拒绝
        svc.set_limits(show_explanation=False)
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")

    def test_get_explanation_uses_reported_answers_when_not_submitted(self):
        qs = [dict(SAMPLE[0], explanation="解析")]
        svc = ExamService()
        svc.set_limits(show_explanation=True)
        svc.start_exam(qs, 5)
        svc.client_connected("c1", "10.0.0.1")
        svc.handle("c1", "10.0.0.1", {"type": "get_count"})
        svc.stop_exam()
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": [
            {"id": 1, "answer": "Microsoft.UI.Xaml"}]})[0][1]
        self.assertEqual(res["type"], "explanation")
        self.assertTrue(res["items"][0]["correct"])
        # 非法 id / 非字符串答案被忽略
        res2 = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": [
            {"id": 99, "answer": "x"}, {"id": 1, "answer": 123}, "bad"]})[0][1]
        self.assertEqual((res2["items"][0]["your_answer"], res2["items"][0]["correct"]), ("", False))

    def test_explanation_new_round_stop_without_start_ignores_stale_answers(self):
        """新一轮开始后直接停止、学生未点击开始：查看解析应为（未作答），不能残留上一轮答案。"""
        qs = [dict(SAMPLE[0], explanation="解析1"), dict(SAMPLE[1], explanation="解析2")]
        svc = ExamService()
        svc.set_limits(show_explanation=True)
        svc.start_exam(qs, 5)
        svc.client_connected("c1", "10.0.0.1")
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.handle("c1", "10.0.0.1", {"type": "get_question", "index": 1})
        sub = svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [
            {"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 2, "answer": "<p>"}]})[0][1]
        self.assertEqual((sub["type"], sub["correct"]), ("result", 1))
        svc.stop_exam()
        first = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": []})[0][1]
        self.assertEqual([(it["your_answer"], it["correct"]) for it in first["items"]],
                         [("Microsoft.UI.Xaml", True), ("<p>", False)])
        # 老师开始新一轮后停止，学生没有点击“开始答题”；客户端本地仍残留上一轮 lastAnswers 并上报
        svc.start_exam(qs, 5)
        self.assertEqual(svc.ip_last_answers, {})
        self.assertEqual(svc.sessions["c1"].answers, {})
        svc.stop_exam()
        stale = [
            {"id": 1, "answer": "Microsoft.UI.Xaml"},
            {"id": 2, "answer": "<p>"},
        ]
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": stale})[0][1]
        self.assertEqual(res["type"], "explanation")
        self.assertEqual([(it["your_answer"], it["correct"]) for it in res["items"]],
                         [("", False), ("", False)])
        # 也伪造全对答案：未参加本轮时一律不采纳
        forged = [{"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 2, "answer": "<a>"}]
        res2 = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": forged})[0][1]
        self.assertEqual([(it["your_answer"], it["correct"]) for it in res2["items"]],
                         [("", False), ("", False)])

    def test_explanation_when_attempts_exhausted_gates(self):
        qs = [dict(SAMPLE[0], explanation="解析1"), dict(SAMPLE[1], explanation="解析2")]
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=1, show_explanation=False,
                       show_explanation_when_attempts_exhausted=True)
        svc.start_exam(qs, 5)
        svc.client_connected("c1", "10.0.0.1")
        # 次数尚未用完：新开关开启也拒绝，并给出明确提示
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertIn("尚未用完", res["message"])
        # 开始作答第 1 次（剩余 0 但作答中）：拒绝
        ack = svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"})[0][1]
        self.assertEqual(ack["remaining_attempts"], 0)
        self.assertFalse(ack["explanation_available"])
        self.assertTrue(ack["show_explanation_when_attempts_exhausted"])
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertIn("进行中", res["message"])
        # 未交卷前任何入口都不可用
        self.assertFalse(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        # 交卷后考试仍在进行：新开关允许查看，答案以服务端记录为准
        sub = svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [
            {"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 2, "answer": "<p>"}]})[0][1]
        self.assertEqual(sub["type"], "result")
        self.assertTrue(sub["running"])
        self.assertTrue(sub["explanation_available"])
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": []})[0][1]
        self.assertEqual(res["type"], "explanation")
        self.assertEqual(res["total"], 2)
        first, second = res["items"]
        self.assertEqual((first["index"], first["your_answer"], first["correct"], first["explanation"]),
                         (1, "Microsoft.UI.Xaml", True, "解析1"))
        self.assertEqual((second["correct"], second["answer"]), (False, "<a>"))
        # 关闭新开关（旧开关保持关闭）：立即拒绝
        svc.set_limits(show_explanation_when_attempts_exhausted=False)
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertEqual(res["message"], "老师未开启解析")
        self.assertFalse(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        # 重新开启后，教师停止考试仍可查看
        svc.set_limits(show_explanation_when_attempts_exhausted=True)
        svc.stop_exam()
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "explanation")

    def test_explanation_exhausted_only_when_limit_exhausted(self):
        qs = [dict(SAMPLE[0], explanation="解析1")]
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=2, show_explanation_when_attempts_exhausted=True)
        svc.start_exam(qs, 5)
        svc.client_connected("c1", "10.0.0.1")
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"})
        svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [{"id": 1, "answer": "Microsoft.UI.Xaml"}]})
        # 已用 1 次，仍剩 1 次：新开关开启也不允许
        limits = svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]
        self.assertEqual(limits["remaining_attempts"], 1)
        self.assertFalse(limits["explanation_available"])
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertIn("尚未用完", res["message"])
        # 不限次数（limit=0）：remaining 为 None，不等于耗尽
        svc.set_limits(max_attempts_per_ip=0)
        limits = svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]
        self.assertIsNone(limits["remaining_attempts"])
        self.assertFalse(limits["explanation_available"])
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertIn("尚未用完", res["message"])
        # 旧开关单独开启时保持原有语义：进行中拒绝、停止后允许
        svc.set_limits(max_attempts_per_ip=2, show_explanation=True, show_explanation_when_attempts_exhausted=False)
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertIn("进行中", res["message"])
        fp = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})
        self.assertEqual(len(fp), 1)
        svc.stop_exam()
        limits = svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]
        self.assertTrue(limits["explanation_available"])
        self.assertEqual(svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]["type"], "explanation")

    def test_explanation_exhausted_timeout_retest_reject_and_new_round(self):
        qs = [dict(SAMPLE[0], explanation="解析1")]
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=1, max_exam_minutes=1,
                       show_explanation_when_attempts_exhausted=True)
        svc.start_exam(qs, 5)
        svc.client_connected("c1", "10.0.0.1")
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"})
        svc.handle("c1", "10.0.0.1", {"type": "get_question", "index": 1})
        # 超时：会话被标记结束，考试仍在进行，允许查看解析
        expired = svc.check_timeouts(now=svc.sessions["c1"].started_at + 61)
        self.assertEqual(expired[0][1]["type"], "exam_timeout")
        self.assertTrue(expired[0][1]["explanation_available"])
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "explanation")
        self.assertFalse(res["items"][0]["correct"])
        # 同一 IP 的另一条新会话（例如刷新后）已耗尽：直接可用，且不开始计时
        svc.client_connected("c2", "10.0.0.1")
        hs = svc.handle("c2", "10.0.0.1", {"type": "hello"})[0][1]
        self.assertTrue(hs["explanation_available"])
        self.assertEqual(hs["remaining_attempts"], 0)
        self.assertFalse(svc.sessions["c2"].attempt_counted)
        self.assertIsNone(svc.sessions["c2"].started_at)
        self.assertEqual(svc.handle("c2", "10.0.0.1", {"type": "get_explanation"})[0][1]["type"], "explanation")
        # 重测被拒的会话（attempt_counted=False, rejected=True）：允许查看
        rej = svc.handle("c2", "10.0.0.1", {"type": "retest"})[0][1]
        self.assertEqual(rej["type"], "error")
        self.assertEqual(rej["code"], "retest_limit")
        res = svc.handle("c2", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "explanation")
        # 教师停止考试时最后一次作答尚未交卷：running=False 后允许
        svc.start_exam(qs, 5)
        svc.handle("c2", "10.0.0.1", {"type": "set_name", "name": "李四"})
        self.assertFalse(svc.handle("c2", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        svc.stop_exam()
        self.assertTrue(svc.handle("c2", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        self.assertEqual(svc.handle("c2", "10.0.0.1", {"type": "get_explanation"})[0][1]["type"], "explanation")

    def test_explanation_after_submit_then_restart_client_keeps_submitted_answers(self):
        """答题完成后重启客户端（同 IP 新会话、本地无作答）：查看解析仍显示已提交的“你的答案”，而非未作答。"""
        from app.client_builder import client_expected_hash

        qs = [dict(SAMPLE[0], explanation="解析1"), dict(SAMPLE[1], explanation="解析2")]
        good = client_expected_hash()
        svc = ExamService(expected_client_hash=good)
        svc.set_limits(max_attempts_per_ip=1, show_explanation=True,
                       show_explanation_when_attempts_exhausted=True)
        svc.start_exam(qs, 5)
        svc.client_connected("c1", "10.0.0.1")
        self.assertEqual(
            svc.handle("c1", "10.0.0.1", {"type": "hello", "name": "张三", "client_hash": good})[0][1]["type"],
            "handshake",
        )
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三", "new_attempt": True})
        # 答对第 1 题、答错第 2 题
        sub = svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [
            {"id": 1, "answer": "Microsoft.UI.Xaml"}, {"id": 2, "answer": "<p>"}]})[0][1]
        self.assertEqual((sub["type"], sub["score"], sub["correct"]), ("result", 5, 1))
        self.assertEqual(svc.ip_last_answers["10.0.0.1"], {1: "Microsoft.UI.Xaml", 2: "<p>"})

        # 重启客户端：同 IP 新连接，本地 lastAnswers 为空，查看解析只上报 answers: []
        svc.client_disconnected("c1")
        svc.client_connected("c2", "10.0.0.1")
        hs = svc.handle("c2", "10.0.0.1", {"type": "hello", "name": "张三", "client_hash": good})[0][1]
        self.assertTrue(hs["explanation_available"])
        res = svc.handle("c2", "10.0.0.1", {"type": "get_explanation", "answers": []})[0][1]
        self.assertEqual(res["type"], "explanation")
        first, second = res["items"]
        self.assertEqual((first["your_answer"], first["correct"]), ("Microsoft.UI.Xaml", True))
        self.assertEqual((second["your_answer"], second["correct"]), ("<p>", False))
        # 重启后的客户端即使上报空答案或伪造答案，仍以服务端保存的已提交答案为准
        spoof = svc.handle("c2", "10.0.0.1", {"type": "get_explanation", "answers": [
            {"id": 1, "answer": "x"}, {"id": 2, "answer": "<a>"}]})[0][1]
        self.assertEqual(
            [(it["your_answer"], it["correct"]) for it in spoof["items"]],
            [("Microsoft.UI.Xaml", True), ("<p>", False)],
        )
        # 重置本轮（切换题库/重启监听）与老师开始新一轮都会清空保存的答案
        svc.reset_exam_round()
        self.assertEqual(svc.ip_last_answers, {})
        svc.start_exam(qs, 5)
        self.assertEqual(svc.ip_last_answers, {})


class TeacherClientActionTests(unittest.TestCase):
    """老师右键客户端操作：断开连接 / 立即交卷 / 临时封禁 / 永久封禁 / 发送消息。"""

    def setUp(self):
        self.svc = ExamService()
        self.svc.start_exam(SAMPLE, 5)
        self.svc.client_connected("c1", "10.0.0.5")
        self.svc.handle("c1", "10.0.0.5", {"type": "hello"})
        self.svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        self.svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})

    def test_teacher_disconnect_notice_and_reconnect_returns_home_without_extra_deduction(self):
        self.svc.set_limits(max_attempts_per_ip=5)
        self.assertEqual(self.svc.remaining_attempts("10.0.0.5"), 4)
        payload = self.svc.teacher_disconnect_payload("")
        self.assertEqual(payload, {
            "type": "server_notice",
            "action": "disconnect",
            "title": "老师已断开连接",
            "reason": DEFAULT_DISCONNECT_REASON,
            "detail": f"原因：{DEFAULT_DISCONNECT_REASON}\n你可以点击“重新连接”重新开始测试，或联系老师。",
        })
        custom = self.svc.teacher_disconnect_payload(" 去隔壁教室 ")
        self.assertEqual((custom["reason"], custom["detail"]), (
            "去隔壁教室", "原因：去隔壁教室\n你可以点击“重新连接”重新开始测试，或联系老师。",
        ))
        # 老师断开：正在进行的测试立刻结束；本次次数已在开始时计入，重连不继承旧进度、也不再额外扣次数
        self.svc.teacher_disconnect("c1", "去隔壁教室")
        self.assertTrue(self.svc.sessions["c1"].kicked_by_teacher)
        self.assertEqual(self.svc.ip_attempts["10.0.0.5"], 1)   # 已开始的这次测试算 1 次，断开不退回
        self.svc.client_disconnected("c1")
        self.svc.client_connected("c2", "10.0.0.5")
        s2 = self.svc.sessions["c2"]
        self.assertFalse(s2.duplicate_rejected)
        self.assertTrue(s2.restarted_after_disconnect)
        self.assertEqual(s2.name, "张三")   # 重连立刻保留/恢复姓名
        self.assertEqual((s2.current_index, s2.attempt_counted), (0, False))
        self.assertFalse(s2.finished)
        replies = self.svc.handle("c2", "10.0.0.5", {"type": "hello"})
        self.assertEqual(len(replies), 1)
        hs = replies[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertTrue(hs.get("restarted"))
        # 重连不额外扣次数：仍是用过 1 次、剩余 4 次；尚未开始计时/答题（回到主界面）
        self.assertEqual((hs["used_attempts"], hs["remaining_attempts"]), (1, 4))
        self.assertEqual(self.svc.ip_attempts["10.0.0.5"], 1)
        self.assertFalse(s2.attempt_counted)
        self.assertIsNone(s2.started_at)
        self.assertIsNone(self.svc.remaining_seconds(s2, time.time()))
        # 考生回到主界面后点击“开始答题”：这是新的一次测试，按正常流程计入第 2 次（剩余 3 次）并开始计时
        ack = self.svc.handle("c2", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]
        self.assertEqual(ack["type"], "name_ack")
        self.assertEqual(self.svc.ip_attempts["10.0.0.5"], 2)
        self.assertEqual(ack["remaining_attempts"], 3)
        self.assertTrue(s2.attempt_counted)
        self.assertIsNotNone(s2.started_at)
        self.assertFalse(s2.finished)
        self.assertEqual(self.svc.handle("c2", "10.0.0.5", {"type": "get_count"})[0][1]["total"], len(SAMPLE))
        q = self.svc.handle("c2", "10.0.0.5", {"type": "get_question", "index": 1})[0][1]
        self.assertEqual((q["type"], q["index"]), ("question", 1))
        self.assertEqual(self.svc.sessions["c2"].current_index, 1)
        # 之后普通断线重连（非老师断开）：正常继承进度，不再 restarted/扣次数
        self.svc.client_disconnected("c2")
        self.svc.client_connected("c3", "10.0.0.5")
        hs2 = self.svc.handle("c3", "10.0.0.5", {"type": "hello"})[0][1]
        self.assertNotIn("restarted", hs2)
        self.assertEqual((self.svc.sessions["c3"].current_index, self.svc.ip_attempts["10.0.0.5"]), (1, 2))

    def test_disconnect_reconnect_last_attempt_used_returns_home_then_start_denied(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=1)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello"})
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})
        svc.teacher_disconnect("c1", "重新开始")
        svc.client_disconnected("c1")
        svc.client_connected("c2", "10.0.0.5")
        replies = svc.handle("c2", "10.0.0.5", {"type": "hello"})
        self.assertEqual(len(replies), 1)   # 不再额外扣次数，不会在握手后紧跟 retest_limit 错误
        hs = replies[0][1]
        self.assertTrue(hs.get("restarted"))
        self.assertEqual(hs["remaining_attempts"], 0)
        self.assertEqual(hs["used_attempts"], 1)
        self.assertFalse(svc.sessions["c2"].rejected)
        self.assertFalse(svc.sessions["c2"].attempt_counted)
        ack = svc.handle("c2", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]
        self.assertEqual(ack["code"], "retest_limit")
        self.assertEqual(svc.ip_attempts, {"10.0.0.5": 1})
        self.assertFalse(svc.sessions["c2"].attempt_counted)

    def test_disconnect_reconnect_restores_name_after_new_round_cleared_cache(self):
        """老师开始新一轮会清空本轮姓名缓存；老师断开后的重连仍应立即恢复考生姓名。"""
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=5)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三"})
        svc.start_exam(SAMPLE, 5)   # 新一轮：ip_names 与本轮会话姓名按原规则清空
        self.assertEqual(svc.ip_names, {})
        self.assertEqual(svc.sessions["c1"].name, "")
        svc.teacher_disconnect("c1", "重新开始")
        svc.client_disconnected("c1")
        svc.client_connected("c2", "10.0.0.5")
        s2 = svc.sessions["c2"]
        self.assertEqual(s2.name, "张三")   # 新连接一建立就立即显示姓名
        hs = svc.handle("c2", "10.0.0.5", {"type": "hello"})[0][1]
        self.assertEqual((hs["type"], hs["name"], hs.get("restarted")), ("handshake", "张三", True))
        # 重新打开页面先探测姓名时也直接沿用，不再追问
        svc.client_disconnected("c2")
        svc.client_connected("c3", "10.0.0.5")
        # 第二次连接没有重连标记（普通连接），缓存已恢复 → 探针返回已有姓名
        self.assertEqual(svc.handle("c3", "10.0.0.5", {"type": "get_name"})[0][1], {"type": "name_known", "name": "张三"})

    def test_disconnect_reconnect_does_not_charge_again_on_repeat_reconnect(self):
        """断开重连不额外扣次数；未点击开始前普通闪断重连保持同样剩余次数，点击开始才计入下一次。"""
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=3)
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三"})
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        self.assertEqual(svc.ip_attempts["10.0.0.5"], 1)
        svc.teacher_disconnect("c1", "重新开始")
        svc.client_disconnected("c1")
        svc.client_connected("c2", "10.0.0.5")
        hs2 = svc.handle("c2", "10.0.0.5", {"type": "hello"})[0][1]
        self.assertTrue(hs2.get("restarted"))
        self.assertEqual((hs2["used_attempts"], hs2["remaining_attempts"]), (1, 2))
        self.assertEqual(svc.ip_attempts["10.0.0.5"], 1)
        # 尚未点击“开始答题”时网络闪断（普通重连，非老师断开）：次数不变
        svc.client_disconnected("c2")
        svc.client_connected("c3", "10.0.0.5")
        s3 = svc.sessions["c3"]
        self.assertEqual(s3.name, "张三")
        hs = svc.handle("c3", "10.0.0.5", {"type": "hello"})[0][1]
        self.assertNotIn("restarted", hs)
        self.assertEqual((hs["used_attempts"], hs["remaining_attempts"]), (1, 2))
        # 点击开始才按正常流程计入第 2 次（剩余 1 次）
        ack = svc.handle("c3", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]
        self.assertEqual((ack["type"], ack["remaining_attempts"]), ("name_ack", 1))
        self.assertEqual(svc.ip_attempts["10.0.0.5"], 2)
        self.assertTrue(s3.attempt_counted)
        self.assertIsNotNone(s3.started_at)

    def test_exit_reenter_then_start_new_attempt_resets_timer_and_counts_again(self):
        """退出客户端重进后点击“开始答题”：按新一次测试重新计次，并从完整时限重新计时（不沿用上次剩余）。"""
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=4, max_exam_minutes=2)
        svc.start_exam(SAMPLE, 5)
        t0 = 1000.0
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三"}, now=t0)
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True}, now=t0)
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1}, now=t0 + 1)
        s1 = svc.sessions["c1"]
        self.assertEqual((svc.ip_attempts["10.0.0.5"], svc.remaining_seconds(s1, t0 + 40)), (1, 80))
        # 退出客户端（连接断开），重新打开页面：新连接继承的是上次未完成的作答
        svc.client_disconnected("c1")
        svc.client_connected("c2", "10.0.0.5")
        hs = svc.handle("c2", "10.0.0.5", {"type": "hello"}, now=t0 + 40)[0][1]
        self.assertEqual(hs["type"], "handshake")
        s2 = svc.sessions["c2"]
        self.assertTrue(s2.inherited_attempt)
        self.assertEqual((s2.started_at, s2.current_index), (t0, 1))
        # 重新点击“开始答题”（new_attempt）：作为新的一次测试，次数再 -1，计时从头开始
        ack = svc.handle(
            "c2", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True}, now=t0 + 45
        )[0][1]
        self.assertEqual((ack["type"], ack["used_attempts"], ack["remaining_attempts"]), ("name_ack", 2, 2))
        self.assertEqual(s2.started_at, t0 + 45)
        self.assertFalse(s2.inherited_attempt)
        self.assertEqual((s2.current_index, s2.answered, s2.attempt_counted), (0, 0, True))
        self.assertEqual(svc.remaining_seconds(s2, t0 + 45), 120)  # 完整 2 分钟，而不是上次剩下的 80 秒
        self.assertEqual(svc.handle("c2", "10.0.0.5", {"type": "get_count"}, now=t0 + 46)[0][1]["remaining_seconds"], 119)
        # 同一页面的普通网络重连（不带 new_attempt）仍继续当前测试与计时，不额外计次
        svc.client_disconnected("c2")
        svc.client_connected("c3", "10.0.0.5")
        hs3 = svc.handle("c3", "10.0.0.5", {"type": "hello"}, now=t0 + 50)[0][1]
        self.assertEqual(hs3["type"], "handshake")
        s3 = svc.sessions["c3"]
        self.assertEqual((s3.started_at, svc.ip_attempts["10.0.0.5"]), (t0 + 45, 2))
        self.assertEqual(svc.remaining_seconds(s3, t0 + 55), 110)

    def test_teacher_add_attempts_bonus_and_consumption(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=1)
        svc.start_exam(SAMPLE, 5)
        t0 = 1000.0
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三"}, now=t0)
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True}, now=t0)
        self.assertEqual((svc.ip_attempts["10.0.0.5"], svc.remaining_attempts("10.0.0.5")), (1, 0))
        # 剩余 0 次时老师增加 2 次 → 剩余 2 次
        self.assertTrue(svc.teacher_add_attempts("c1", 2))
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 2)
        # 交卷后连续重测：先用基础次数之外的 bonus；每次开始消耗 1 次
        answers = [{"id": q["id"], "answer": q["answer"]} for q in SAMPLE]
        svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": answers}, now=t0 + 5)
        r1 = svc.handle("c1", "10.0.0.5", {"type": "retest"}, now=t0 + 10)[0][1]
        self.assertEqual((r1["type"], r1["remaining_attempts"]), ("retest_ack", 1))
        self.assertEqual(svc.ip_attempts["10.0.0.5"], 2)
        svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": answers}, now=t0 + 15)
        r2 = svc.handle("c1", "10.0.0.5", {"type": "retest"}, now=t0 + 20)[0][1]
        self.assertEqual((r2["type"], r2["remaining_attempts"]), ("retest_ack", 0))
        self.assertEqual(svc.ip_attempts["10.0.0.5"], 3)
        svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": answers}, now=t0 + 25)
        blocked = svc.handle("c1", "10.0.0.5", {"type": "retest"}, now=t0 + 30)[0][1]
        self.assertEqual(blocked["code"], "retest_limit")
        # 立即交卷清空剩余（含 bonus）；之后老师再增加 1 次仍可恢复
        self.assertTrue(svc.teacher_add_attempts("c1", 1))
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 1)
        svc.teacher_force_submit("c1", "测试")
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 0)
        self.assertTrue(svc.teacher_add_attempts("c1", 1))
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 1)
        self.assertEqual(svc.teacher_add_attempts("missing", 1), False)

    def test_teacher_set_attempts_can_reduce_remaining_attempts(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=5)
        svc.start_exam(SAMPLE, 5)
        t0 = 5000.0
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三"}, now=t0)
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True}, now=t0)
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 4)
        # 负数减少：当前剩余 4 次，设置 -2 次 → 剩余 2 次
        self.assertTrue(svc.teacher_add_attempts("c1", -2))
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 2)
        answers = [{"id": q["id"], "answer": q["answer"]} for q in SAMPLE]
        # 开始并交卷：剩余 2 → 1 → 0
        svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": answers}, now=t0 + 5)
        r1 = svc.handle("c1", "10.0.0.5", {"type": "retest"}, now=t0 + 10)[0][1]
        self.assertEqual((r1["type"], r1["remaining_attempts"]), ("retest_ack", 1))
        svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": answers}, now=t0 + 15)
        r2 = svc.handle("c1", "10.0.0.5", {"type": "retest"}, now=t0 + 20)[0][1]
        self.assertEqual((r2["type"], r2["remaining_attempts"]), ("retest_ack", 0))
        svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": answers}, now=t0 + 25)
        blocked = svc.handle("c1", "10.0.0.5", {"type": "retest"}, now=t0 + 30)[0][1]
        self.assertEqual((blocked["type"], blocked["code"]), ("error", "retest_limit"))
        # 减少超过当前剩余：最低到 0，不产生负剩余
        self.assertTrue(svc.teacher_add_attempts("c1", -5))
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 0)
        # 之后再加 1 次仍可恢复
        self.assertTrue(svc.teacher_add_attempts("c1", 1))
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 1)
        # 设置 0 不修改
        self.assertTrue(svc.teacher_add_attempts("c1", 0))
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 1)
        # 立即交卷清空后，减少次数仍不低于 0
        svc.teacher_force_submit("c1", "测试")
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 0)
        self.assertTrue(svc.teacher_add_attempts("c1", -3))
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 0)
        self.assertTrue(svc.teacher_add_attempts("c1", 2))
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 2)
        self.assertTrue(svc.teacher_add_attempts("c1", -1))
        self.assertEqual(svc.remaining_attempts("10.0.0.5"), 1)

    def test_teacher_add_time_extends_deadline_and_timeout(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=3, max_exam_minutes=1)
        svc.start_exam(SAMPLE, 5)
        t0 = 2000.0
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三"}, now=t0)
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True}, now=t0)
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1}, now=t0 + 10)
        s = svc.sessions["c1"]
        self.assertEqual(svc.remaining_seconds(s, t0 + 10), 50)
        self.assertTrue(svc.teacher_add_time("c1", 2, now=t0 + 10))
        self.assertEqual(s.extra_time_seconds, 120)
        self.assertEqual(svc.remaining_seconds(s, t0 + 10), 170)
        lim = svc.handle("c1", "10.0.0.5", {"type": "get_limits"}, now=t0 + 10)[0][1]
        self.assertEqual(lim["remaining_seconds"], 170)
        # 原截止时间 t0+60 不再超时；延后到 t0+180 才超时
        self.assertEqual(svc.check_timeouts(now=t0 + 60), [])
        self.assertEqual(svc.check_timeouts(now=t0 + 179), [])
        out = svc.check_timeouts(now=t0 + 180)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][1]["type"], "exam_timeout")
        self.assertTrue(s.finished and s.timed_out)
        self.assertEqual(svc.teacher_add_time("missing", 1), False)

    def test_teacher_set_time_can_reduce_remaining_time(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=3, max_exam_minutes=3)
        svc.start_exam(SAMPLE, 5)
        t0 = 3000.0
        svc.client_connected("c1", "10.0.0.5")
        svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三"}, now=t0)
        svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True}, now=t0)
        svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1}, now=t0 + 1)
        s = svc.sessions["c1"]
        self.assertEqual(svc.remaining_seconds(s, t0 + 10), 170)
        # 设置剩余时间为 -1 分钟：从当前剩余 2:50 减到 1:50（110 秒）
        self.assertTrue(svc.teacher_add_time("c1", -1, now=t0 + 10))
        self.assertEqual(svc.remaining_seconds(s, t0 + 10), 110)
        self.assertEqual(s.extra_time_seconds, -60)
        lim = svc.handle("c1", "10.0.0.5", {"type": "get_limits"}, now=t0 + 10)[0][1]
        self.assertEqual(lim["remaining_seconds"], 110)
        self.assertEqual(svc.check_timeouts(now=t0 + 119), [])
        out = svc.check_timeouts(now=t0 + 120)
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0][1]["type"], "exam_timeout")
        self.assertTrue(s.finished and s.timed_out)
        # 正负抵消：+2 分钟后再 -1 分钟 = 净 +1 分钟（下面用新会话验证）
        svc2 = ExamService()
        svc2.set_limits(max_exam_minutes=3)
        svc2.start_exam(SAMPLE, 5)
        t1 = 4000.0
        svc2.client_connected("b1", "10.0.0.6")
        svc2.handle("b1", "10.0.0.6", {"type": "hello", "name": "李四"}, now=t1)
        svc2.handle("b1", "10.0.0.6", {"type": "set_name", "name": "李四", "new_attempt": True}, now=t1)
        svc2.handle("b1", "10.0.0.6", {"type": "get_question", "index": 1}, now=t1 + 1)
        b = svc2.sessions["b1"]
        svc2.teacher_add_time("b1", -1, now=t1 + 10)   # 170 -> 110
        svc2.teacher_add_time("b1", 2, now=t1 + 10)    # 110 -> 230
        self.assertEqual(svc2.remaining_seconds(b, t1 + 10), 230)
        self.assertEqual((b.finished, b.timed_out), (False, False))
        # 未开始的会话减少时间不会变成负数偏移：之后开始仍按完整时长
        svc2.client_connected("b2", "10.0.0.7")
        svc2.handle("b2", "10.0.0.7", {"type": "hello", "name": "王五"}, now=t1)
        self.assertTrue(svc2.teacher_add_time("b2", -5, now=t1))
        self.assertEqual(svc2.sessions["b2"].extra_time_seconds, 0)
        svc2.handle("b2", "10.0.0.7", {"type": "set_name", "name": "王五", "new_attempt": True}, now=t1 + 20)
        self.assertEqual(svc2.remaining_seconds(svc2.sessions["b2"], t1 + 20), 180)

    def test_teacher_force_submit_settles_and_clears_remaining_attempts(self):
        self.svc.set_limits(max_attempts_per_ip=5)
        self.assertEqual(self.svc.remaining_attempts("10.0.0.5"), 4)
        cmd = self.svc.teacher_force_submit("c1", "")
        self.assertEqual(cmd, {
            "type": "teacher_force_submit",
            "title": "老师已要求立即交卷",
            "reason": DEFAULT_SUBMIT_REASON,
        })
        self.assertTrue(self.svc.sessions["c1"].force_submit_authorized)
        self.assertEqual(self.svc.remaining_attempts("10.0.0.5"), 0)
        res = self.svc.handle("c1", "10.0.0.5", {
            "type": "submit", "force": True, "elapsed_ms": 2500,
            "answers": [{"id": 1, "answer": "Microsoft.UI.Xaml"}],
        })[0][1]
        self.assertEqual(res["type"], "result")
        self.assertEqual((res["score"], res["correct"], res["forced"]), (5, 1, True))
        self.assertEqual(res["teacher_title"], "老师已要求立即交卷")
        self.assertEqual(
            res["teacher_detail"],
            "原因：" + DEFAULT_SUBMIT_REASON + "\n你的答卷已提交，本次成绩 5 分。请联系老师了解后续安排。",
        )
        self.assertFalse(self.svc.sessions["c1"].force_submit_authorized)
        self.assertTrue(self.svc.sessions["c1"].finished)
        self.assertEqual(self.svc.ip_last_scores, {"10.0.0.5": 5})
        # 再次重测被拒绝（剩余次数已清空）
        retest = self.svc.handle("c1", "10.0.0.5", {"type": "retest"})[0][1]
        self.assertEqual(retest["code"], "retest_limit")
        self.assertIn("本轮已不能再次测试", retest["message"])
        self.assertEqual(self.svc.remaining_attempts("10.0.0.5"), 0)
        # 重新连接后握手也报告剩余次数为 0
        self.svc.client_disconnected("c1")
        self.svc.client_connected("c2", "10.0.0.5")
        hs = self.svc.handle("c2", "10.0.0.5", {"type": "hello"})[0][1]
        self.assertEqual(hs["remaining_attempts"], 0)

    def test_teacher_force_submit_clears_even_unlimited_attempts(self):
        self.assertIsNone(self.svc.remaining_attempts("10.0.0.5"))
        self.svc.teacher_force_submit("c1", "无次数限制也要清空")
        self.assertEqual(self.svc.remaining_attempts("10.0.0.5"), 0)
        err = self.svc.handle("c1", "10.0.0.5", {"type": "retest"})[0][1]
        self.assertEqual(err["code"], "retest_limit")
        self.assertIn("本轮已不能再次测试", err["message"])

    def test_teacher_force_submit_authorization_only_for_target_session(self):
        svc = self.svc
        svc.client_connected("c2", "10.0.0.6")
        svc.handle("c2", "10.0.0.6", {"type": "hello"})
        svc.handle("c2", "10.0.0.6", {"type": "set_name", "name": "李四", "new_attempt": True})
        svc.handle("c2", "10.0.0.6", {"type": "get_question", "index": 1})
        svc.teacher_force_submit("c1", "只对 c1")
        # 未被授权的 c2 即使 force=true 也不能跳过完整提交校验
        res2 = svc.handle("c2", "10.0.0.6", {"type": "submit", "force": True, "answers": [{"id": 1, "answer": "Microsoft.UI.Xaml"}]})[0][1]
        self.assertEqual(res2["type"], "error")
        self.assertIn("应为 3 题", res2["message"])
        self.assertFalse(svc.sessions["c2"].finished)
        res1 = svc.handle("c1", "10.0.0.5", {"type": "submit", "force": True, "answers": []})[0][1]
        self.assertEqual((res1["type"], res1["score"]), ("result", 0))

    def test_teacher_force_submit_on_waiting_client_returns_notice_and_clears_attempts(self):
        svc = ExamService()
        svc.start_exam(SAMPLE, 5)
        svc.client_connected("c2", "10.0.0.6")
        svc.handle("c2", "10.0.0.6", {"type": "hello"})
        payload = svc.teacher_force_submit("c2", "请先交卷")
        self.assertEqual((payload["type"], payload["action"]), ("server_notice", "force_submit"))
        self.assertTrue(payload["detail"].startswith("原因：请先交卷\n"))
        self.assertIn("请先交卷", payload["detail"])
        self.assertIn("你还没有开始答题", payload["detail"])
        self.assertEqual(svc.remaining_attempts("10.0.0.6"), 0)

    def test_teacher_ban_ends_current_test_and_reconnect_returns_home_without_extra_deduction(self):
        svc = self.svc
        svc.set_limits(max_attempts_per_ip=5)
        self.assertEqual(svc.ip_attempts["10.0.0.5"], 1)
        svc.teacher_ban_ip("c1", "临时封禁", permanent=False)
        self.assertTrue(svc.sessions["c1"].kicked_by_teacher)
        self.assertIn("10.0.0.5", svc.ip_reconnect_restart)
        svc.client_disconnected("c1")
        self.assertEqual(svc.teacher_unban_ip("c1", permanent=False), "temp_ban")
        svc.client_connected("c2", "10.0.0.5")
        s2 = svc.sessions["c2"]
        self.assertTrue(s2.restarted_after_disconnect)
        self.assertEqual((s2.current_index, s2.attempt_counted, s2.name), (0, False, "张三"))
        hs = svc.handle("c2", "10.0.0.5", {"type": "hello"})[0][1]
        self.assertTrue(hs.get("restarted"))
        self.assertEqual((hs["used_attempts"], hs["remaining_attempts"]), (1, 4))  # 重连不额外扣次数

    def test_teacher_temp_ban_until_round_end_and_permanent_ban_until_server_close(self):
        svc = self.svc
        temp_payload = svc.teacher_ban_ip("c1", "", permanent=False)
        self.assertEqual((temp_payload["action"], temp_payload["title"]), ("temp_ban", "你已被暂时限制连接"))
        self.assertEqual(temp_payload["reason"], DEFAULT_TEMP_BAN_REASON)
        self.assertIn("本轮考试结束前无法进入答题", temp_payload["detail"])
        self.assertIn("尝试重连", temp_payload["detail"])
        self.assertTrue(temp_payload["detail"].startswith("原因："))
        self.assertIn("10.0.0.5", svc.ip_temp_bans)
        svc.client_disconnected("c1")
        svc.client_connected("c2", "10.0.0.5")
        s2 = svc.sessions["c2"]
        self.assertEqual((s2.ban_kind, s2.ban_reason), ("temp_ban", DEFAULT_TEMP_BAN_REASON))
        self.assertFalse(svc.should_push(s2))
        self.assertEqual(svc.handle("c2", "10.0.0.5", {"type": "get_name"})[0][1], temp_payload)
        # 本轮结束（停止考试）解除临时封禁：允许重连
        svc.stop_exam()
        svc.client_connected("c3", "10.0.0.5")
        self.assertEqual(svc.sessions["c3"].ban_kind, "")
        # 永久封禁：即使 stop/start/reset 也保持到服务端关闭
        perm_payload = svc.teacher_ban_ip("c3", " 严重违规 ", permanent=True)
        self.assertEqual((perm_payload["action"], perm_payload["title"]), ("ban_forever", "你已被限制连接"))
        self.assertEqual(perm_payload["reason"], "严重违规")
        self.assertIn("请联系老师", perm_payload["detail"])
        self.assertIn("尝试重连", perm_payload["detail"])
        self.assertTrue(perm_payload["detail"].startswith("原因："))
        svc.start_exam(SAMPLE, 5)
        svc.reset_exam_round()
        svc.client_connected("c4", "10.0.0.5")
        s4 = svc.sessions["c4"]
        self.assertEqual((s4.ban_kind, s4.ban_reason), ("permanent_ban", "严重违规"))
        notice = svc.handle("c4", "10.0.0.5", {"type": "get_name"})[0][1]
        self.assertEqual((notice["action"], notice["reason"]), ("ban_forever", "严重违规"))
        # 永久封禁默认原因
        svc2 = ExamService()
        svc2.start_exam(SAMPLE, 5)
        svc2.client_connected("x", "10.9.9.9")
        p = svc2.teacher_ban_ip("x", "", permanent=True)
        self.assertEqual(p["reason"], DEFAULT_PERMANENT_BAN_REASON)
        # 解除封禁：临时/永久都能解除并恢复连接
        svc3 = ExamService()
        svc3.start_exam(SAMPLE, 5)
        svc3.client_connected("a", "10.8.8.8")
        svc3.teacher_ban_ip("a", "临时", permanent=False)
        self.assertEqual(svc3.teacher_unban_ip("a", permanent=False), "temp_ban")
        self.assertNotIn("10.8.8.8", svc3.ip_temp_bans)
        svc3.teacher_ban_ip("a", "永久", permanent=True)
        self.assertIsNone(svc3.teacher_unban_ip("a", permanent=False))
        self.assertEqual(svc3.teacher_unban_ip("a", permanent=True), "permanent_ban")
        self.assertNotIn("10.8.8.8", svc3.ip_permanent_bans)
        svc3.client_connected("b", "10.8.8.8")
        self.assertEqual(svc3.sessions["b"].ban_kind, "")

    def test_teacher_message_payload(self):
        self.assertEqual(
            self.svc.teacher_message_payload("c1", "  请认真作答  "),
            {"type": "server_message", "information": "请认真作答"},
        )
        self.assertIsNone(self.svc.teacher_message_payload("c1", "   "))
        self.assertIsNone(self.svc.teacher_message_payload("missing", "hi"))

    def test_screenshot_guard_limits_payload_and_attempt_recording(self):
        self.svc.set_limits(prevent_screenshot=True)
        limits = self.svc.handle("c1", "10.0.0.5", {"type": "get_limits"})[0][1]
        self.assertTrue(limits["prevent_screenshot"])
        s = self.svc.sessions["c1"]
        self.assertEqual((s.screenshot_attempts, s.last_screenshot_method), (0, ""))
        # 客户端触发防截屏上报：只记录，不返回回复、不影响作答
        self.assertEqual(
            self.svc.handle("c1", "10.0.0.5", {"type": "screenshot_attempt", "method": "PrintScreen"}),
            [],
        )
        self.assertEqual((s.screenshot_attempts, s.last_screenshot_method), (1, "PrintScreen"))
        self.svc.handle("c1", "10.0.0.5", {"type": "screenshot_attempt", "method": "Win+Shift+S"})
        self.assertEqual((s.screenshot_attempts, s.last_screenshot_method), (2, "Win+Shift+S"))
        # 空/非法 method 用自然占位
        self.svc.handle("c1", "10.0.0.5", {"type": "screenshot_attempt", "method": "   "})
        self.assertEqual((s.screenshot_attempts, s.last_screenshot_method), (3, "截屏操作"))
        # 关闭防截屏：不再记录
        self.svc.set_limits(prevent_screenshot=False)
        self.assertFalse(self.svc.handle("c1", "10.0.0.5", {"type": "get_limits"})[0][1]["prevent_screenshot"])
        self.svc.handle("c1", "10.0.0.5", {"type": "screenshot_attempt", "method": "PrintScreen"})
        self.assertEqual((s.screenshot_attempts, s.last_screenshot_method), (3, "截屏操作"))


class ExplanationBeforeExamTests(unittest.TestCase):
    """回归：考试尚未开始时不能查看解析（即使已勾选“考试结束后允许查看解析”）。"""

    def _svc_with_explanation(self) -> ExamService:
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=1, show_explanation=True,
                       show_explanation_when_attempts_exhausted=True)
        svc.client_connected("c1", "10.0.0.1")
        return svc

    def test_before_any_exam_start_explanation_is_denied(self):
        # 模拟真实启动：config 里已开启解析，但本轮尚未点“开始考试”（题库可以已加载）
        svc = self._svc_with_explanation()
        svc.set_questions([dict(SAMPLE[0], explanation="解析1")])
        self.assertFalse(svc.state.running)
        self.assertFalse(svc.state.has_started)
        hs = svc.handle("c1", "10.0.0.1", {"type": "hello"})[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertTrue(hs["show_explanation"])
        # 握手、get_limits、result 里的解析入口都必须是不可用
        self.assertFalse(hs["explanation_available"])
        self.assertFalse(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": []})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertEqual(res["message"], "考试未开始，暂不能查看解析")
        # 也不能通过直接猜题号等方式拿到题目（未开始 nothing to explain）
        self.assertNotIn("items", res)

    def test_before_exam_start_without_questions_or_after_hello_still_denied(self):
        svc = self._svc_with_explanation()
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertEqual(res["message"], "考试未开始，暂不能查看解析")

    def test_before_exam_start_only_exhausted_switch_enabled_still_denied(self):
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=1, show_explanation=False,
                       show_explanation_when_attempts_exhausted=True)
        svc.client_connected("c1", "10.0.0.1")
        self.assertFalse(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertEqual(res["message"], "考试未开始，暂不能查看解析")

    def test_after_start_while_running_denied_then_after_stop_allowed(self):
        qs = [dict(SAMPLE[0], explanation="解析1"), dict(SAMPLE[1], explanation="解析2")]
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=1, show_explanation=True)
        svc.client_connected("c1", "10.0.0.1")
        svc.start_exam(qs, 5)
        # 进行中：不允许
        self.assertFalse(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertIn("进行中", res["message"])
        # 老师结束本轮后才允许，且包含完整解析
        svc.stop_exam()
        limits = svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]
        self.assertTrue(limits["explanation_available"])
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation", "answers": []})[0][1]
        self.assertEqual(res["type"], "explanation")
        self.assertEqual(res["total"], 2)
        self.assertTrue(all(it["explanation"] for it in res["items"]))

    def test_reset_exam_round_closes_explanation_until_next_start_and_stop(self):
        qs = [dict(SAMPLE[0], explanation="解析1")]
        svc = self._svc_with_explanation()
        svc.start_exam(qs, 5)
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"})
        svc.stop_exam()
        self.assertTrue(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        # 切换题库/重启监听/重置本轮：回到“考试未开始”，解析立即不可用
        svc.reset_exam_round()
        self.assertFalse(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertEqual(res["message"], "考试未开始，暂不能查看解析")
        # 新一轮开始：进行中不允许；结束本轮后才重新允许
        svc.set_questions(qs)
        svc.start_exam(qs, 5)
        self.assertFalse(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        svc.stop_exam()
        self.assertTrue(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])

    def test_new_exam_round_clears_previous_round_explanation(self):
        qs = [dict(SAMPLE[0], explanation="解析1")]
        svc = ExamService()
        svc.set_limits(max_attempts_per_ip=1, show_explanation=True)
        svc.client_connected("c1", "10.0.0.1")
        svc.start_exam(qs, 5)
        svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"})
        svc.handle("c1", "10.0.0.1", {"type": "submit", "answers": [{"id": 1, "answer": "Microsoft.UI.Xaml"}]})
        # 已交卷但本轮仍在进行：旧开关不允许查看
        self.assertFalse(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        # 老师结束本轮后才允许
        svc.stop_exam()
        self.assertTrue(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        # 老师开始下一轮：新一轮进行中，旧解析不能再查看
        svc.start_exam(qs, 5)
        self.assertFalse(svc.handle("c1", "10.0.0.1", {"type": "get_limits"})[0][1]["explanation_available"])
        res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["type"], "error")
        self.assertIn("进行中", res["message"])
        # 只开旧开关、不开次数耗尽开关时，开始新一轮但未交卷也不能看
        svc2 = ExamService()
        svc2.set_limits(max_attempts_per_ip=0, show_explanation=True)
        svc2.client_connected("a", "10.0.0.2")
        svc2.start_exam(qs, 5)
        svc2.stop_exam()
        self.assertEqual(svc2.handle("a", "10.0.0.2", {"type": "get_explanation"})[0][1]["type"], "explanation")
        svc2.start_exam(qs, 5)
        self.assertEqual(svc2.handle("a", "10.0.0.2", {"type": "get_explanation"})[0][1]["type"], "error")

    def test_frozen_order_after_stop_does_not_reroll_for_reconnect_or_newcomer(self):
        import random as _random
        from unittest import mock
        qs = [dict(SAMPLE[i % len(SAMPLE)], id=i + 1, explanation=f"解析{i}") for i in range(8)]
        original_order = [3, 1, 7, 0, 5, 2, 6, 4]
        other_order = [6, 0, 4, 2, 7, 5, 1, 3]
        svc = ExamService()
        svc.set_limits(shuffle_questions=True, show_explanation=True)
        svc.client_connected("c1", "10.0.0.1")
        with mock.patch.object(_random, "sample", return_value=list(original_order)) as sample:
            svc.start_exam(qs, 5)
            svc.handle("c1", "10.0.0.1", {"type": "set_name", "name": "张三"})
            svc.handle("c1", "10.0.0.1", {"type": "get_question", "index": 1})
            order = list(svc.sessions["c1"].order)
            self.assertEqual(order, original_order)
            svc.stop_exam()
            # 结束后的解析按本轮实际顺序下发
            res = svc.handle("c1", "10.0.0.1", {"type": "get_explanation"})[0][1]
            self.assertEqual(res["type"], "explanation")
            self.assertEqual([it["id"] for it in res["items"]], [qs[i]["id"] for i in order])
            # 同一 IP 结束考试后重连/刷新：即便随机源不同，仍是同一份本轮题序的解析
            svc.client_connected("c2", "10.0.0.1")
            sample.side_effect = lambda pop, k: list(other_order)
            res2 = svc.handle("c2", "10.0.0.1", {"type": "get_explanation", "answers": []})[0][1]
            self.assertEqual(res2["type"], "explanation")
            self.assertEqual([it["id"] for it in res2["items"]], [qs[i]["id"] for i in order])
            # 未参与本轮的新 IP：不会带上一轮任何人的题序
            svc.client_connected("c3", "10.0.0.99")
            res3 = svc.handle("c3", "10.0.0.99", {"type": "get_explanation"})[0][1]
            self.assertEqual(svc.sessions["c3"].order, other_order)
            self.assertNotEqual(svc.sessions["c3"].order, order)
            self.assertEqual(res3["type"], "explanation")
            # 新一轮开始后冻结顺序清空，重新生成
            svc.start_exam(qs, 5)
            self.assertEqual(svc._frozen_orders, {})
            svc.stop_exam()
            # 新一轮里没有开始作答的 IP 不会沿用上一轮冻结的题序
            self.assertEqual(svc._frozen_orders, {})

    def test_before_exam_start_tampered_session_still_rejected(self):
        # 篡改校验与解析权限互不影响：被拒的会话在考试未开始/已结束后都不能拿到解析
        from app.client_builder import client_expected_hash
        qs = [dict(SAMPLE[0], explanation="解析1")]
        svc = ExamService(expected_client_hash=client_expected_hash())
        svc.set_limits(show_explanation=True)
        svc.client_connected("evil", "10.0.0.1")
        bad = svc.handle("evil", "10.0.0.1", {"type": "hello", "client_hash": "0" * 64})[0][1]
        self.assertEqual(bad["code"], "client_tampered")
        svc.start_exam(qs, 5)
        svc.stop_exam()
        res = svc.handle("evil", "10.0.0.1", {"type": "get_explanation"})[0][1]
        self.assertEqual(res["code"], "client_tampered")
        self.assertNotIn("items", res)


class ClientBuilderTests(unittest.TestCase):
    def test_generate_injects_ip_port_and_has_no_external_refs(self):
        with tempfile.TemporaryDirectory() as d:
            target = generate_client("192.168.1.99", 9123, d)
            self.assertTrue(target.is_file())
            html = target.read_text(encoding="utf-8")
            self.assertEqual(read_ws_url(target), "ws://192.168.1.99:9123")
            self.assertNotIn("__WS_URL__", html)
            self.assertNotIn("http://", html.split("<script>")[0])
            self.assertNotIn("https://", html.split("<script>")[0])
            self.assertNotIn("成功连接至服务端", html)
            self.assertIn("考试未开始", html)
            self.assertNotIn('alert("成功连接至服务端")', html)
            self.assertIn("prompt(\"你的名字是？\"", html)
            self.assertIn("测试结束", html)
            self.assertIn("提交答案", html)
            self.assertIn("function submitOnStop()", html)
            self.assertIn("force: true", html)
            self.assertIn("老师已停止考试，已自动交卷", html)
            self.assertIn('if (msg.code === "duplicate_client")', html)
            self.assertIn('var DUPLICATE_TITLE = "检测到重复连接";', html)
            self.assertIn("function showDuplicateOverlay()", html)
            self.assertIn("function showServerNoticeOverlay(", html)
            self.assertIn('case "teacher_force_submit":', html)
            self.assertIn('window.alert("来自服务端的消息:" + (msg.information || ""));', html)
            self.assertIn('type: "get_count"', html)
            self.assertIn('type: "get_question"', html)
            self.assertNotIn("CDN", html.replace("CDN", "", 0))
            self.assertNotIn("<script src", html)
            self.assertNotIn("<link rel=\"stylesheet\"", html)
            # 模板里不含任何题目答案字符串
            for q in SAMPLE:
                self.assertNotIn(q["answer"], html)

    def test_ws_url_must_be_ws(self):
        with self.assertRaises(ValueError):
            build_client_html("__WS_URL__", "http://x")
        with self.assertRaises(ValueError):
            build_client_html("no placeholder", "ws://x")
        self.assertEqual(build_client_html("x = __WS_URL__;", "ws://1.2.3.4:7891"), 'x = "ws://1.2.3.4:7891";')


if __name__ == "__main__":
    unittest.main()
