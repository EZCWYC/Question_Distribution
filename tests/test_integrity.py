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
    make_expected_hash_provider,
)
from app.server_core import (
    CLIENT_TAMPERED,
    CLIENT_TAMPERED_CODE,
    DUPLICATE_CLIENT,
    DUPLICATE_CLIENT_CODE,
    IP_TAMPER_BANNED,
    IP_TAMPER_BANNED_CODE,
    IP_TAMPER_BANNED_DETAIL,
    ExamService,
)
from app.ui import MainWindow
from tests.test_qt_e2e import QUESTION_FILE, free_port, hello_payload

NODE = os.environ.get("NODE") or r"D:\node.js\node.exe"


class CanonicalHashTests(unittest.TestCase):
    """包含服务器地址字段（IP/端口）的哈希：不同地址/端口生成不同哈希；同地址同模板稳定；任何改动都会改变哈希。"""

    def test_template_hash_is_stable_hex(self):
        h = client_expected_hash()
        self.assertEqual(len(h), 64)
        self.assertEqual(h, client_expected_hash())  # 同一模板重复计算结果一致
        self.assertRegex(h, r"^[0-9a-f]{64}$")

    def test_any_ip_and_port_produce_different_hash(self):
        template = client_template_path().read_text(encoding="utf-8")
        hashes: dict[str, str] = {}
        for url in ("ws://192.168.1.20:7891", "ws://10.0.0.5:9000", "ws://172.16.31.250:65535", "ws://1.2.3.4:1"):
            html = build_client_html(template, url)
            self.assertIn(f'var WS_URL = "{url}";', html)
            h = hashlib.sha256(canonical_client_html(html).encode("utf-8")).hexdigest()
            hashes[url] = h
            self.assertEqual(h, client_expected_hash(url))   # 服务端按同一 IP/端口字段现算的哈希
        self.assertEqual(len(set(hashes.values())), 4)       # IP/端口字段参与哈希：各地址哈希不同
        self.assertNotIn(client_expected_hash(), hashes.values())

    def test_generated_files_for_different_servers_hash_differently(self):
        with tempfile.TemporaryDirectory() as d:
            a = generate_client("192.168.1.20", 7891, Path(d) / "a")
            b = generate_client("10.0.0.8", 9000, Path(d) / "b")
            raw_a = a.read_bytes()
            self.assertNotIn(b"\r", raw_a)  # 统一 \n 换行，不做 Windows CRLF 转换
            ha = hashlib.sha256(canonical_client_html(raw_a.decode("utf-8")).encode("utf-8")).hexdigest()
            hb = hashlib.sha256(canonical_client_html(b.read_bytes().decode("utf-8")).encode("utf-8")).hexdigest()
            self.assertNotEqual(ha, hb)
            self.assertEqual(ha, client_expected_hash("ws://192.168.1.20:7891"))
            self.assertEqual(hb, client_expected_hash("ws://10.0.0.8:9000"))

    def test_canonical_keeps_server_address_and_normalizes(self):
        template = client_template_path().read_text(encoding="utf-8")
        html = build_client_html(template, "ws://192.168.1.20:7891")
        canon = canonical_client_html(html)
        self.assertIn('var WS_URL = "ws://192.168.1.20:7891";', canon)
        self.assertIn("192.168.1.20", canon)
        self.assertIn("ws://192.168.1.20:7891", canon)
        # DOCTYPE 之前的部分不属于 documentElement.outerHTML，规范化后从 <html 开始
        self.assertTrue(canon.startswith("<html"))
        # CRLF 与 LF、末尾空白不影响哈希
        self.assertEqual(canonical_client_html(html.replace("\n", "\r\n") + "\n\n  "), canon)

    def test_any_other_edit_changes_hash(self):
        template = client_template_path().read_text(encoding="utf-8")
        html = build_client_html(template, "ws://192.168.1.20:7891")
        expected = client_expected_hash("ws://192.168.1.20:7891")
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
            # 改了注入的 IP 字段：地址字段参与哈希，改 IP 也会改变哈希
            html.replace("ws://192.168.1.20:7891", "ws://192.168.1.21:7891"),
            # 改了 hello 脚本内容也会改变哈希
            html.replace(
                'type: "hello", name: state.name || state.serverName, client_hash: hash, ws_url: WS_URL',
                'type: "hello", name: state.name || state.serverName, client_hash: hash + "0", ws_url: WS_URL',
            ),
        ]
        for i, edited in enumerate(edits):
            with self.subTest(edit=i):
                h = hashlib.sha256(canonical_client_html(edited).encode("utf-8")).hexdigest()
                self.assertNotEqual(h, expected)

    def test_canonical_hash_includes_ws_url_field(self):
        # 规范化不再去掉/改写 WS_URL；完整保留注入的服务器地址字段
        template = client_template_path().read_text(encoding="utf-8")
        html = build_client_html(template, "ws://192.168.1.20:7891")
        canon = canonical_client_html(html)
        self.assertIn('\n  var WS_URL = "ws://192.168.1.20:7891";', canon)
        self.assertEqual(canon.count('var WS_URL = "'), 1)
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
            'ws.send(JSON.stringify({ type: "hello", name: state.name || state.serverName, client_hash: hash, ws_url: WS_URL }));',
            'function computeClientHash()',
            'subtle.digest("SHA-256"',
            'function sha256Bytes(bytes)',
            'var CLIENT_SOURCE_FOR_HASH = "";',
            'if (!CLIENT_SOURCE_FOR_HASH) CLIENT_SOURCE_FOR_HASH = canonicalClientSource();',
            'document.addEventListener("DOMContentLoaded", bootstrap);',
            'var TAMPER_MESSAGE = "检测到客户端篡改，拒绝连接";',
            'var BANNED_MESSAGE = "此ip因篡改客户端被封禁";',
            'var BANNED_DETAIL = "请联系老师";',
            'if (msg.code === "client_tampered")',
            'if (msg.code === "ip_tamper_banned")',
            'function showBanOverlay()',
            'id="examReconnectBtn"',
            'els.examReconnectBtn.textContent = "重新连接";',
            'els.examReconnectBtn.addEventListener("click", function () {',
            'state.integrityRejected = false;',
            'els.examTitle.textContent = BANNED_MESSAGE;',
            'els.examDetail.textContent = BANNED_DETAIL;',
            'setConn("offline", BANNED_MESSAGE);',
            'if (state.integrityRejected || state.duplicateRejected || state.serverBanned) return; // 已被判定篡改/封禁/重复连接：不再重连',
            'els.examRetestBtn.classList.add("hide");',
            'els.examRetestHint.classList.add("hide");',
            'els.examRetestHint.textContent = "";',
            'ws.send(JSON.stringify({ type: "get_name" }));',
            'case "name_known":',
            'case "name_required":',
            'function sendHello(ws)',
            'var entered = askName();',
        ):
            self.assertIn(needle, self.html, needle)
        # 计算自身哈希发生在建立连接之前；读取自身源码发生在 DOMContentLoaded（整个文档解析完成、脚本尚未改动 DOM）
        script = self.html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        self.assertIn('var CLIENT_SOURCE_FOR_HASH = "";', script)
        self.assertIn("if (!CLIENT_SOURCE_FOR_HASH) CLIENT_SOURCE_FOR_HASH = canonicalClientSource();", script)
        self.assertIn('if (document.readyState === "loading") {\n    document.addEventListener("DOMContentLoaded", bootstrap);', script)
        self.assertLess(script.index("CLIENT_SOURCE_FOR_HASH = canonicalClientSource();\n    connect();"), script.index("// ---------- 启动 ----------") + 200)
        self.assertLess(script.index("computeClientHash().then(function (hash)"), script.index("openSocket(hash, false);"))
        # 打开页面先连接并发送 get_name 探测该 IP 本轮是否已有姓名：没有记录才弹姓名输入框，
        # 输入完成前不上报姓名与哈希；有记录（同一 IP 重启客户端）直接沿用、不弹输入框。
        self.assertIn('ws.send(JSON.stringify({ type: "get_name" }));', script)
        connect_body = script[script.index("function connect() {"):script.index("function sendHello(ws) {")]
        self.assertNotIn("everHandshaken", script)
        self.assertIn('openSocket("", true);', connect_body)   # 未知姓名：先探测，不直接弹输入框、不上报哈希
        self.assertNotIn("askName()", connect_body)
        # 服务端记得该 IP 的姓名：直接沿用，不弹姓名输入框
        known_body = script[script.index('case "name_known":'):script.index('case "name_required":')]
        self.assertNotIn("askName()", known_body)
        self.assertIn("sendHello(state.ws);", known_body)
        # 服务端没有记录：先弹姓名输入框，考生输入完成后才计算哈希并上报 hello
        required_body = script[script.index('case "name_required":'):script.index('case "handshake":')]
        self.assertLess(required_body.index("var entered = askName();"), required_body.index("sendHello(state.ws);"))
        self.assertIn("if (entered === null) {", required_body)
        cancel_block = required_body[required_body.index("if (entered === null) {"):required_body.index("state.name = entered;")]
        self.assertIn("probeWs.close();", cancel_block)
        self.assertNotIn("computeClientHash", cancel_block)
        self.assertNotIn("sendHello", cancel_block)
        # 握手成功分支不再弹姓名输入框
        handshake_body = script[script.index('case "handshake":'):script.index('case "question_count":')]
        self.assertNotIn("askName()", handshake_body)
        # 脚本运行时只注册事件、读取已有元素引用，不修改 DOM；直到 bootstrap 才连接
        tail = script[script.index("// ---------- 启动 ----------"):]
        self.assertNotIn("connect();\n})();", tail.replace("    connect();\n  }", ""))
        # 被判定篡改后不能自动重连
        self.assertIn("if (state.integrityRejected) {\n        // 服务端已判定", script)
        self.assertIn(
            'showBanOverlay();\n        } else {\n          setConn("offline", TAMPER_MESSAGE);\n'
            '          showTamperOverlay();\n        }\n        return;',
            script,
        )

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

    def test_hash_now_includes_ws_url_and_hello_reports_it(self):
        script = self.html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        # canonicalClientSource 不再剥离 WS_URL 地址值；完整 HTML 包含 IP/端口字段参与哈希
        start = script.index("function canonicalClientSource() {")
        end = script.index("function bytesToHex(bytes) {")
        body = script[start:end]
        self.assertNotIn("WS_URL", body)
        self.assertNotIn("html.indexOf(marker)", body)
        self.assertIn("document.documentElement.outerHTML", body)
        # 两处 hello 都携带 ws_url: WS_URL，供服务端按该 IP/端口字段现算期望哈希
        self.assertEqual(script.count("ws_url: WS_URL"), 2)
        self.assertEqual(
            script.count('ws.send(JSON.stringify({ type: "hello", name: state.name || state.serverName, client_hash: hash, ws_url: WS_URL }));'),
            2,
        )

    def test_screenshot_guard_client_code_and_server_controlled_state(self):
        script = self.html.split("<script>", 1)[1].rsplit("</script>", 1)[0]
        html_only = ("body.anti-screenshot",)
        for needle in (
            "body.anti-screenshot",
            "preventScreenshot: false", "function isScreenshotShortcut(ev)",
            "function applyScreenshotGuard()", "function triggerScreenshotGuard(reason)",
            "window.__qdPreventScreenshot = on;",
            'key === "printscreen"', "ev.keyCode === 44", "Win+Shift+", "Ctrl+Shift+",
            'type: "screenshot_attempt"', 'navigator.clipboard.writeText("")',
            'document.addEventListener("copy"',
            'document.addEventListener("cut"', 'document.body.classList.toggle("anti-screenshot", on)',
            "if (typeof msg.prevent_screenshot === \"boolean\")",
            "state.preventScreenshot = msg.prevent_screenshot;",
        ):
            self.assertIn(needle, self.html if needle in html_only else script, needle)
        # 遮罩已移除：不显示全屏遮罩、不监听失焦/可见性来盖住界面（桌面客户端由 WDA 在捕获层排除窗口）
        for gone in ("screenShield", "screen-shield", "showScreenShield", "hideScreenShield",
                     'window.addEventListener("blur"', 'document.addEventListener("visibilitychange"'):
            self.assertNotIn(gone, self.html, gone)
        # 防截屏快捷键拦截在 keydown 捕获阶段，且只在服务端开关开启时生效
        self.assertIn("if (state.preventScreenshot) {\n      var shot = isScreenshotShortcut(ev);", script)
        self.assertIn("if (shot) {\n        ev.preventDefault();", script)
        self.assertIn("triggerScreenshotGuard(shot);", script)
        # 关闭时移除防截屏类
        self.assertIn("state.preventScreenshot = msg.prevent_screenshot;\n      applyScreenshotGuard();", script)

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

    def test_dynamic_provider_hashes_ip_field_from_reported_ws_url(self):
        """新逻辑：不去掉 IP 字段；服务端按 hello 上报的 ws_url 用模板现算哈希并比对。"""
        provider = make_expected_hash_provider()
        url = "ws://192.168.1.20:7891"
        good = client_expected_hash(url)
        self.assertEqual(provider(url), good)
        svc = ExamService(expected_hash_provider=provider)
        svc.client_connected("c1", "10.0.0.5")
        hs = svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三", "client_hash": good, "ws_url": url})[0][1]
        self.assertEqual((hs["type"], hs["name"]), ("handshake", "张三"))
        self.assertTrue(svc.sessions["c1"].verified)
        self.assertFalse(svc.sessions["c1"].tampered)

    def test_dynamic_provider_rejects_wrong_ip_field_hash_or_invalid_ws_url(self):
        provider = make_expected_hash_provider()
        url = "ws://192.168.1.20:7891"
        other_url = "ws://192.168.1.21:7891"
        other_port = "ws://192.168.1.20:7892"
        good = client_expected_hash(url)
        self.assertNotEqual(good, client_expected_hash(other_url))
        self.assertNotEqual(good, client_expected_hash(other_port))
        cases = [
            # IP 字段（ws_url）与哈希不是同一地址现算出来的：拒绝
            {"type": "hello", "client_hash": client_expected_hash(other_url), "ws_url": url},
            {"type": "hello", "client_hash": good, "ws_url": other_url},
            {"type": "hello", "client_hash": client_expected_hash(other_port), "ws_url": url},
            # 非法 ws_url 类型/协议
            {"type": "hello", "client_hash": good, "ws_url": 123},
            {"type": "hello", "client_hash": good, "ws_url": "http://192.168.1.20:7891"},
            {"type": "hello", "client_hash": good, "ws_url": ["ws://192.168.1.20:7891"]},
            # 缺哈希
            {"type": "hello", "ws_url": url},
        ]
        for msg in cases:
            with self.subTest(msg=msg):
                svc = ExamService(expected_hash_provider=provider)
                svc.client_connected("c1", "10.0.0.5")
                out = svc.handle("c1", "10.0.0.5", msg)
                self.assertEqual(out[0][1].get("code"), "client_tampered")
                self.assertTrue(svc.sessions["c1"].tampered)
                self.assertFalse(svc.sessions["c1"].verified)

    def test_dynamic_provider_accepts_template_hash_when_ws_url_missing(self):
        """兼容不发 ws_url 的旧测试载荷：按默认地址现算哈希（真实客户端总会发送 ws_url）。"""
        svc = ExamService(expected_hash_provider=make_expected_hash_provider())
        svc.client_connected("c1", "10.0.0.5")
        hs = svc.handle("c1", "10.0.0.5", {"type": "hello", "client_hash": client_expected_hash()})[0][1]
        self.assertEqual(hs["type"], "handshake")
        # 即使没有 ws_url，用别的地址哈希也过不了
        svc.client_connected("c2", "10.0.0.6")
        bad = svc.handle("c2", "10.0.0.6", {
            "type": "hello", "client_hash": client_expected_hash("ws://192.168.1.20:7891"),
        })[0][1]
        self.assertEqual(bad.get("code"), "client_tampered")

    def test_dynamic_provider_disabled_verify_marks_verified_only_on_match(self):
        svc = ExamService(expected_hash_provider=make_expected_hash_provider())
        svc.set_limits(verify_integrity=False)
        url = "ws://192.168.1.20:7891"
        svc.client_connected("c1", "10.0.0.5")
        hs = svc.handle("c1", "10.0.0.5", {"type": "hello", "client_hash": "0" * 64, "ws_url": url})[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertFalse(svc.sessions["c1"].verified)
        svc.client_connected("c2", "10.0.0.6")
        good = client_expected_hash(url)
        hs2 = svc.handle("c2", "10.0.0.6", {"type": "hello", "client_hash": good, "ws_url": url})[0][1]
        self.assertEqual(hs2["type"], "handshake")
        self.assertTrue(svc.sessions["c2"].verified)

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
            {"type": "get_name"},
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
        # 本组用例只检验“篡改会话不计次/不转嫁计次”，关闭“禁止再次连接”以便同 IP 原版客户端仍可重连
        svc.set_limits(max_attempts_per_ip=1, block_tampered_reconnect=False)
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
                # 不再写死/预计算固定哈希：服务端持有按 ws_url 现算哈希的 provider
                self.assertIsNone(win.service.expected_client_hash)
                self.assertIsNotNone(win.service.expected_hash_provider)
                self.assertTrue(win.service.verify_active())
                url = "ws://192.168.1.20:7891"
                self.assertEqual(win.service.expected_hash_provider(url), client_expected_hash(url))
                self.assertEqual(win.service.expected_hash_provider(""), client_expected_hash())
                # 不同 IP 字段现算出不同哈希
                self.assertNotEqual(win.service.expected_hash_provider(url), client_expected_hash("ws://192.168.1.21:7891"))
            finally:
                win.bridge.stop()
                win.close()
                win.deleteLater()

    # ---------- 姓名先保存、校验失败再拒绝；单轮禁止再次连接；开关关闭放行 ----------

    def test_tampered_hello_still_saves_name_before_rejection(self):
        out = self.svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "  王小明  ", "client_hash": "0" * 64})
        self.assertEqual(out[0][1]["code"], "client_tampered")
        s = self.svc.sessions["c1"]
        self.assertTrue(s.tampered)
        self.assertEqual(s.name, "王小明")            # 校验失败前已保存姓名
        self.assertEqual(self.svc.ip_names["10.0.0.5"], "王小明")
        # 即使客户端没带 name，也不清空（例如重连时继承的姓名）
        out2 = self.svc.handle("c2", "10.0.0.6", {"type": "hello", "client_hash": "bad", "name": "x" * 100})
        self.assertEqual(out2[0][1]["code"], "client_tampered")
        self.assertEqual(self.svc.sessions["c2"].name, "x" * 60)  # 与 set_name 一致：最长 60 字

    def test_correct_hello_saves_name_and_handshake_echoes_it(self):
        out = self.svc.handle("c1", "10.0.0.5", {"type": "hello", "name": " 张三 ", "client_hash": self.expected})
        hs = out[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertEqual(hs["name"], "张三")
        self.assertTrue(self.svc.sessions["c1"].verified)
        self.assertEqual(self.svc.ip_names["10.0.0.5"], "张三")
        # 同一 IP 新连接（刷新）直接沿用手输姓名
        self.svc.client_connected("c2", "10.0.0.5")
        self.assertEqual(self.svc.sessions["c2"].name, "张三")
        hs2 = self.svc.handle("c2", "10.0.0.5", {"type": "hello", "client_hash": self.expected})[0][1]
        self.assertEqual(hs2["name"], "张三")
        # 这次没带姓名：保留继承的姓名
        self.assertEqual(self.svc.sessions["c2"].name, "张三")

    def test_get_name_unknown_ip_requires_input_without_sending_name_or_hash(self):
        out = self.svc.handle("c1", "10.0.0.9", {"type": "get_name"})
        self.assertEqual(out, [("c1", {"type": "name_required", "name": ""})])
        s = self.svc.sessions["c1"]
        self.assertFalse(s.tampered)
        self.assertFalse(s.verified)
        self.assertEqual(s.name, "")
        self.assertEqual(self.svc.ip_attempts, {})
        self.assertEqual(self.svc.ip_names, {})

    def test_get_name_returns_saved_name_so_restarted_client_skips_prompt(self):
        # 第一次：考生输入姓名并随 hello 上报
        hs = self.svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三", "client_hash": self.expected})[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertEqual(self.svc.ip_names["10.0.0.5"], "张三")
        # 同一 IP 重启客户端（新连接）：先探测得到 name_known，直接沿用，无需再次输入
        self.svc.client_connected("c2", "10.0.0.5")
        self.assertEqual(
            self.svc.handle("c2", "10.0.0.5", {"type": "get_name"})[0][1],
            {"type": "name_known", "name": "张三"},
        )
        self.assertEqual(self.svc.sessions["c2"].name, "张三")
        hs2 = self.svc.handle("c2", "10.0.0.5", {"type": "hello", "name": "张三", "client_hash": self.expected})[0][1]
        self.assertEqual((hs2["type"], hs2["name"]), ("handshake", "张三"))
        # 老师开始新一轮会清空姓名记录：再次打开客户端需要重新输入
        self.svc.start_exam([{"id": 1, "question": "q", "options": ["a", "b"], "answer": "a"}], 5)
        self.svc.client_connected("c3", "10.0.0.5")
        self.assertEqual(
            self.svc.handle("c3", "10.0.0.5", {"type": "get_name"})[0][1],
            {"type": "name_required", "name": ""},
        )
        # 其它 IP 不受影响
        self.svc.client_connected("other", "10.0.0.6")
        self.assertEqual(
            self.svc.handle("other", "10.0.0.6", {"type": "get_name"})[0][1],
            {"type": "name_required", "name": ""},
        )

    def test_get_name_from_blocked_ip_returns_banned_error(self):
        self.svc.handle("evil", "10.0.0.5", {"type": "hello", "name": "坏人", "client_hash": "bad"})
        self.assertIn("10.0.0.5", self.svc.ip_tamper_blocked)
        self.svc.client_connected("again", "10.0.0.5")
        out = self.svc.handle("again", "10.0.0.5", {"type": "get_name"})
        self.assertEqual(
            out,
            [("again", {
                "type": "error",
                "message": IP_TAMPER_BANNED,
                "detail": IP_TAMPER_BANNED_DETAIL,
                "code": IP_TAMPER_BANNED_CODE,
            })],
        )
        self.assertTrue(self.svc.sessions["again"].tampered)
        self.assertFalse(self.svc.sessions["again"].attempt_counted)
        # 关闭完整性校验后，即使该 IP 曾在封锁名单中，探测也不再返回封禁
        self.svc.set_limits(verify_integrity=False)
        self.svc.client_connected("again2", "10.0.0.5")
        self.assertEqual(
            self.svc.handle("again2", "10.0.0.5", {"type": "get_name"})[0][1],
            {"type": "name_known", "name": "坏人"},
        )

    def test_tampered_session_receives_no_broadcast_or_limits_data(self):
        """服务端侧过滤：篡改/封禁会话不接收任何通知或限制载荷（不下发剩余次数等无用数据）。"""
        svc = ExamService(expected_client_hash=self.expected)
        qs = [{"id": 1, "question": "q", "options": ["a", "b"], "answer": "a", "explanation": ""}]
        svc.start_exam(qs, 5)
        svc.client_connected("good", "10.0.0.6")
        self.assertEqual(
            svc.handle("good", "10.0.0.6", {"type": "hello", "name": "张三", "client_hash": self.expected})[0][1]["type"],
            "handshake",
        )
        svc.client_connected("evil", "10.0.0.5")
        bad = svc.handle("evil", "10.0.0.5", {"type": "hello", "name": "坏人", "client_hash": "bad"})[0][1]
        self.assertEqual(bad, {"type": "error", "message": CLIENT_TAMPERED, "code": "client_tampered"})
        # 被封禁 IP 的重新连接（get_name 探测被拒）：也只收到最小封禁错误
        svc.client_connected("banned", "10.0.0.5")
        banned = svc.handle("banned", "10.0.0.5", {"type": "get_name"})[0][1]
        self.assertEqual(banned["code"], "ip_tamper_banned")
        self.assertEqual(set(banned), {"type", "message", "detail", "code"})
        self.assertTrue(svc.sessions["banned"].tampered)

        # 停止考试：只通知正常会话（带限制字段）；篡改/封禁会话不进入发送列表
        stopped = svc.stop_exam()
        self.assertEqual([(cid, p["type"]) for cid, p in stopped], [("good", "exam_stopped")])
        self.assertIn("remaining_attempts", stopped[0][1])
        # 开始新一轮：同样只通知正常会话
        svc.start_exam(qs, 5)
        started = svc.exam_started_notifications()
        self.assertEqual([(cid, p["type"]) for cid, p in started], [("good", "exam_started")])
        self.assertIn("remaining_attempts", started[0][1])

        # 篡改会话任何业务/限制请求都只返回最小拒绝错误（无剩余次数、无 last_score 等）
        for msg in ({"type": "get_limits"}, {"type": "get_explanation"}, {"type": "get_question", "index": 1}):
            out = svc.handle("evil", "10.0.0.5", msg)[0][1]
            self.assertEqual(out, {"type": "error", "message": CLIENT_TAMPERED, "code": "client_tampered"})
            self.assertNotIn("remaining_attempts", out)
            self.assertNotIn("last_score", out)
        # 即使老师之后关闭完整性校验：已判定篡改的旧会话仍被拒绝、不接收任何数据
        svc.set_limits(verify_integrity=False)
        self.assertFalse(svc.should_push(svc.sessions["evil"]))
        self.assertFalse(svc.should_push(svc.sessions["banned"]))
        self.assertTrue(svc.should_push(svc.sessions["good"]))
        self.assertEqual(
            svc.handle("evil", "10.0.0.5", {"type": "get_limits"})[0][1],
            {"type": "error", "message": CLIENT_TAMPERED, "code": "client_tampered"},
        )
        self.assertEqual(
            svc.handle("evil", "10.0.0.5", {"type": "hello", "client_hash": self.expected})[0][1],
            {"type": "error", "message": CLIENT_TAMPERED, "code": "client_tampered"},
        )

    def test_tampered_ip_is_blocked_for_rest_of_round_even_with_correct_hash(self):
        self.assertTrue(self.svc.state.verify_integrity)
        self.assertTrue(self.svc.state.block_tampered_reconnect)
        bad = self.svc.handle("evil", "10.0.0.5", {"type": "hello", "name": "坏人", "client_hash": "bad"})[0][1]
        self.assertEqual(bad["code"], "client_tampered")
        self.assertIn("10.0.0.5", self.svc.ip_tamper_blocked)
        banned_payload = {
            "type": "error",
            "message": IP_TAMPER_BANNED,
            "detail": IP_TAMPER_BANNED_DETAIL,
            "code": IP_TAMPER_BANNED_CODE,
        }
        # 同 IP 重新连接（新连接/新会话）：即使换回原始客户端、带正确哈希，也返回封禁提示（而非首次的篡改提示）
        for cid, msg in (
            ("good", {"type": "hello", "client_hash": self.expected}),
            ("good2", {"type": "hello", "name": "张三", "client_hash": self.expected}),
            ("good3", {"type": "get_question", "index": 1}),
            ("good4", {"type": "get_name"}),
        ):
            with self.subTest(msg=msg):
                self.svc.client_connected(cid, "10.0.0.5")
                out = self.svc.handle(cid, "10.0.0.5", msg)
                self.assertEqual(out, [(cid, banned_payload)])
                self.assertTrue(self.svc.sessions[cid].tampered)
                self.assertFalse(self.svc.sessions[cid].verified)
        # 封禁重连时带上的姓名同样先保存
        self.assertEqual(self.svc.sessions["good2"].name, "张三")
        # 同一连接被拒后继续请求：仍被拒绝，不会恢复
        out = self.svc.handle("good", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        self.assertEqual(out, [("good", {"type": "error", "message": CLIENT_TAMPERED, "code": "client_tampered"})])
        self.assertEqual(self.svc.ip_attempts, {})
        # 其它 IP 不受影响
        self.svc.client_connected("other", "10.0.0.6")
        hs = self.svc.handle("other", "10.0.0.6", {"type": "hello", "client_hash": self.expected})[0][1]
        self.assertEqual(hs["type"], "handshake")
        # 老师重新开始新一轮：解除封锁，原版客户端可正常握手并作答
        self.svc.start_exam([{"id": 1, "question": "q", "options": ["a", "b"], "answer": "a"}], 5)
        self.assertEqual(self.svc.ip_tamper_blocked, set())
        self.svc.client_connected("good2", "10.0.0.5")
        hs = self.svc.handle("good2", "10.0.0.5", {"type": "hello", "name": "张三", "client_hash": self.expected})[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertEqual(hs["name"], "张三")
        self.assertTrue(self.svc.sessions["good2"].verified)
        self.assertFalse(self.svc.sessions["good2"].tampered)
        self.assertEqual(self.svc.handle("good2", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]["type"], "name_ack")

    def test_block_tampered_reconnect_off_allows_same_ip_reconnect(self):
        self.svc.set_limits(block_tampered_reconnect=False)
        out = self.svc.handle("evil", "10.0.0.5", {"type": "hello", "name": "坏人", "client_hash": "bad"})[0][1]
        self.assertEqual(out["code"], "client_tampered")
        self.assertEqual(self.svc.ip_tamper_blocked, set())
        self.svc.client_connected("good", "10.0.0.5")
        hs = self.svc.handle("good", "10.0.0.5", {"type": "hello", "name": "张三", "client_hash": self.expected})[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertTrue(self.svc.sessions["good"].verified)
        # 关掉开关后，之前已记录的封锁 IP 也立即不再拒绝
        self.svc.set_limits(block_tampered_reconnect=True)
        self.svc.handle("evil2", "10.0.0.7", {"type": "hello", "client_hash": "bad"})
        self.assertIn("10.0.0.7", self.svc.ip_tamper_blocked)
        self.svc.set_limits(block_tampered_reconnect=False)
        self.svc.client_connected("good7", "10.0.0.7")
        self.assertEqual(
            self.svc.handle("good7", "10.0.0.7", {"type": "hello", "client_hash": self.expected})[0][1]["type"],
            "handshake",
        )

    def test_verify_integrity_off_accepts_tampered_hash(self):
        self.svc.set_limits(verify_integrity=False)
        self.svc.client_connected("c1", "10.0.0.5")
        hs = self.svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三", "client_hash": "0" * 64})[0][1]
        self.assertEqual(hs["type"], "handshake")
        s = self.svc.sessions["c1"]
        self.assertFalse(s.tampered)
        self.assertFalse(s.verified)
        self.assertEqual(s.name, "张三")
        # 校验关闭时错误哈希也能正常开始作答、交卷
        self.assertEqual(self.svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]["type"], "name_ack")
        self.assertEqual(self.svc.handle("c1", "10.0.0.5", {"type": "get_question", "index": 1})[0][1]["type"], "question")
        self.assertEqual(self.svc.handle("c1", "10.0.0.5", {"type": "submit", "answers": [{"id": 1, "answer": "a"}]})[0][1]["type"], "result")
        # 校验关闭时跳过 hello 直接发请求也不拦（未启用校验）
        self.svc.client_connected("skip", "10.0.0.8")
        self.assertEqual(self.svc.handle("skip", "10.0.0.8", {"type": "get_count"})[0][1]["type"], "question_count")

    def test_verify_integrity_off_still_marks_correct_hash_verified(self):
        self.svc.set_limits(verify_integrity=False)
        hs = self.svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三", "client_hash": self.expected})[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertTrue(self.svc.sessions["c1"].verified)
        # 重新开启校验后，已通过正确哈希的老会话不被误判，新来的错误哈希被拒
        self.svc.set_limits(verify_integrity=True)
        self.assertEqual(self.svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三"})[0][1]["type"], "name_ack")
        self.svc.client_connected("bad", "10.0.0.6")
        self.assertEqual(self.svc.handle("bad", "10.0.0.6", {"type": "hello", "client_hash": "bad"})[0][1]["code"], "client_tampered")

    def test_verify_integrity_off_ignores_existing_tampered_and_no_block(self):
        self.svc.handle("evil", "10.0.0.5", {"type": "hello", "client_hash": "bad"})
        self.assertIn("10.0.0.5", self.svc.ip_tamper_blocked)
        # 老师关闭校验后，即使该 IP 曾被封锁，换/重连客户端也能正常握手作答（不校验）
        self.svc.set_limits(verify_integrity=False)
        self.svc.client_connected("again", "10.0.0.5")
        hs = self.svc.handle("again", "10.0.0.5", {"type": "hello", "name": "张三", "client_hash": "bad"})[0][1]
        self.assertEqual(hs["type"], "handshake")
        self.assertFalse(self.svc.sessions["again"].tampered)
        self.assertEqual(self.svc.handle("again", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})[0][1]["type"], "name_ack")
        # 校验关闭时不再新增封锁记录
        self.svc.client_connected("x", "10.0.0.9")
        self.svc.handle("x", "10.0.0.9", {"type": "hello", "client_hash": "bad"})
        self.assertNotIn("10.0.0.9", self.svc.ip_tamper_blocked)

    def test_tampered_session_name_kept_after_mark_tampered(self):
        # _mark_tampered 清空作答状态但绝不清姓名
        self.svc.client_connected("c1", "10.0.0.5")
        self.svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "张三", "client_hash": self.expected})
        self.svc.handle("c1", "10.0.0.5", {"type": "set_name", "name": "张三", "new_attempt": True})
        self.svc.handle("c1", "10.0.0.5", {"type": "hello", "name": "李四", "client_hash": "bad"})
        s = self.svc.sessions["c1"]
        self.assertTrue(s.tampered)
        self.assertEqual(s.name, "李四")
        self.assertEqual(s.score, 0)
        self.assertFalse(s.attempt_counted)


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
        self.assertEqual(
            msg,
            {"type": "error", "message": "检测到客户端篡改，拒绝连接", "code": CLIENT_TAMPERED_CODE},
        )
        self._assert_closed_1008(ws)
        return msg

    def _assert_banned(self, ws):
        msg = json.loads(ws.recv(timeout=5))
        self.assertEqual(
            msg,
            {
                "type": "error",
                "message": IP_TAMPER_BANNED,
                "detail": IP_TAMPER_BANNED_DETAIL,
                "code": IP_TAMPER_BANNED_CODE,
            },
        )
        self._assert_closed_1008(ws)
        return msg

    def _assert_closed_1008(self, ws):
        with self.assertRaises(ConnectionClosed) as ctx:
            ws.recv(timeout=5)
        self.assertEqual(ctx.exception.rcvd.code if ctx.exception.rcvd else None, 1008)

    def test_tampered_hash_receives_message_then_disconnected(self):
        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                ws.send(json.dumps({"type": "hello", "name": "篡改同学", "client_hash": "f" * 64}))
                self._assert_rejected(ws)
        self._run_worker(client)
        self.assertIn("检测到客户端篡改，拒绝连接", self.win.statusBar().currentMessage())
        self.assertIn("已断开", self.win.statusBar().currentMessage())
        s = list(self.win.service.sessions.values())[0]
        self.assertTrue(s.tampered)
        self.assertFalse(s.connected)  # 服务端确实断开了连接
        self.assertEqual(s.name, "篡改同学")  # 校验失败前已保存姓名
        self.assertEqual(self.win.service.ip_attempts, {})
        # 列表里可见被拒绝的会话：带姓名、状态“检测到篡改”
        rows = [self.win.table.item(r, c).text() for r in range(self.win.table.rowCount()) for c in range(5)]
        self.assertEqual(rows[0], "篡改同学")
        self.assertIn("检测到篡改", rows)
        # 导出成绩：不再有“客户端会话 ID”列，改为“客户端完整性校验”= 检测到篡改，姓名保留
        records = self.win._grade_records()
        self.assertEqual(len(records), 1)
        self.assertEqual((records[0].name, records[0].integrity), ("篡改同学", "检测到篡改"))
        out = Path(self.tmp.name) / "tampered.xlsx"
        from app.grades import write_grades_xlsx, read_back_rows, COLUMNS
        write_grades_xlsx(out, records)
        self.assertEqual([name for _, name, _ in COLUMNS][-1], "客户端完整性校验")
        self.assertEqual(read_back_rows(out)[0][-1], "检测到篡改")
        # 默认开启“检测到篡改单轮考试禁止再次连接”：同 IP 再连（即使原版正确哈希）也返回封禁提示
        self.assertTrue(self.win.block_tampered_check.isChecked())
        self.assertIn("127.0.0.1", self.win.service.ip_tamper_blocked)

        def reconnect_blocked():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as good:
                good.send(json.dumps({"type": "hello", "name": "张三", "client_hash": client_expected_hash()}))
                self._assert_banned(good)
        self._run_worker(reconnect_blocked)
        self.assertIn("此ip因篡改客户端被封禁", self.win.statusBar().currentMessage())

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

    def test_normal_client_name_shows_in_backend_immediately_after_hello(self):
        """正常客户端：考生输入完姓名（hello 带 name）后，后端列表立刻显示姓名，无需点击“开始答题”或手动刷新。"""
        release = threading.Event()
        errors: list[BaseException] = []

        def client():
            try:
                with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                    ws.send(json.dumps({"type": "hello", "name": "李四", "client_hash": client_expected_hash()}))
                    hs = json.loads(ws.recv(timeout=5))
                    assert hs["type"] == "handshake" and hs["name"] == "李四", hs
                    release.wait(10)   # 保持连接：由主线程检查后端界面（还没有发送 set_name/点开始答题）
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)

        t = threading.Thread(target=client, daemon=True)
        t.start()
        deadline = time.time() + 10
        row: list[str] = []
        while time.time() < deadline:
            self.qt.processEvents()
            if self.win.table.rowCount() == 1:
                row = [self.win.table.item(0, c).text() for c in range(5)]
                if row[0] == "李四":
                    break
            time.sleep(0.01)
        release.set()
        t.join(2)
        self._pump(0.35)
        if errors:
            raise errors[0]
        # hello 保存姓名后自动刷新：无需开始考试/无需刷新页面即可看到姓名与连接状态
        self.assertEqual(row, ["李四", "127.0.0.1", "—", "等待开始", "—"])
        self.assertEqual(self.win.service.ip_attempts, {})   # 尚未开始答题：不计次、不计时
        s = next(s for s in self.win.service.sessions.values() if s.name == "李四")
        self.assertTrue(s.verified)
        self.assertFalse(s.attempt_counted)
        self.assertIsNone(s.started_at)
        rec = self.win._grade_records()[0]
        self.assertEqual((rec.name, rec.integrity, rec.score), ("李四", "校验通过", None))

    def test_normal_hello_shows_name_immediately_without_exam_or_start(self):
        """老师尚未开始考试时：正常客户端输入完姓名后，后端列表也立刻显示姓名与“已连接”。"""
        self.win.btn_exam.click()   # 停止考试 → 未开始
        self.assertFalse(self.win.service.state.running)
        self.win.service.client_connected("c-new", "10.0.0.8")
        self.assertEqual(self.win.table.rowCount(), 1)
        self.assertEqual(self.win.table.item(0, 0).text(), "—")   # 刚连上还没输入姓名
        self.win.service.handle(
            "c-new", "10.0.0.8", {"type": "hello", "name": "王五", "client_hash": client_expected_hash()}
        )
        # 不调用 refresh_table、不点“开始答题”/“开始考试”：hello 保存姓名后应自动刷新后端列表
        row = [self.win.table.item(0, c).text() for c in range(5)]
        self.assertEqual(row, ["王五", "10.0.0.8", "—", "已连接", "—"])
        self.assertEqual(self.win._grade_records()[0].name, "王五")

    def test_push_limits_to_clients_skips_tampered_sessions(self):
        """服务端“限制/解析状态”主动推送同样跳过篡改会话，不发送剩余次数等载荷。"""
        svc = self.win.service
        good = client_expected_hash()
        svc.client_connected("good", "10.0.0.8")
        self.assertEqual(
            svc.handle("good", "10.0.0.8", {"type": "hello", "name": "张三", "client_hash": good})[0][1]["type"],
            "handshake",
        )
        svc.client_connected("evil", "10.0.0.7")
        self.assertEqual(
            svc.handle("evil", "10.0.0.7", {"type": "hello", "name": "坏人", "client_hash": "bad"})[0][1]["code"],
            "client_tampered",
        )
        sent: list[tuple[str, dict]] = []
        original = self.win.bridge.send_json
        self.win.bridge.send_json = lambda cid, payload: sent.append((cid, payload)) or True
        try:
            self.win._push_limits_to_clients()
        finally:
            self.win.bridge.send_json = original
        self.assertEqual([cid for cid, _ in sent], ["good"])
        self.assertIn("remaining_attempts", sent[0][1])
        self.assertNotIn("evil", [cid for cid, _ in sent])

    def test_restarted_client_probe_returns_saved_name_without_new_prompt(self):
        """同一 IP 重启客户端：新连接先 get_name 得到 name_known，直接沿用姓名，无需再次输入。"""
        def first_client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                ws.send(json.dumps({"type": "get_name"}))
                assert json.loads(ws.recv(timeout=5)) == {"type": "name_required", "name": ""}
                ws.send(json.dumps({"type": "hello", "name": "张三", "client_hash": client_expected_hash()}))
                hs = json.loads(ws.recv(timeout=5))
                assert hs["type"] == "handshake" and hs["name"] == "张三", hs

        def restarted_client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                ws.send(json.dumps({"type": "get_name"}))
                msg = json.loads(ws.recv(timeout=5))
                assert msg == {"type": "name_known", "name": "张三"}, msg
                # 客户端沿用服务端返回的姓名，直接上报 hello（无需再弹输入框）
                ws.send(json.dumps({"type": "hello", "name": msg["name"], "client_hash": client_expected_hash()}))
                hs = json.loads(ws.recv(timeout=5))
                assert hs["type"] == "handshake" and hs["name"] == "张三", hs

        self._run_worker(first_client)
        self._run_worker(restarted_client)
        self.assertEqual(self.win.service.ip_names.get("127.0.0.1"), "张三")
        self.assertEqual(self.win._grade_records()[0].name, "张三")

    def test_tampered_client_first_does_not_use_the_only_attempt_of_ip(self):
        """回归：先把 同一 IP 最多测试次数 设为 1，篡改客户端连接被拒后，原版客户端仍可握手并开始测试。"""
        self.win.max_attempts_spin.setValue(1)   # 立即保存并同步到服务；setUp 中已点击开始考试
        self.assertEqual(self.win.service.state.max_attempts_per_ip, 1)
        # 本用例验证“篡改不计次”，关闭“篡改后禁止同 IP 再次连接”才能让原版客户端重连
        self.win.block_tampered_check.setChecked(False)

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

    def test_second_client_during_answering_rejected_and_does_not_break_active_attempt(self):
        """原版客户端答题中，同 IP 第二个（此处为篡改）客户端被自动拒绝为重复连接后，原版连接不受影响。"""
        self.win.max_attempts_spin.setValue(1)
        self.win.block_tampered_check.setChecked(False)   # 只检验篡改连接不影响已连原版客户端

        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as good:
                good.send(json.dumps(hello_payload()))
                assert json.loads(good.recv(timeout=5))["type"] == "handshake"
                good.send(json.dumps({"type": "set_name", "name": "张三", "new_attempt": True}))
                ack = json.loads(good.recv(timeout=5))
                assert ack["type"] == "name_ack" and ack["remaining_attempts"] == 0, ack
                with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as bad:
                    msg = json.loads(bad.recv(timeout=5))
                    self.assertEqual(msg, {"type": "error", "message": DUPLICATE_CLIENT, "code": DUPLICATE_CLIENT_CODE})
                    with self.assertRaises(ConnectionClosed) as ctx:
                        bad.recv(timeout=5)
                    self.assertEqual(ctx.exception.rcvd.code if ctx.exception.rcvd else None, 1008)
                # 原版连接不受影响
                good.send(json.dumps({"type": "get_question", "index": 1}))
                q = json.loads(good.recv(timeout=5))
                assert q["type"] == "question", q

        self._run_worker(client)
        sessions = self.win.service.sessions
        self.assertEqual(self.win.service.ip_attempts, {"127.0.0.1": 1})
        dup = [s for s in sessions.values() if s.duplicate_rejected]
        self.assertEqual(len(dup), 1)
        self.assertFalse(dup[0].tampered)
        self.assertFalse(dup[0].attempt_counted)   # 没有继承/保留计次
        good = [s for s in sessions.values() if s.verified and not s.duplicate_rejected]
        self.assertEqual(len(good), 1)
        self.assertTrue(good[0].attempt_counted)
        self.assertIsNotNone(good[0].started_at)

    def test_rejected_connection_does_not_block_other_clients(self):
        self.win.block_tampered_check.setChecked(False)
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

    def test_default_block_blocks_same_ip_until_new_round(self):
        """默认开启：同 IP 被判定篡改后本轮再连一律显示封禁提示（正确哈希也一样），老师重新开始新一轮后恢复。"""
        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as bad:
                bad.send(json.dumps({"type": "hello", "name": "坏人", "client_hash": "bad"}))
                self._assert_rejected(bad)
            for payload in (
                {"type": "hello", "client_hash": client_expected_hash()},
                {"type": "hello", "name": "张三", "client_hash": client_expected_hash()},
                {"type": "get_question", "index": 1},
                {"type": "get_name"},
            ):
                with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as good:
                    good.send(json.dumps(payload))
                    self._assert_banned(good)
        self._run_worker(client)
        self.assertEqual(self.win.service.ip_attempts, {})
        # 本轮所有连接都来自 127.0.0.1：列表只有一行，显示最近一次被拒会话（其 hello 带了姓名“张三”）
        self.assertEqual(self.win.table.rowCount(), 1)
        rows = [self.win.table.item(0, c).text() for c in range(5)]
        self.assertEqual((rows[0], rows[3]), ("张三", "检测到篡改"))

        # 老师重新点击“开始考试”开启新一轮 → 解除封锁
        self.win.btn_exam.click()   # 停止
        self.win.btn_exam.click()   # 重新开始新一轮
        self.assertEqual(self.win.service.ip_tamper_blocked, set())

        def good_client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as good:
                good.send(json.dumps({"type": "hello", "name": "张三", "client_hash": client_expected_hash()}))
                hs = json.loads(good.recv(timeout=5))
                assert hs["type"] == "handshake" and hs["name"] == "张三", hs
        self._run_worker(good_client)

    def test_integrity_check_off_lets_tampered_client_take_exam(self):
        """关闭“是否开启客户端完整性校验”后：错误哈希也能正常握手并开始作答。"""
        self.win.integrity_check.setChecked(False)
        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                ws.send(json.dumps({"type": "hello", "name": "张三", "client_hash": "bad"}))
                hs = json.loads(ws.recv(timeout=5))
                assert hs["type"] == "handshake" and hs["name"] == "张三", hs
                ws.send(json.dumps({"type": "set_name", "name": "张三", "new_attempt": True}))
                assert json.loads(ws.recv(timeout=5))["type"] == "name_ack"
                ws.send(json.dumps({"type": "get_question", "index": 1}))
                assert json.loads(ws.recv(timeout=5))["type"] == "question"
        self._run_worker(client)
        s = list(self.win.service.sessions.values())[0]
        self.assertFalse(s.tampered)
        self.assertFalse(s.verified)
        self.assertTrue(s.attempt_counted)
        # 未开启客户端校验：即使会话哈希正确，导出也统一显示“未开启校验”
        self.assertEqual(self.win._grade_records()[0].integrity, "未开启校验")
        # 正常客户端通过校验（但校验开关仍关闭）→ 导出仍为“未开启校验”
        self.win.service.client_connected("v", "10.9.9.9")
        self.win.service.handle("v", "10.9.9.9", {"type": "hello", "name": "李四", "client_hash": client_expected_hash()})
        texts = {r.ip: r.integrity for r in self.win._grade_records()}
        self.assertEqual((texts.get("10.9.9.9"), texts.get("127.0.0.1")), ("未开启校验", "未开启校验"))
        # 真正导出的成绩表“客户端完整性校验”列也显示“未开启校验”
        from app.grades import read_back_rows, write_grades_xlsx
        out = Path(self.tmp.name) / "integrity_off.xlsx"
        write_grades_xlsx(out, self.win._grade_records())
        rows = read_back_rows(out)
        self.assertEqual({r[-1] for r in rows}, {"未开启校验"})

    def test_correct_hash_client_export_is_verified(self):
        def client():
            with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                ws.send(json.dumps({"type": "hello", "name": "张三", "client_hash": client_expected_hash()}))
                assert json.loads(ws.recv(timeout=5))["type"] == "handshake"
        self._run_worker(client)
        rec = self.win._grade_records()[0]
        self.assertEqual((rec.name, rec.integrity), ("张三", "校验通过"))

    def test_tampered_reconnect_with_name_shows_latest_name_and_status(self):
        """原版已完成答题后，同 IP 篡改连接带姓名连入：列表/导出显示该姓名与“检测到篡改”，不显示旧成绩。"""
        svc = self.win.service
        svc.client_connected("legit", "127.0.0.1")
        hs = svc.handle("legit", "127.0.0.1", {"type": "hello", "name": "张三", "client_hash": client_expected_hash()})[0][1]
        self.assertEqual(hs["type"], "handshake")
        svc.handle("legit", "127.0.0.1", {"type": "set_name", "name": "张三", "new_attempt": True})
        answers = [{"id": q["id"], "answer": q["answer"]} for q in self.win._questions]
        self.assertEqual(svc.handle("legit", "127.0.0.1", {"type": "submit", "answers": answers})[0][1]["type"], "result")
        self.win.refresh_table()
        self.assertEqual(self.win.table.item(0, 3).text(), "已结束")
        self.assertEqual(self.win._grade_records()[0].integrity, "校验通过")
        # 同 IP 篡改客户端（带姓名）连入
        svc.client_connected("evil", "127.0.0.1")
        out = svc.handle("evil", "127.0.0.1", {"type": "hello", "name": "篡改者", "client_hash": "0" * 64})[0][1]
        self.assertEqual(out["code"], "client_tampered")
        svc.client_disconnected("evil")
        self.win.refresh_table()
        self.assertEqual(self.win.table.rowCount(), 1)
        row = [self.win.table.item(0, c).text() for c in range(5)]
        self.assertEqual((row[0], row[1], row[3]), ("篡改者", "127.0.0.1", "检测到篡改"))
        self.assertEqual(row[4], "—")
        rec = self.win._grade_records()[0]
        self.assertEqual((rec.name, rec.integrity, rec.score), ("篡改者", "检测到篡改", None))


if __name__ == "__main__":
    unittest.main()
