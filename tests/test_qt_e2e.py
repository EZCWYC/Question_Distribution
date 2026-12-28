"""Qt 传输层 + 真实 WebSocket 端到端测试（不弹窗，可离屏运行）。

运行：set QT_QPA_PLATFORM=offscreen && python -m unittest tests.test_qt_e2e -v
"""
from __future__ import annotations

import json
import os
import queue
import socket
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

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication
from websockets.sync.client import connect

from app.client_builder import client_expected_hash
from app.config import load_config
from app.questions import load_questions
from app.ui import MainWindow

QUESTION_FILE = ROOT / "questions" / "信息技术基础(样例题目).json"


def hello_payload() -> dict:
    """带客户端自身哈希的 hello（真实客户端会先对自身 HTML 求哈希再上报）。"""
    return {"type": "hello", "client_hash": client_expected_hash()}


def free_port() -> int:
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class QtE2ETests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.qt = QApplication.instance() or QApplication([sys.argv[0]])

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cfg_path = Path(self.tmp.name) / "config.json"
        self.port = free_port()
        cfg_files = [str(QUESTION_FILE.resolve())]
        self.cfg_path.write_text(json.dumps({
            "lan_ip": "127.0.0.1", "port": self.port, "points_per_question": 5,
            "files": cfg_files, "active_file": cfg_files[0], "initialized": True,
        }, ensure_ascii=False), encoding="utf-8")
        self.win = MainWindow(config_path=self.cfg_path, auto_start=False)
        self.win.port_spin.setValue(self.port)
        self.assertTrue(self.win.start_server(initial_error_ok=True))
        self.assertEqual(self.win.bridge.port(), self.port)
        self.assertEqual(len(self.win._questions), 5)

    def tearDown(self):
        self.win.bridge.stop()
        self.win.close()
        self.win.deleteLater()
        self.qt.processEvents()
        self.tmp.cleanup()

    # ---- 在主线程执行命令的小执行器 ----
    def _run_in_main(self, fn):
        box = {}
        done = threading.Event()

        def wrapper():
            try:
                box["value"] = fn()
            except BaseException as exc:  # noqa: BLE001
                box["error"] = exc
            finally:
                done.set()

        self._commands.put(wrapper)
        done.wait(5)
        if "error" in box:
            raise box["error"]
        return box.get("value")

    def _pump(self):
        try:
            fn = self._commands.get_nowait()
        except queue.Empty:
            return
        fn()

    @staticmethod
    def _recv_type(ws, want: str, timeout: float = 5):
        """读取消息直到拿到指定 type（忽略服务端主动推送的 exam_started 等广播）。"""
        msg = {}
        for _ in range(10):
            msg = json.loads(ws.recv(timeout=timeout))
            if msg.get("type") == want:
                return msg
        raise AssertionError(f"没有收到 {want} 类型的消息，最后一条：{msg}")

    def test_full_exam_flow_and_port_restart(self):
        self._commands: queue.Queue = queue.Queue()
        timer = QTimer()
        timer.timeout.connect(self._pump)
        timer.start(10)

        errors: list[BaseException] = []
        log: list[str] = []

        def worker():
            try:
                with connect(f"ws://127.0.0.1:{self.port}", open_timeout=5) as ws:
                    ws.send(json.dumps(hello_payload()))
                    hs = json.loads(ws.recv(timeout=5))
                    assert hs["type"] == "handshake" and hs["client_ip"] == "127.0.0.1", hs
                    log.append("handshake ok")

                    ws.send(json.dumps({"type": "get_count"}))
                    assert self._recv_type(ws, "error") == {"type": "error", "message": "考试未开始"}
                    ws.send(json.dumps({"type": "get_question", "index": 1}))
                    assert self._recv_type(ws, "error") == {"type": "error", "message": "考试未开始"}
                    log.append("locked before start ok")

                    self._run_in_main(lambda: self.win.btn_exam.click())
                    self.assertTrue(self._run_in_main(lambda: self.win.service.state.running))

                    ws.send(json.dumps({"type": "get_count"}))
                    count = self._recv_type(ws, "question_count")
                    assert count["total"] == 5, count
                    ws.send(json.dumps({"type": "set_name", "name": "张三"}))
                    assert self._recv_type(ws, "name_ack")["type"] == "name_ack"

                    answers = []
                    for i in range(1, 6):
                        ws.send(json.dumps({"type": "get_question", "index": i}))
                        msg = self._recv_type(ws, "question")
                        assert msg["type"] == "question" and msg["index"] == i and msg["total"] == 5, msg
                        q = msg["question"]
                        assert set(q) == {"id", "question", "options"}, q
                        assert "answer" not in json.dumps(msg, ensure_ascii=False)
                        answers.append({"id": q["id"], "answer": q["options"][0]})
                    log.append("5 questions no-answer ok")

                    # 中途检查服务端实时状态
                    row = self._run_in_main(self._row_values)
                    assert row[0] == "张三" and row[1] == "127.0.0.1" and row[2] == "5/5" and row[3] == "答题中", row
                    log.append(f"live row mid-exam: {row}")

                    payload = {"type": "submit", "name": "张三", "ip": "127.0.0.1", "elapsed_ms": 4210,
                               "elapsed_seconds": 4.2, "submitted_at": "2026-01-01T00:00:00Z", "answers": answers}
                    ws.send(json.dumps(payload, ensure_ascii=False))
                    res = self._recv_type(ws, "result")
                    assert res["type"] == "result" and res["total"] == 5 and res["score"] == res["correct"] * 5, res
                    assert res["message"] == "测试结束" and res["elapsed_ms"] == 4210 and res["name"] == "张三", res
                    log.append(f"result ok: {res}")

                    row = self._run_in_main(self._row_values)
                    assert row[0] == "张三" and row[2] == "5/5" and row[3] == "已结束" and row[4] == f"分数：{res['score']}", row
                    log.append(f"live row finished: {row}")

                    # 重复提交
                    ws.send(json.dumps(payload, ensure_ascii=False))
                    again = self._recv_type(ws, "error")
                    assert again["type"] == "error", again

                    # 下一题越界
                    ws.send(json.dumps({"type": "get_question", "index": 99}))
                    assert self._recv_type(ws, "error")["type"] == "error"

                    # 非法 JSON 不崩溃
                    ws.send("{not json")
                    bad = self._recv_type(ws, "error")
                    assert bad["type"] == "error" and "JSON" in bad["message"], bad
                    log.append("invalid json guarded")

                    # 切换端口：考试重置，新端口可连
                    new_port = free_port()
                    self._run_in_main(lambda: (self.win.port_spin.setValue(new_port), self.win.btn_apply_port.click()))
                    assert self._run_in_main(lambda: self.win.bridge.port()) == new_port
                    assert not self._run_in_main(lambda: self.win.service.state.running)
                    cfg = load_config(self.cfg_path)
                    assert cfg["port"] == new_port, cfg
                    log.append(f"port switched to {new_port}")

                # 旧连接已断开，行状态变为已断开
                time.sleep(0.2)
                self.qt.processEvents()
                row = self._run_in_main(lambda: self._row_values("first"))
                assert row[3] == "已结束" and row[4] == "分数：20", row
                self.assertFalse(self._run_in_main(lambda: self.win.service.sessions[list(self.win.service.sessions)[0]].connected))
                log.append(f"port switch reset/disconnect reflected: {row}")

                with connect(f"ws://127.0.0.1:{new_port}", open_timeout=5) as ws2:
                    ws2.send(json.dumps(hello_payload()))
                    hs2 = self._recv_type(ws2, "handshake")
                    assert hs2["type"] == "handshake", hs2
                    ws2.send(json.dumps({"type": "get_question", "index": 1}))
                    assert self._recv_type(ws2, "error") == {"type": "error", "message": "考试未开始"}
                log.append("new port connected & locked ok")
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                self._run_in_main(lambda: None)
                self._done.set()

        self._done = threading.Event()
        t = threading.Thread(target=worker, daemon=True)
        t.start()
        deadline = time.time() + 25
        while not self._done.is_set() and time.time() < deadline:
            self.qt.processEvents()
            time.sleep(0.01)
        timer.stop()
        t.join(1)
        if errors:
            raise errors[0]
        self.assertTrue(self._done.is_set(), "E2E 超时")
        print("\n".join(log))

    def _row_values(self, which: str = "first") -> list[str]:
        cid = list(self.win.service.sessions)[0 if which == "first" else -1]
        row = self.win._row_ids.index(cid)
        return [self.win.table.item(row, c).text() for c in range(5)]


if __name__ == "__main__":
    unittest.main()
