"""客户端完整性校验测试：规范化哈希、hello 上报哈希、服务端校验失败拒绝并断开、禁用 F12 等快捷键。

运行：set QT_QPA_PLATFORM=offscreen && python -m unittest tests.test_integrity -v
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import socket
import subprocess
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

from PySide6.QtWidgets import QApplication
from websockets.exceptions import ConnectionClosed
from websockets.sync.client import connect

from app.client_builder import (
    build_client_html,
    canonical_client_html,
    client_expected_hash,
    client_template_path,
    generate_client,
)
from app.server_core import CLIENT_TAMPERED, ExamService
from app.ui import MainWindow
from tests.test_qt_e2e import QUESTION_FILE, free_port, hello_payload

NODE = os.environ.get("NODE") or r"D:\node.js\node.exe"


class CanonicalHashTests(unittest.TestCase):
    """去掉服务器地址字段后的哈希：不同 IP/端口/换行生成的客户端哈希相同；任何其它改动都会改变哈希。"""

    def test_template_hash_is_stable_hex(self):
        h = client_expected_hash()
        self.assertEqual(len(h), 64)
        self.assertEqual(h, client_expected_hash())  # 同一模板重复计算结果一致
        self.assertRegex(h, r"^[0-9a-f]{64}$")

    def test_any_ip_and_port_produce_same_hash(self):
        template = client_template_path().read_text(encoding="utf-8")
        hashes = set()
        for url in ("ws://192.168.1.20:7891", "ws://10.0.0.5:9000", "ws://172.16.31.250:65535", "ws://1.2.3.4:1"):
            html = build_client_html(template, url)
            self.assertIn(f'var WS_URL = "{url}";', html)
            hashes.add(hashlib.sha256(canonical_client_html(html).encode("utf-8")).hexdigest())
        self.assertEqual(hashes, {client_expected_hash()})

    def test_generated_files_for_different_servers_hash_identically(self):
        with tempfile.TemporaryDirectory() as d:
            a = generate_client("192.168.1.20", 7891, Path(d) / "a")
            b = generate_client("10.0.0.8", 9000, Path(d) / "b")
            raw_a = a.read_bytes()
            self.assertNotIn(b"\r", raw_a)  # 统一 \n 换行，不做 Windows CRLF 转换
            ha = hashlib.sha256(canonical_client_html(raw_a.decode("utf-8")).encode("utf-8")).hexdigest()
            hb = hashlib.sha256(canonical_client_html(b.read_bytes().decode("utf-8")).encode("utf-8")).hexdigest()
            self.assertEqual(ha, hb)
            self.assertEqual(ha, client_expected_hash())

    def test_canonical_strips_only_server_address(self):
        template = client_template_path().read_text(encoding="utf-8")
        html = build_client_html(template, "ws://192.168.1.20:7891")
        canon = canonical_client_html(html)
        self.assertIn('var WS_URL = ";', canon)
        self.assertNotIn("192.168.1.20", canon)
        self.assertNotIn("ws://192.168.1.20:7891", canon)
        # DOCTYPE 之前的部分不属于 documentElement.outerHTML，规范化后从 <html 开始
        self.assertTrue(canon.startswith("<html"))
        # CRLF 与 LF、末尾空白不影响哈希
        self.assertEqual(canonical_client_html(html.replace("\n", "\r\n") + "\n\n  "), canon)

    def test_any_other_edit_changes_hash(self):
        template = client_template_path().read_text(encoding="utf-8")
        html = build_client_html(template, "ws://192.168.1.20:7891")
        expected = client_expected_hash()
        edits = [
            html.replace("考试未开始", "考试开始"),            # 改中文文案
            html.replace("function connect()", "function connect() "),  # 只加一个空格
            html.replace("</body></html>", "<div>x</div></body></html>"),  # 注入元素
            html + "<!-- tampered -->",
            # 在脚本结束标签之后、</body> 之前注入一个可见元素（最容易漏掉的位置）
            html.replace("</script></body></html>", '</script><div id="cheat">helper</div></body></html>'),
            html.replace('<div class="shell">', '<div class="cheat-banner">cheat</div><div class="shell">'),
            html.replace("--primary: #2563eb;", "--primary: #ff0000;"),
            html.replace('name="qoption"', 'name="qoption" data-x="1"'),
            # 改的是另一处 WS_URL（不是注入的地址）也不行：只去掉第一处地址值后其余差异仍会改变哈希
            html.replace('type: "hello", client_hash: hash', 'type: "hello", client_hash: hash + "0"'),
        ]
        for i, edited in enumerate(edits):
            with self.subTest(edit=i):
                h = hashlib.sha256(canonical_client_html(edited).encode("utf-8")).hexdigest()
                self.assertNotEqual(h, expected)

    def test_canonical_hash_not_affected_by_ws_url_lookalike_in_script(self):
        # 脚本里用字符串拼接标记（"var " + "WS_URL = "），不会先于注入行被匹配到
        template = client_template_path().read_text(encoding="utf-8")
        html = build_client_html(template, "ws://192.168.1.20:7891")
        canon = canonical_client_html(html)
        self.assertIn('var marker = "var " + "WS_URL = ";', canon)
        self.assertIn('\n  var WS_URL = ";', canon)
        self.assertEqual(canon.count('var WS_URL = "'), 1)  # 只有注入行；拼接片段不构成完整标记
        self.assertEqual(html.count('var WS_URL = "'), 1)
        self.assertNotIn("hash-placeholder", canon)


class ClientTemplateScriptTests(unittest.TestCase):
    """模板/生成客户端里的客户端逻辑检查（静态 + Node 校验纯 JS 算法）。"""

    def setUp(self):
        self.template = client_template_path().read_text(encoding="utf-8")
        self.html = build_client_html(self.template, "ws://192.168.1.20:7891")

    def test_script_reports_hash_in_hello_and_handles_rejection(self):
        for needle in (
            'var WS_URL = "ws://192.168.1.20:7891";',
            'ws.send(JSON.stringify({ type: "hello", client_hash: hash }));',
            'function computeClientHash()',
            'subtle.digest("SHA-256"',
            'function sha256Bytes(bytes)',
            'var CLIENT_SOURCE_FOR_HASH = "";',
            'if (!CLIENT_SOURCE_FOR_HASH) CLIENT_SOURCE_FOR_HASH = canonicalClientSource();',
            'document.addEventListener("DOMContentLoaded", bootstrap);',
            'var TAMPER_MESSAGE = "检测到客户端篡改，拒绝连接";',
            'if (msg.code === "client_tampered")',
            'if (state.integrityRejected) return; // 已被判定篡改：不再重连',
            'els.examRetestBtn.classList.add("hide");',
        ):
            self.assertIn(needle, self.html, needle)
        # 计算自身哈希发生在建立连接之前；读取自身源码发生在 DOMContentLoaded（整个文档解析完成、脚本尚未改动 DOM）
        script = self.html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        self.assertIn('var CLIENT_SOURCE_FOR_HASH = "";', script)
        self.assertIn("if (!CLIENT_SOURCE_FOR_HASH) CLIENT_SOURCE_FOR_HASH = canonicalClientSource();", script)
        self.assertIn('if (document.readyState === "loading") {\n    document.addEventListener("DOMContentLoaded", bootstrap);', script)
        self.assertLess(script.index("CLIENT_SOURCE_FOR_HASH = canonicalClientSource();\n    connect();"), script.index("// ---------- 启动 ----------") + 200)
        self.assertLess(script.index("computeClientHash().then(function (hash)"), script.index("openSocket(hash);"))
        # 脚本运行时只注册事件、读取已有元素引用，不修改 DOM；直到 bootstrap 才连接
        tail = script[script.index("// ---------- 启动 ----------"):]
        self.assertNotIn("connect();\n})();", tail.replace("    connect();\n  }", ""))
        # 被判定篡改后不能自动重连
        self.assertIn("if (state.integrityRejected) {\n        // 服务端已判定", script)
        self.assertIn("showTamperOverlay();\n        return;", script)

    def test_devtools_shortcuts_are_intercepted(self):
        script = self.html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        self.assertIn('if (key === "F12" || code === 123) return true;', script)
        self.assertIn('if (lower === "i" || lower === "j" || lower === "c" || lower === "k") return true;', script)
        self.assertIn('window.addEventListener("keydown", function (ev) {', script)
        self.assertIn("ev.preventDefault();\n      ev.stopPropagation();", script)
        self.assertIn('}, true);', script)  # 捕获阶段拦截，先于页面其它处理
        self.assertIn('window.addEventListener("contextmenu", function (ev) {', script)
        # 普通按键不被拦截：isDevToolsShortcut 只对 F12 与 Ctrl+Shift+I/J/C/K 返回 true
        self.assertIn("if (isDevToolsShortcut(ev) || (state.started && !state.finished && isSourceShortcut(ev))) {", script)

    @unittest.skipUnless(Path(NODE).is_file(), "未找到 node")
    def test_pure_js_sha256_fallback_matches_node_crypto(self):
        """把模板里的纯 JS SHA-256 回退实现抽出来，用 Node 对多种输入与 Node 内置 crypto 的结果比对。"""
        m = re.search(r"(  var SHA256_K = \[.*?\n  \];\n\n  // 纯 JS 的 SHA-256.*?\n  function sha256Bytes\(bytes\) \{.*?\n    return out;\n  \})", self.template, re.S)
        self.assertIsNotNone(m, "未找到纯 JS SHA-256 实现")
        extract = m.group(1)
        # 用模板原文（而非已注入地址的 html）抽取，保证与页面内运行的函数一致
        m2 = re.search(r"(  function bytesToHex\(bytes\) \{.*?\n  \}\n\n  function utf8Bytes\(text\) \{.*?\n    return new Uint8Array\(out\);\n  \})", self.template, re.S)
        self.assertIsNotNone(m2, "未找到 bytesToHex/utf8Bytes")
        js = "global.window = {};\n" + m2.group(1) + "\n" + extract + r"""
const crypto = require("crypto");
const samples = ["", "abc", "hello world", "检测到客户端篡改，拒绝连接", "a".repeat(55), "a".repeat(56), "a".repeat(64), "a".repeat(1000), "<!DOCTYPE html>\r\n<script>var WS_URL = \"ws://1.2.3.4:7891\";</script>"];
let bad = 0;
for (const s of samples) {
  const want = crypto.createHash("sha256").update(Buffer.from(s, "utf8")).digest("hex");
  const got = bytesToHex(sha256Bytes(utf8Bytes(s)));
  if (got !== want) { bad++; console.error("MISMATCH len", s.length, got, want); }
}
// 跨 64 字节块边界：长度 55/56/64/119/120/128
for (const n of [55, 56, 57, 63, 64, 65, 119, 120, 127, 128, 129]) {
  const s = "x".repeat(n);
  const want = crypto.createHash("sha256").update(s).digest("hex");
  if (bytesToHex(sha256Bytes(utf8Bytes(s))) !== want) { bad++; console.error("MISMATCH len", n); }
}
if (bad === 0) console.log("SHA256_FALLBACK_OK");
"""
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "sha_probe.js"
            f.write_text(js, encoding="utf-8")
            proc = subprocess.run([NODE, str(f)], capture_output=True, text=True, timeout=30, encoding="utf-8", errors="replace")
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("SHA256_FALLBACK_OK", proc.stdout)
        self.assertEqual(proc.stderr.strip(), "")


class ServerHashVerificationTests(unittest.TestCase):
    """ExamService 层：期望哈希、hello 校验、拒绝后的行为。"""

    def setUp(self):
        self.expected = client_expected_hash()
        self.svc = ExamService(expected_client_hash=self.expected)
        self.svc.start_exam([{"id": 1, "question": "q", "options": ["a", "b"], "answer": "a", "explanation": ""}], 5)
        self.svc.client_connected("c1", "10.0.0.5")

    def test_correct_hash_gets_handshake(self):
        out = self.svc.handle("c1", "10.0.0.5", {"type": "hello", "client_hash": self.expected})
        self.assertEqual(out[0][1]["type"], "handshake")
        self.assertTrue(self.svc.sessions["c1"].verified)
        self.assertFalse(self.svc.sessions["c1"].tampered)
        # 校验通过后可正常作答
        self.assertEqual(self.svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三"})[0][1]["type"], "name_ack")
        self.assertEqual(self.svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})[0][1]["type"], "question")

    def test_hash_is_case_and_whitespace_tolerant(self):
        for variant in (self.expected.upper(), "  " + self.expected + "\n"):
            svc = ExamService(expected_client_hash=self.expected)
            svc.client_connected("c1", "1.1.1.1")
            self.assertEqual(svc.handle("c1", "1.1.1.1", {"type": "hello", "client_hash": variant})[0][1]["type"], "handshake")

    def test_wrong_or_missing_hash_is_rejected_with_exact_message(self):
        bad_values = [
            {"type": "hello"},                                            # 缺哈希
            {"type": "hello", "client_hash": None},
            {"type": "hello", "client_hash": ""},
            {"type": "hello", "client_hash": 123},
            {"type": "hello", "client_hash": "0" * 64},                   # 错误哈希
            {"type": "hello", "client_hash": self.expected[:-1]},         # 少一位
            {"type": "hello", "client_hash": self.expected + "0"},
            {"type": "hello", "client_hash": "z" * 64},
            {"type": "hello", "client_hash": ["x"]},
        ]
        for msg in bad_values:
            with self.subTest(msg=msg):
                svc = ExamService(expected_client_hash=self.expected)
                svc.start_exam([{"id": 1, "question": "q", "options": ["a", "b"], "answer": "a"}], 5)
                svc.client_connected("c1", "10.0.0.5")
                out = svc.handle("c1", "10.0.0.5", msg)
                self.assertEqual(out, [("c1", {"type": "error", "message": "检测到客户端篡改，拒绝连接", "code": "client_tampered"})])
                s = svc.sessions["c1"]
                self.assertTrue(s.tampered)
                self.assertFalse(s.verified)
                self.assertFalse(s.finished)
                self.assertIsNone(s.started_at)
                self.assertEqual(svc.ip_attempts, {})

    def test_tampered_client_cannot_do_anything_after_rejection(self):
        self.svc.handle("c1", "10.0.0.5", {"type": "hello", "client_hash": "bad"})
        for msg in (
            {"type": "hello", "client_hash": self.expected},   # 被拒后补发正确哈希也不行
            {"type": "get_count"},
            {"type": "get_question", "index": 1},
            {"type": "set_name", "name": "张三"},
            {"type": "set_name", "name": "张三", "new_attempt": True},
            {"type": "submit", "answers": [{"id": 1, "answer": "a"}]},
            {"type": "retest"},
            {"type": "get_limits"},
            {"type": "get_explanation"},
        ):
            with self.subTest(msg=msg):
                out = self.svc.handle("c1", "10.0.0.5", msg)
                self.assertEqual(out[0][1].get("code"), "client_tampered", out)
                self.assertEqual(out[0][1]["message"], CLIENT_TAMPERED)
        s = self.svc.sessions["c1"]
        self.assertTrue(s.tampered)
        self.assertFalse(s.finished)
        self.assertEqual(s.score, 0)
        self.assertEqual(self.svc.ip_attempts, {})  # 没有开始计时/计次

    def test_skipping_hello_is_rejected(self):
        # 不先发 hello 直接发业务请求（绕过客户端脚本）：同样拒绝
        out = self.svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})
        self.assertEqual(out[0][1], {"type": "error", "message": CLIENT_TAMPERED, "code": "client_tampered"})
        self.assertTrue(self.svc.sessions["c1"].tampered)

    # ---------- 回归：被拒的篡改客户端不能消耗/转嫁测试次数 ----------

    def _limit_one_service(self) -> tuple[ExamService, str, str]:
        ip = "10.0.0.5"
        svc = ExamService(expected_client_hash=self.expected)
        svc.set_limits(max_attempts_per_ip=1)
        svc.start_exam([{"id": 1, "question": "q", "options": ["a", "b"], "answer": "a", "explanation": ""}], 5)
        return svc, ip, self.expected

    def test_tampered_client_first_does_not_consume_the_only_attempt(self):
        svc, ip, good = self._limit_one_service()
        svc.client_connected("bad", ip)
        out = svc.handle("bad", ip, {"type": "hello", "client_hash": "0" * 64})
        self.assertEqual(out[0][1]["code"], "client_tampered")
        bad = svc.sessions["bad"]
        self.assertTrue(bad.tampered)
        self.assertFalse(bad.attempt_counted)
        self.assertIsNone(bad.started_at)
        self.assertEqual(svc.ip_attempts, {})
        self.assertEqual(svc.remaining_attempts(ip), 1)
        svc.client_disconnected("bad")

        svc.client_connected("good", ip)
        hs = svc.handle("good", ip, {"type": "hello", "client_hash": good})[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertEqual((hs["used_attempts"], hs["remaining_attempts"]), (0, 1))
        ack = svc.handle("good", ip, {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]
        self.assertEqual(ack["type"], "name_ack")
        self.assertEqual((ack["used_attempts"], ack["remaining_attempts"]), (1, 0))
        self.assertEqual(svc.ip_attempts, {ip: 1})
        self.assertTrue(svc.sessions["good"].attempt_counted)

    def test_tampered_session_does_not_keep_or_pass_on_inherited_attempt_state(self):
        svc, ip, good = self._limit_one_service()
        # 1) 原版客户端已开始答题，用掉唯一一次（max_attempts_per_ip = 1）
        svc.client_connected("legit", ip)
        self.assertEqual(svc.handle("legit", ip, {"type": "hello", "client_hash": good})[0][1]["type"], "handshake")
        self.assertEqual(svc.handle("legit", ip, {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]["type"], "name_ack")
        self.assertEqual(svc.handle("legit", ip, {"type": "get_question", "index": 1})[0][1]["type"], "question")
        legit = svc.sessions["legit"]
        self.assertTrue(legit.attempt_counted)
        self.assertIsNotNone(legit.started_at)

        # 2) 原版客户端断开（关闭页面）后，篡改客户端从同一 IP 连入：
        #    连接层会把未交卷会话的进度继承给新会话（含 attempt_counted / started_at）
        svc.client_disconnected("legit")
        svc.client_connected("evil", ip)
        evil = svc.sessions["evil"]
        self.assertTrue(evil.attempt_counted)   # 继承自 legit
        self.assertIsNotNone(evil.started_at)
        self.assertEqual(evil.current_index, 1)

        # 3) 哈希不对被拒：继承来的计次/进度必须全部清掉，且不影响合法会话与全局次数
        out = svc.handle("evil", ip, {"type": "hello", "client_hash": "bad"})[0][1]
        self.assertEqual(out["code"], "client_tampered")
        self.assertTrue(evil.tampered)
        self.assertFalse(evil.verified)
        self.assertFalse(evil.attempt_counted)
        self.assertIsNone(evil.started_at)
        self.assertFalse(evil.finished)
        self.assertEqual((evil.current_index, evil.score, evil.answered), (0, 0, 0))
        self.assertEqual((evil.order, evil.answers), ([], {}))
        self.assertEqual(svc.ip_attempts, {ip: 1})   # 仍只是合法会话用掉的那一次
        self.assertTrue(legit.attempt_counted)
        self.assertEqual(legit.current_index, 1)
        svc.client_disconnected("evil")

        # 4) 原版客户端重新连接（等同于重新打开客户端）。为单独检验“篡改会话是否转嫁计次”，
        #    先让原本那场已用掉次数的合法测试结束（例如超时），这样重连时唯一可能继承的旧会话就是被拒的篡改会话。
        legit.finished = True
        legit.timed_out = True
        svc.client_connected("retry", ip)
        retry = svc.sessions["retry"]
        self.assertFalse(retry.tampered)
        self.assertFalse(retry.attempt_counted)
        self.assertIsNone(retry.started_at)
        self.assertEqual((retry.current_index, retry.score), (0, 0))
        hs = svc.handle("retry", ip, {"type": "hello", "client_hash": good})[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertEqual((hs["used_attempts"], hs["remaining_attempts"]), (1, 0))
        # 次数确实已被合法会话用完：必须正常返回重试上限错误，而不是因继承 attempt_counted=True 被当成“已计次”放行
        err = svc.handle("retry", ip, {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]
        self.assertEqual(err["type"], "error")
        self.assertEqual(err["code"], "retest_limit")
        self.assertFalse(retry.attempt_counted)
        self.assertEqual(svc.ip_attempts, {ip: 1})   # 没有任何路径额外增加次数

    def test_tampered_session_inheriting_finished_state_is_cleaned_too(self):
        svc, ip, good = self._limit_one_service()
        svc.client_connected("old", ip)
        svc.handle("old", ip, {"type": "hello", "client_hash": good})
        svc.handle("old", ip, {"type": "set_name", "name": "张三", "new_attempt": True})
        svc.client_disconnected("old")   # 未交卷断开，新连接会继承进度
        svc.client_connected("evil", ip)
        evil = svc.sessions["evil"]
        self.assertTrue(evil.attempt_counted)
        svc.handle("evil", ip, {"type": "hello", "client_hash": "x" * 64})
        self.assertTrue(evil.tampered)
        self.assertFalse(evil.attempt_counted)
        self.assertIsNone(evil.started_at)
        self.assertFalse(evil.finished)
        # 被拒后继续发业务请求：一律拒绝，且不会计次
        for msg in ({"type": "get_count"}, {"type": "set_name", "name": "李四", "new_attempt": True}, {"type": "retest"}):
            res = svc.handle("evil", ip, msg)[0][1]
            self.assertEqual(res.get("code"), "client_tampered")
        self.assertEqual(svc.ip_attempts, {ip: 1})

    def test_expected_hash_none_disables_check_for_plain_unit_tests(self):
        svc = ExamService()
        svc.client_connected("c1", "1.1.1.1")
        self.assertEqual(svc.handle("c1", "1.1.1.1", {"type": "hello"})[0][1]["type"], "handshake")

    def test_expected_hash_from_main_window(self):
        with tempfile.TemporaryDirectory() as d:
            cfg = Path(d) / "config.json"
            cfg.write_text(json.dumps({"lan_ip": "127.0.0.1", "port": 7891, "files": [], "active_file": "", "initialized": True}), encoding="utf-8")
            win = MainWindow(config_path=cfg, auto_start=False)
            try:
                self.assertEqual(win.service.expected_client_hash, client_expected_hash())
            finally:
                win.bridge.stop()
                win.close()
                win.deleteLater()


class RealWebSocketIntegrityTests(unittest.TestCase):
    """真实 Qt WebSocket 服务端 + 真实客户端：哈希错误/缺失 → 收到提示后连接被断开；哈希正确 → 正常握手。"""

    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([sys.argv[0]])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.port = free_port()
        self.cfg_path = Path(self.tmp.name) / "config.json"
        self.cfg_path.write_text(json.dumps({
            "lan_ip": "127.0.0.1", "port": self.port, "points_per_question": 5,
            "files": [str(QUESTION_FILE.resolve())], "active_file": str(QUESTION_FILE.resolve()), "initialized": True,
        }, ensure_ascii=False), encoding="utf-8")
        self.win = MainWindow(config_path=self.cfg_path, auto_start=False)
        self.win.port_spin.setValue(self.port)
        self.assertTrue(self.win.start_server(initial_error_ok=True))
        self.win.btn_exam.click()
        self.assertTrue(self.win.service.state.running)

    def tearDown(self):
        self.win.bridge.stop()
        self.win.close()
        self.win.deleteLater()
        self.qt.processEvents()
        self.tmp.cleanup()

    def _pump(self, seconds: float):
        end = time.time() + seconds
        while time.time() < end:
            self.qt.processEvents()
            time.sleep(0.01)

    def _run_worker(self, fn, timeout: float = 15):
        """客户端逻辑放后台线程，主线程持续处理 Qt 事件（WebSocket 服务端运行在 Qt 主线程）。"""
        errors: list[BaseException] = []
        done = threading.Event()

        def worker():
            try:
                fn()
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                done.set()

        t = threading.Thread(target=worker, daemon=True)
        t.start()
        deadline = time.time() + timeout
        while not done.is_set() and time.time() < deadline:
            self.qt.processEvents()
            time.sleep(0.005)
        t.join(0.5)
        self.assertTrue(done.is_set(), "真实 WebSocket 校验测试超时")
        if errors:
            raise errors[0]
        self._pump(0.35)  # 让断开事件在 Qt 中完成处理

    def _assert_rejected(self, ws):
        msg = json.loads(ws.recv(timeout=5))
        self.assertEqual(msg, {"type": "error", "message": "检测到客户端篡改，拒绝连接", "code": "client_tampered"})
        with self.assertRaises(ConnectionClosed) as ctx:
            ws.recv(timeout=5)
        self.assertEqual(ctx.exception.rcvd.code if ctx.exception.rcvd else None, 1008)
        return msg

    def test_tampered_hash_receives_message_then_disconnected(self):
        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                ws.send(json.dumps({"type": "hello", "client_hash": "f" * 64}))
                self._assert_rejected(ws)
        self._run_worker(client)
        self.assertIn("检测到客户端篡改，拒绝连接", self.win.statusBar().currentMessage())
        self.assertIn("已断开", self.win.statusBar().currentMessage())
        s = list(self.win.service.sessions.values())[0]
        self.assertTrue(s.tampered)
        self.assertFalse(s.connected)  # 服务端确实断开了连接
        self.assertEqual(self.win.service.ip_attempts, {})
        # 列表里可见被拒绝的会话
        rows = [self.win.table.item(r, c).text() for r in range(self.win.table.rowCount()) for c in range(5)]
        self.assertIn("已拒绝（篡改）", rows)

    def test_missing_hash_rejected(self):
        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                ws.send(json.dumps({"type": "hello"}))
                self._assert_rejected(ws)
        self._run_worker(client)
        self.assertEqual(len(self.win.service.sessions), 1)
        self.assertFalse(list(self.win.service.sessions.values())[0].connected)

    def test_direct_request_without_hello_rejected_and_disconnected(self):
        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                ws.send(json.dumps({"type": "get_question", "index": 1}))
                self._assert_rejected(ws)
        self._run_worker(client)
        self.assertFalse(list(self.win.service.sessions.values())[0].connected)

    def test_correct_hash_handshakes_and_can_take_exam(self):
        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                ws.send(json.dumps(hello_payload()))
                hs = json.loads(ws.recv(timeout=5))
                assert hs["type"] == "handshake", hs
                ws.send(json.dumps({"type": "set_name", "name": "张三"}))
                assert json.loads(ws.recv(timeout=5))["type"] == "name_ack"
                ws.send(json.dumps({"type": "get_question", "index": 1}))
                q = json.loads(ws.recv(timeout=5))
                assert q["type"] == "question", q
                answers = [{"id": x["id"], "answer": x["options"][0]} for x in self.win._questions]
                ws.send(json.dumps({"type": "submit", "answers": answers}))
                assert json.loads(ws.recv(timeout=5))["type"] == "result"
        self._run_worker(client)
        self.assertFalse(any(s.tampered for s in self.win.service.sessions.values()))

    def test_tampered_client_first_does_not_use_the_only_attempt_of_ip(self):
        """回归：先把 同一 IP 最多测试次数 设为 1，篡改客户端连接被拒后，原版客户端仍可握手并开始测试。"""
        self.win.max_attempts_spin.setValue(1)   # 立即保存并同步到服务；setUp 中已点击开始考试
        self.assertEqual(self.win.service.state.max_attempts_per_ip, 1)

        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as bad:
                bad.send(json.dumps({"type": "hello", "client_hash": "f" * 64}))
                self._assert_rejected(bad)
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as good:
                good.send(json.dumps(hello_payload()))
                hs = json.loads(good.recv(timeout=5))
                assert hs["type"] == "handshake", hs
                assert (hs["used_attempts"], hs["remaining_attempts"]) == (0, 1), hs
                good.send(json.dumps({"type": "set_name", "name": "张三", "new_attempt": True}))
                ack = json.loads(good.recv(timeout=5))
                assert ack["type"] == "name_ack", ack
                assert (ack["used_attempts"], ack["remaining_attempts"]) == (1, 0), ack

        self._run_worker(client)
        self.assertEqual(self.win.service.ip_attempts, {"127.0.0.1": 1})
        # 唯一一行有效记录属于原版客户端；被拒的篡改会话没有占用次数
        self.assertIn("张三", [self.win.table.item(r, 0).text() for r in range(self.win.table.rowCount())])

    def test_tampered_client_during_answering_does_not_break_or_take_over_attempt(self):
        """回归：原版客户端答题中，篡改客户端从同 IP 连入被拒后，原版连接仍保持已认证/已计次状态。"""
        self.win.max_attempts_spin.setValue(1)

        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as good:
                good.send(json.dumps(hello_payload()))
                assert json.loads(good.recv(timeout=5))["type"] == "handshake"
                good.send(json.dumps({"type": "set_name", "name": "张三", "new_attempt": True}))
                ack = json.loads(good.recv(timeout=5))
                assert ack["type"] == "name_ack" and ack["remaining_attempts"] == 0, ack
                with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as bad:
                    bad.send(json.dumps({"type": "hello", "client_hash": "bad"}))
                    self._assert_rejected(bad)
                # 原版连接不受影响
                good.send(json.dumps({"type": "get_question", "index": 1}))
                q = json.loads(good.recv(timeout=5))
                assert q["type"] == "question", q

        self._run_worker(client)
        sessions = self.win.service.sessions
        self.assertEqual(self.win.service.ip_attempts, {"127.0.0.1": 1})
        evil = [s for s in sessions.values() if s.tampered]
        self.assertEqual(len(evil), 1)
        self.assertFalse(evil[0].attempt_counted)   # 没有继承/保留计次
        good = [s for s in sessions.values() if s.verified and not s.tampered]
        self.assertEqual(len(good), 1)
        self.assertTrue(good[0].attempt_counted)
        self.assertIsNotNone(good[0].started_at)

    def test_rejected_connection_does_not_block_other_clients(self):
        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as bad:
                bad.send(json.dumps({"type": "hello", "client_hash": "bad"}))
                self._assert_rejected(bad)
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as good:
                good.send(json.dumps(hello_payload()))
                hs = json.loads(good.recv(timeout=5))
                assert hs["type"] == "handshake", hs
                # 伪造的 127.0.0.1 记录不能顶替正常客户端：仍可开始考试
                good.send(json.dumps({"type": "set_name", "name": "张三"}))
                assert json.loads(good.recv(timeout=5))["type"] == "name_ack"
        self._run_worker(client)
        self.assertFalse(any(s.tampered and s.connected for s in self.win.service.sessions.values()))


if __name__ == "__main__":
    unittest.main()
