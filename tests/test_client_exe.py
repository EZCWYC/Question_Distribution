"""服务端生成内嵌 HTML 的单文件客户端 exe（client_exe.py）测试。"""
from __future__ import annotations

import hashlib
import struct
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.client_builder import (
    build_client_html,
    canonical_client_html,
    client_expected_hash,
    client_template_path,
)
from app.client_exe import (
    EMBED_MAGIC,
    FOOTER_SIZE,
    ClientStubMissing,
    build_embedded_client_bytes,
    client_stub_path,
    generate_client_exe,
    read_embedded_html,
)


class EmbeddedExeFormatTests(unittest.TestCase):
    def test_append_and_read_embedded_html(self):
        stub = b"MZ" + b"fake-client-stub-bytes" * 10
        html = "<html><body>测试客户端</body></html>"
        data = build_embedded_client_bytes(stub, html)
        self.assertTrue(data.startswith(stub))
        self.assertTrue(data.endswith(EMBED_MAGIC))
        length = struct.unpack("<Q", data[-FOOTER_SIZE:-len(EMBED_MAGIC)])[0]
        self.assertEqual(length, len(html.encode("utf-8")))
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "client.exe"
            p.write_bytes(data)
            self.assertEqual(read_embedded_html(p), html)
            # 原始 stub / 非嵌入 exe 返回 None
            raw = Path(d) / "raw.exe"
            raw.write_bytes(stub)
            self.assertIsNone(read_embedded_html(raw))
            short = Path(d) / "short.exe"
            short.write_bytes(b"MZ")
            self.assertIsNone(read_embedded_html(short))

    def test_rejects_non_exe_stub_and_double_embedding(self):
        with self.assertRaises(ValueError):
            build_embedded_client_bytes(b"not-an-exe", "<html></html>")
        with self.assertRaises(ValueError):
            build_embedded_client_bytes(b"MZstub", "")
        embedded = build_embedded_client_bytes(b"MZstub", "<html></html>")
        with self.assertRaises(ValueError):
            build_embedded_client_bytes(embedded, "<html>second</html>")

    def test_corrupted_footer_returns_none(self):
        data = bytearray(build_embedded_client_bytes(b"MZstub", "<html>ok</html>"))
        data[-1] ^= 0xFF
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad.exe"
            p.write_bytes(data)
            self.assertIsNone(read_embedded_html(p))
        # 长度超出文件范围
        bad = b"MZstub" + b"<html></html>" + struct.pack("<Q", 999999) + EMBED_MAGIC
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "bad2.exe"
            p.write_bytes(bad)
            self.assertIsNone(read_embedded_html(p))


class GenerateClientExeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.stub = self.dir / "stub.exe"
        self.stub.write_bytes(b"MZ" + b"small-stub" * 50)
        self.addCleanup(self.tmp.cleanup)

    def test_generate_embeds_html_for_server_address(self):
        target = generate_client_exe("192.168.1.20", 7891, self.dir / "out", stub_path=self.stub)
        self.assertEqual(target.name, "client_192.168.1.20_7891.exe")
        self.assertTrue(target.is_file())
        embedded = read_embedded_html(target)
        expected_html = build_client_html(
            client_template_path().read_text(encoding="utf-8"), "ws://192.168.1.20:7891"
        )
        self.assertEqual(embedded, expected_html)
        self.assertIn('var WS_URL = "ws://192.168.1.20:7891";', embedded)
        # 内嵌 HTML 与服务端当前模板的期望哈希一致
        h = hashlib.sha256(canonical_client_html(embedded).encode("utf-8")).hexdigest()
        self.assertEqual(h, client_expected_hash("ws://192.168.1.20:7891"))
        # 生成 exe = stub + HTML + 长度 + 魔数；stub 原始字节完整保留
        raw = target.read_bytes()
        self.assertTrue(raw.startswith(self.stub.read_bytes()))
        self.assertEqual(len(raw), len(self.stub.read_bytes()) + len(embedded.encode("utf-8")) + FOOTER_SIZE)

    def test_different_server_address_generates_different_exe_and_html(self):
        a = generate_client_exe("192.168.1.20", 7891, self.dir / "a", stub_path=self.stub)
        b = generate_client_exe("10.0.0.8", 9000, self.dir / "b", stub_path=self.stub)
        ha, hb = read_embedded_html(a), read_embedded_html(b)
        self.assertNotEqual(ha, hb)
        self.assertIn("ws://192.168.1.20:7891", ha)
        self.assertIn("ws://10.0.0.8:9000", hb)
        self.assertNotIn("ws://10.0.0.8:9000", ha)
        self.assertEqual(len(a.read_bytes()), len(self.stub.read_bytes()) + len(ha.encode("utf-8")) + FOOTER_SIZE)
        self.assertNotEqual(a.read_bytes(), b.read_bytes())

    def test_missing_stub_path_raises_client_stub_missing(self):
        with self.assertRaises(ClientStubMissing):
            generate_client_exe("127.0.0.1", 7891, self.dir, stub_path=self.dir / "missing.exe")

    def test_built_real_client_stub_is_small_and_embeddable(self):
        stub = ROOT / "native_client" / "bin" / "QuestionDistributionClient.exe"
        if not stub.is_file():
            self.skipTest("尚未构建 native_client/bin/QuestionDistributionClient.exe")
        raw = stub.read_bytes()
        self.assertTrue(raw.startswith(b"MZ"))
        self.assertLess(len(raw), 5 * 1024 * 1024)  # WebView2 stub 约 1 MB，不再是 200MB+ 的 QtWebEngine
        self.assertIsNone(read_embedded_html(stub))
        target = generate_client_exe("127.0.0.1", 7891, self.dir, stub_path=stub)
        self.assertGreater(target.stat().st_size, len(raw))
        self.assertIn('var WS_URL = "ws://127.0.0.1:7891";', read_embedded_html(target))

    def test_source_mode_stub_path_points_to_dist_client(self):
        stub = ROOT / "native_client" / "bin" / "QuestionDistributionClient.exe"
        if not stub.is_file():
            self.skipTest("尚未构建 native_client/bin/QuestionDistributionClient.exe")
        self.assertEqual(client_stub_path().resolve(), stub.resolve())

    def test_native_client_stub_has_anti_debug_checks(self):
        src = (ROOT / "native_client" / "ClientApp.cs").read_text(encoding="utf-8")
        for needle in (
            "class AntiDebug",
            "Debugger.IsAttached",
            "Debugger.IsLogging()",
            "IsDebuggerPresent()",
            "CheckRemoteDebuggerPresent(",
            "NtQueryInformationProcess(",
            "ProcessDebugPort",
            "ProcessDebugObjectHandle",
            "ProcessDebugFlags",
            "Environment.Exit(1)",
            "class Watchdog",
            '"--watchdog "',
            "Watchdog.Start();",
            "Watchdog.Run(args)",
            "DebugActiveProcess((uint)pid)",
            "WaitForDebugEvent(buf, 200)",
            "ContinueDebugEvent(eventPid, eventTid, status)",
            "EventWaitHandle",
            "if (!Watchdog.SelfDebugged) AntiDebug.Enforce();",
        ):
            self.assertIn(needle, src, needle)
        # 启动时与运行期定时（OnTimerTick 每秒）都执行反调试检查；所有生成 exe 都复用该 stub
        self.assertGreaterEqual(src.count("AntiDebug.Enforce();"), 2)
        self.assertIn("_guardTick >= 8", src)


if __name__ == "__main__":
    unittest.main()
