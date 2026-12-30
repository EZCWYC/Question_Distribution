"""真实浏览器（Edge headless + CDP）端到端测试。

前置：生成客户端 HTML，启动 Qt 服务端，用 Edge 打开 HTML；
通过 Node 脚本驱动页面并自动处理 alert/prompt，验证全部客户端交互。
运行：python -m unittest tests.test_browser_e2e -v
"""
from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication

from app.client_builder import generate_client
from app.ui import MainWindow
from tests.test_qt_e2e import free_port

EDGE = Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
NODE = shutil.which("node") or r"D:\node.js\node.exe"
QUESTION_FILE = ROOT / "questions" / "信息技术基础(样例题目).json"
EXPECTED_SCORE = 5 * 5  # 5 题全对，每题 5 分


class BrowserE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not EDGE.is_file():
            raise unittest.SkipTest("未找到 msedge.exe")
        if not Path(NODE).is_file():
            raise unittest.SkipTest("未找到 node")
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
        self.html_path = generate_client("127.0.0.1", self.port, Path(self.tmp.name) / "generated")
        self.edge_profile = Path(self.tmp.name) / "edge-profile"
        self.edge = None
        self.httpd = None

    def tearDown(self):
        if self.edge is not None and self.edge.poll() is None:
            self.edge.kill()
            try:
                self.edge.wait(5)
            except Exception:
                pass
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()
        self.win.bridge.stop()
        self.win.close()
        self.win.deleteLater()
        self.qt.processEvents()
        self.tmp.cleanup()

    def test_real_browser_full_flow(self):
        events: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                if self.path == "/start":
                    events["start_requested"] = True
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        callback_url = f"http://127.0.0.1:{self.httpd.server_port}/start"

        cdp_port = free_port()
        self.edge = subprocess.Popen(
            [
                str(EDGE), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                "--disable-features=msEdgeFirstRunExperience", f"--user-data-dir={self.edge_profile}",
                f"--remote-debugging-port={cdp_port}", "--remote-allow-origins=*", "--window-size=1280,860",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        # 主线程需要持续处理 Qt 事件（WebSocket 服务端在 Qt 主线程），因此 node 放到后台线程运行
        outcome: dict = {}

        def run_node():
            try:
                proc = subprocess.run(
                    [NODE, str(ROOT / "tests" / "browser_e2e.js"), str(cdp_port), self.html_path.as_uri(),
                     "张三", "5", callback_url],
                    capture_output=True, timeout=90, encoding="utf-8", errors="replace",
                )
                outcome["stdout"] = proc.stdout
                outcome["stderr"] = proc.stderr
                outcome["code"] = proc.returncode
            except BaseException as exc:  # noqa: BLE001
                outcome["error"] = exc
            finally:
                outcome["done"] = True

        t = threading.Thread(target=run_node, daemon=True)
        t.start()
        deadline = time.time() + 100
        while not outcome.get("done") and time.time() < deadline:
            if events.get("start_requested") and not events.get("start_clicked"):
                events["start_clicked"] = True
                self.win.btn_exam.click()
            self.qt.processEvents()
            time.sleep(0.01)
        t.join(1)
        if "error" in outcome:
            raise outcome["error"]
        self.assertTrue(outcome.get("done"), "浏览器 E2E 超时")
        print(outcome.get("stdout", "").strip())
        if outcome.get("code") != 0:
            print(outcome.get("stderr", "").strip())
        self.assertEqual(outcome.get("code"), 0, "浏览器 E2E 失败")
        # 让断开事件完成处理
        end = time.time() + 0.5
        while time.time() < end:
            self.qt.processEvents()
            time.sleep(0.01)

        # 服务端侧的最终状态
        sessions = list(self.win.service.sessions.values())
        self.assertEqual(len(sessions), 1)
        s = sessions[0]
        self.assertEqual((s.name, s.score, s.finished, s.current_index), ("张三", EXPECTED_SCORE, True, 5))
        row = self.win._row_ids.index(s.client_id)
        texts = [self.win.table.item(row, c).text() for c in range(5)]
        self.assertEqual(texts, ["张三", "127.0.0.1", "5/5", "已结束", f"分数：{EXPECTED_SCORE}"])
        self.assertTrue(events.get("start_clicked"))

    def test_real_browser_retest_and_limits(self):
        """同一 IP 免重复姓名、重新测试按钮、剩余次数与剩余时间。"""
        events: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                if self.path == "/start":
                    events["start_requested"] = True
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        # 限制：同一 IP 最多 2 次，单次最长 1 分钟
        self.win.max_attempts_spin.setValue(2)
        self.win.max_minutes_spin.setValue(1)
        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        callback_url = f"http://127.0.0.1:{self.httpd.server_port}/start"

        cdp_port = free_port()
        self.edge = subprocess.Popen(
            [
                str(EDGE), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                "--disable-features=msEdgeFirstRunExperience", f"--user-data-dir={self.edge_profile}",
                f"--remote-debugging-port={cdp_port}", "--remote-allow-origins=*", "--window-size=1280,860",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        outcome: dict = {}

        def run_node():
            try:
                proc = subprocess.run(
                    [NODE, str(ROOT / "tests" / "browser_retest_e2e.js"), str(cdp_port), self.html_path.as_uri(),
                     "张三", "5", callback_url],
                    capture_output=True, timeout=120, encoding="utf-8", errors="replace",
                )
                outcome["stdout"] = proc.stdout
                outcome["stderr"] = proc.stderr
                outcome["code"] = proc.returncode
            except BaseException as exc:  # noqa: BLE001
                outcome["error"] = exc
            finally:
                outcome["done"] = True

        t = threading.Thread(target=run_node, daemon=True)
        t.start()
        deadline = time.time() + 130
        while not outcome.get("done") and time.time() < deadline:
            if events.get("start_requested") and not events.get("start_clicked"):
                events["start_clicked"] = True
                self.win.btn_exam.click()
            self.qt.processEvents()
            time.sleep(0.01)
        t.join(1)
        if "error" in outcome:
            raise outcome["error"]
        self.assertTrue(outcome.get("done"), "浏览器重测 E2E 超时")
        print(outcome.get("stdout", "").strip())
        if outcome.get("code") != 0:
            print(outcome.get("stderr", "").strip())
        self.assertEqual(outcome.get("code"), 0, "浏览器重测 E2E 失败")

        end = time.time() + 0.5
        while time.time() < end:
            self.qt.processEvents()
            time.sleep(0.01)

        # 同一 IP 只占一行，显示最后一次状态；共开始 2 次
        self.assertEqual(self.win.table.rowCount(), 1)
        self.assertEqual(self.win.service.ip_attempts.get("127.0.0.1"), 2)
        texts = [self.win.table.item(0, c).text() for c in range(5)]
        self.assertEqual(texts[:2], ["张三", "127.0.0.1"])
        self.assertEqual(texts[3], "已结束")
        self.assertEqual(texts[4], f"分数：{EXPECTED_SCORE}")

    def _run_callback_server(self, routes: dict[str, str]):
        """启动一个本地 HTTP 回调服务：POST <route> 时把 routes[route] 标记为 True。"""
        events: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                if self.path in routes:
                    key = routes[self.path]
                    events[key] = events.get(key, 0) + 1
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        base = f"http://127.0.0.1:{self.httpd.server_port}"
        urls = {name: f"{base}{route}" for route, name in routes.items()}
        return events, urls

    def _launch_edge(self) -> int:
        cdp_port = free_port()
        self.edge = subprocess.Popen(
            [
                str(EDGE), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                "--disable-features=msEdgeFirstRunExperience", f"--user-data-dir={self.edge_profile}",
                f"--remote-debugging-port={cdp_port}", "--remote-allow-origins=*", "--window-size=1280,860",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        return cdp_port

    def _run_node_script(self, script: str, args: list[str], events: dict, handlers: dict, timeout: float = 130):
        """后台跑 Node 脚本；主线程持续处理 Qt 事件，并按 handlers 响应回调事件。"""
        outcome: dict = {}

        def run_node():
            try:
                proc = subprocess.run(
                    [NODE, str(ROOT / "tests" / script), *args],
                    capture_output=True, timeout=timeout, encoding="utf-8", errors="replace",
                )
                outcome["stdout"] = proc.stdout
                outcome["stderr"] = proc.stderr
                outcome["code"] = proc.returncode
            except BaseException as exc:  # noqa: BLE001
                outcome["error"] = exc
            finally:
                outcome["done"] = True

        t = threading.Thread(target=run_node, daemon=True)
        t.start()
        handled: dict[str, int] = {k: 0 for k in handlers}
        deadline = time.time() + timeout + 10
        while not outcome.get("done") and time.time() < deadline:
            for key, fn in handlers.items():
                # 同一事件可能被触发多次（如先开始、后重新开始），每次都响应
                while handled[key] < events.get(key, 0):
                    handled[key] += 1
                    fn()
            self.qt.processEvents()
            time.sleep(0.01)
        t.join(1)
        if "error" in outcome:
            raise outcome["error"]
        self.assertTrue(outcome.get("done"), f"{script} 超时")
        print(outcome.get("stdout", "").strip())
        if outcome.get("code") != 0:
            print(outcome.get("stderr", "").strip())
        self.assertEqual(outcome.get("code"), 0, f"{script} 失败")
        end = time.time() + 0.5
        while time.time() < end:
            self.qt.processEvents()
            time.sleep(0.01)

    def test_real_browser_last_score_after_reopen(self):
        """回归：完成测试后重新打开客户端，欢迎页仍显示“上一轮得分：N 分”（由服务端握手回传）。"""
        events, urls = self._run_callback_server({"/start": "start", "/stop": "stop"})
        self.win.max_attempts_spin.setValue(1)  # 与真实使用一致：上限 1 次，交卷后次数已用完
        cdp_port = self._launch_edge()
        self._run_node_script(
            "browser_last_score_e2e.js",
            [str(cdp_port), self.html_path.as_uri(), "张三", "5", urls["start"], urls["stop"]],
            events,
            {"start": lambda: self.win.btn_exam.click(), "stop": lambda: self.win.btn_exam.click()},
        )
        # 服务端按 IP 记录了最近一次已完成测试的得分
        self.assertEqual(self.win.service.ip_last_scores.get("127.0.0.1"), EXPECTED_SCORE)
        self.assertFalse(self.win.service.state.running)

    def test_real_browser_timeout_then_retest(self):
        """超时自动结算后仍可重新测试（服务端不能把超时会话判定为无法重测）。"""
        events, urls = self._run_callback_server({"/start": "start", "/shorten": "shorten"})
        self.win.max_attempts_spin.setValue(3)
        self.win.max_minutes_spin.setValue(1)
        cdp_port = self._launch_edge()

        def shorten():
            cid = list(self.win.service.sessions)[0]
            self.win.service.sessions[cid].started_at = time.time() - 61

        self._run_node_script(
            "browser_timeout_retest_e2e.js",
            [str(cdp_port), self.html_path.as_uri(), "张三", "5", urls["start"], urls["shorten"]],
            events,
            {"start": lambda: self.win.btn_exam.click(), "shorten": shorten},
        )
        # 超时后又开始了一轮，因此该 IP 已用 2 次；会话处于答题中
        self.assertEqual(self.win.service.ip_attempts.get("127.0.0.1"), 2)
        self.assertTrue(self.win.service.state.running)
        s = list(self.win.service.sessions.values())[-1]
        self.assertFalse(s.finished)
        self.assertFalse(s.timed_out)
        self.assertIsNotNone(s.started_at)

    def test_real_browser_back_button_and_exam_end(self):
        """结果页“返回主界面”、主界面显示上轮分数、考试结束后显示“考试已结束”。"""
        events, urls = self._run_callback_server({"/start": "start", "/stop": "stop"})
        cdp_port = self._launch_edge()
        self._run_node_script(
            "browser_back_and_end_e2e.js",
            [str(cdp_port), self.html_path.as_uri(), "张三", "5", urls["start"], urls["stop"]],
            events,
            {"start": lambda: self.win.btn_exam.click(), "stop": lambda: self.win.btn_exam.click()},
        )
        # 结束时服务端应处于“已开始”状态（脚本最后又点了一次开始）
        self.assertTrue(self.win.service.state.running)
        self.assertFalse(self.win.btn_exam.text() == "开始考试")

    def test_real_browser_explanation_after_exam(self):
        """考试结束后查看解析：进行中不显示入口；结束后可看题目、答案正误与解析。"""
        events, urls = self._run_callback_server({"/start": "start", "/stop": "stop"})
        self.win.explain_check.setChecked(True)
        cdp_port = self._launch_edge()
        self._run_node_script(
            "browser_explanation_e2e.js",
            [str(cdp_port), self.html_path.as_uri(), "张三", "5", urls["start"], urls["stop"]],
            events,
            {"start": lambda: self.win.btn_exam.click(), "stop": lambda: self.win.btn_exam.click()},
        )
        self.assertFalse(self.win.service.state.running)
        s = list(self.win.service.sessions.values())[-1]
        self.assertTrue(s.finished)
        self.assertEqual(s.score, EXPECTED_SCORE)

    def test_real_browser_explanation_before_exam_start(self):
        """回归：已开启“考试结束后查看解析”，但老师尚未点“开始考试”——客户端不显示入口、直连服务端也拒绝。

        开始本轮并交卷（进行中仍拒绝）→ 老师停止本轮后才出现入口并可查看；
        刷新重连后入口仍在，且打乱模式下解析题序与本轮一致。
        """
        from app.client_builder import client_expected_hash

        events, urls = self._run_callback_server({"/start": "start", "/stop": "stop"})
        self.win.explain_check.setChecked(True)
        self.win.shuffle_check.setChecked(True)
        cdp_port = self._launch_edge()
        self._run_node_script(
            "browser_explanation_before_exam_e2e.js",
            [
                str(cdp_port), self.html_path.as_uri(), "张三", "5",
                f"ws://127.0.0.1:{self.port}", client_expected_hash(), urls["start"], urls["stop"],
            ],
            events,
            {"start": lambda: self.win.btn_exam.click(), "stop": lambda: self.win.btn_exam.click()},
        )
        self.assertTrue(self.win.service.state.has_started)
        self.assertFalse(self.win.service.state.running)

    def test_real_browser_explanation_when_attempts_exhausted(self):
        """次数用完且最后作答已提交：教师未停考也能在结果页/欢迎页/刷新后查看解析，作答中隐藏。"""
        events, urls = self._run_callback_server({"/start": "start"})
        self.win.max_attempts_spin.setValue(1)
        self.assertFalse(self.win.explain_check.isChecked())
        self.win.explain_exhausted_check.setChecked(True)
        cdp_port = self._launch_edge()
        self._run_node_script(
            "browser_explanation_exhausted_e2e.js",
            [str(cdp_port), self.html_path.as_uri(), "张三", "5", urls["start"]],
            events,
            {"start": lambda: self.win.btn_exam.click()},
        )
        # 脚本结束时教师尚未停考：服务端仍在进行中，最后一次已交卷且次数已用完
        self.assertTrue(self.win.service.state.running)
        self.assertEqual(self.win.service.ip_attempts.get("127.0.0.1"), 1)
        self.assertEqual(self.win.service.remaining_attempts("127.0.0.1"), 0)
        # 刷新页面会新建会话（旧会话已交卷，不继承进度）：原始作答会话应已交卷且计满次数
        finished = [s for s in self.win.service.sessions.values() if s.finished]
        self.assertEqual(len(finished), 1)
        s = finished[0]
        self.assertTrue(s.attempt_counted)
        self.assertEqual(s.score, EXPECTED_SCORE)
        self.assertEqual(s.name, "张三")
        self.assertFalse(self.win.service.state.show_explanation)
        self.assertTrue(self.win.service.state.show_explanation_when_attempts_exhausted)
        # 正常收尾：主线程停止考试
        self.win.btn_exam.click()

    def test_real_browser_shuffle_and_exhausted_restart(self):
        """打乱出题顺序（题号仍 1..N 递增）+ 次数用完后重开客户端不再计时。"""
        events: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                if self.path == "/start":
                    events["start_requested"] = True
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        # 上限 1 次（答完即用完）、开启打乱、限时 3 分钟便于观察倒计时
        self.win.max_attempts_spin.setValue(1)
        self.win.max_minutes_spin.setValue(3)
        self.win.shuffle_check.setChecked(True)
        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        callback_url = f"http://127.0.0.1:{self.httpd.server_port}/start"

        cdp_port = free_port()
        self.edge = subprocess.Popen(
            [
                str(EDGE), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                "--disable-features=msEdgeFirstRunExperience", f"--user-data-dir={self.edge_profile}",
                f"--remote-debugging-port={cdp_port}", "--remote-allow-origins=*", "--window-size=1280,860",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        outcome: dict = {}

        def run_node():
            try:
                proc = subprocess.run(
                    [NODE, str(ROOT / "tests" / "browser_order_and_exhaust_e2e.js"), str(cdp_port),
                     self.html_path.as_uri(), "张三", "5", callback_url],
                    capture_output=True, timeout=120, encoding="utf-8", errors="replace",
                )
                outcome["stdout"] = proc.stdout
                outcome["stderr"] = proc.stderr
                outcome["code"] = proc.returncode
            except BaseException as exc:  # noqa: BLE001
                outcome["error"] = exc
            finally:
                outcome["done"] = True

        t = threading.Thread(target=run_node, daemon=True)
        t.start()
        deadline = time.time() + 130
        while not outcome.get("done") and time.time() < deadline:
            if events.get("start_requested") and not events.get("start_clicked"):
                events["start_clicked"] = True
                self.win.btn_exam.click()
            self.qt.processEvents()
            time.sleep(0.01)
        t.join(1)
        if "error" in outcome:
            raise outcome["error"]
        self.assertTrue(outcome.get("done"), "浏览器乱序/次数耗尽 E2E 超时")
        print(outcome.get("stdout", "").strip())
        if outcome.get("code") != 0:
            print(outcome.get("stderr", "").strip())
        self.assertEqual(outcome.get("code"), 0, "浏览器乱序/次数耗尽 E2E 失败")

        end = time.time() + 0.5
        while time.time() < end:
            self.qt.processEvents()
            time.sleep(0.01)

        # 服务端侧：只消耗 1 次；刷新后新连接从握手就知道次数用完，不会再发起请求
        # （因此既没有新的开始时刻，也不会被服务端计时）
        self.assertEqual(self.win.service.ip_attempts.get("127.0.0.1"), 1)
        sessions = list(self.win.service.sessions.values())
        self.assertEqual(len(sessions), 2)
        for s in sessions:
            if s.finished:
                continue
            self.assertIsNone(s.started_at, s.as_dict())
            self.assertFalse(s.attempt_counted)
            self.assertFalse(s.rejected)  # 握手阶段就置灰，未走到被拒分支
            self.assertIsNone(self.win.service.remaining_seconds(s, time.time()))
        # 服务端表格合并为一行，显示最后状态
        self.assertEqual(self.win.table.rowCount(), 1)

    def test_real_browser_integrity_tamper_then_disable(self):
        """真实浏览器：先输入姓名 → 再上报姓名+哈希；篡改页面被拒、提示并断开、不重连；
        本轮被封禁的 IP 再次打开页面时显示“此ip因篡改客户端被封禁 / 请联系老师”；关闭校验并开始新一轮后放行。"""
        from app.client_builder import build_client_html, client_template_path, client_expected_hash, canonical_client_html

        # 生成一份被篡改的客户端（改了可见文案 → 哈希与服务端期望不一致；地址字段仍正常）
        html = build_client_html(client_template_path().read_text(encoding="utf-8"), f"ws://127.0.0.1:{self.port}")
        tampered = html.replace("考试未开始", "考试开始（已被修改）", 1)
        self.assertNotEqual(canonical_client_html(tampered), canonical_client_html(html))
        self.assertNotEqual(canonical_client_html(tampered), client_expected_hash())
        tampered_dir = Path(self.tmp.name) / "tampered"
        tampered_dir.mkdir()
        tampered_path = tampered_dir / "client_tampered.html"
        tampered_path.write_text(tampered, encoding="utf-8")

        events: dict = {}

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                if self.path == "/disable":
                    events["disable_requested"] = True
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

            def log_message(self, *args):
                pass

        self.httpd = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()
        callback_url = f"http://127.0.0.1:{self.httpd.server_port}/disable"

        # 默认配置：完整性校验开启 + 检测到篡改单轮考试禁止再次连接
        self.assertTrue(self.win.integrity_check.isChecked())
        self.assertTrue(self.win.block_tampered_check.isChecked())
        self.assertTrue(self.win.service.verify_active())

        cdp_port = free_port()
        self.edge = subprocess.Popen(
            [
                str(EDGE), "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                "--disable-features=msEdgeFirstRunExperience", f"--user-data-dir={self.edge_profile}",
                f"--remote-debugging-port={cdp_port}", "--remote-allow-origins=*", "--window-size=1280,860",
                "about:blank",
            ],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )

        outcome: dict = {}
        STUDENT = "篡改同学"

        def run_node():
            try:
                proc = subprocess.run(
                    [NODE, str(ROOT / "tests" / "browser_integrity_e2e.js"), str(cdp_port),
                     tampered_path.as_uri(), STUDENT, callback_url, client_expected_hash()],
                    capture_output=True, timeout=120, encoding="utf-8", errors="replace",
                )
                outcome["stdout"] = proc.stdout
                outcome["stderr"] = proc.stderr
                outcome["code"] = proc.returncode
            except BaseException as exc:  # noqa: BLE001
                outcome["error"] = exc
            finally:
                outcome["done"] = True

        t = threading.Thread(target=run_node, daemon=True)
        t.start()
        deadline = time.time() + 130
        while not outcome.get("done") and time.time() < deadline:
            if events.get("disable_requested") and not events.get("disable_clicked"):
                events["disable_clicked"] = True
                # 阶段 1 结束时的服务端状态：篡改者姓名已保存、该 IP 已记入本轮封锁名单
                svc = self.win.service
                events["blocked_before_disable"] = set(svc.ip_tamper_blocked)
                first = list(svc.sessions.values())[0]
                events["first_snapshot"] = (first.name, first.tampered, first.connected, first.verified, first.attempt_counted)
                events["sessions_before_disable"] = [
                    (x.name, x.tampered, x.connected, x.attempt_counted) for x in svc.sessions.values()
                ]
                events["integrity_before_disable"] = self.win._grade_records()[0].integrity
                self.win.refresh_table()
                events["table_before_disable"] = [self.win.table.item(0, c).text() for c in range(5)]
                # 老师关闭“是否开启客户端完整性校验”并开始新一轮考试
                self.win.integrity_check.setChecked(False)
                self.win.btn_exam.click()
            self.qt.processEvents()
            time.sleep(0.01)
        t.join(1)
        if "error" in outcome:
            raise outcome["error"]
        self.assertTrue(outcome.get("done"), "浏览器完整性 E2E 超时")
        print(outcome.get("stdout", "").strip())
        if outcome.get("code") != 0:
            print(outcome.get("stderr", "").strip())
        self.assertEqual(outcome.get("code"), 0, "浏览器完整性 E2E 失败")
        self.assertIn("ALL_INTEGRITY_BROWSER_CHECKS_PASSED", outcome.get("stdout", ""))

        end = time.time() + 0.5
        while time.time() < end:
            self.qt.processEvents()
            time.sleep(0.01)

        # 阶段 1：篡改连接被拒断开；姓名在哈希校验失败前已保存；该 IP 本轮被封锁；列表/导出显示姓名与“检测到篡改”
        self.assertIn("127.0.0.1", events["blocked_before_disable"])
        self.assertEqual(events["first_snapshot"], (STUDENT, True, False, False, False))
        # 阶段 1b 的封禁重连会话也：姓名已保存、被标记篡改、已断开、没有计次
        self.assertEqual(
            events["sessions_before_disable"],
            [(STUDENT, True, False, False), (STUDENT, True, False, False)],
        )
        self.assertEqual(events["integrity_before_disable"], "检测到篡改")
        self.assertEqual(events["table_before_disable"][0], STUDENT)
        self.assertEqual(events["table_before_disable"][3], "检测到篡改")
        self.assertEqual(events["table_before_disable"][4], "—")
        # 本轮没有消耗任何测试次数
        self.assertEqual(self.win.service.ip_attempts.get("127.0.0.1", 0), 1)  # 仅阶段 2 关闭校验后开始的那一次

        # 阶段 2：关闭校验并开始新一轮后，同一篡改页面正常握手、拿到第 1 题；导出“客户端完整性校验”为“未开启校验”
        svc = self.win.service
        self.assertFalse(self.win.integrity_check.isChecked())
        self.assertFalse(svc.verify_active())
        s2 = list(svc.sessions.values())[-1]
        self.assertEqual(s2.name, STUDENT)
        self.assertFalse(s2.tampered)
        self.assertFalse(s2.verified)
        self.assertTrue(s2.connected)
        self.assertTrue(s2.attempt_counted)
        self.assertEqual(s2.current_index, 1)
        self.assertEqual(svc.ip_tamper_blocked, set())
        all_sessions = list(svc.sessions.values())
        self.assertEqual(len(all_sessions), 3)   # 阶段 1 篡改 + 阶段 1b 封禁重连 + 阶段 2 放行后连接
        self.assertEqual(sum(1 for x in all_sessions if x.tampered), 2)
        self.assertFalse(any(x.attempt_counted for x in all_sessions[:2]))
        rec = self.win._grade_records()[0]
        self.assertEqual((rec.ip, rec.name, rec.integrity), ("127.0.0.1", STUDENT, "未开启校验"))
        self.assertGreaterEqual(len(self.win._questions), 1)


if __name__ == "__main__":
    unittest.main()
