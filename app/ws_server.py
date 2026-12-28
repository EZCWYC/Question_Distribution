"""Qt WebSocket 传输层：管理 QWebSocketServer 与客户端连接。"""
from __future__ import annotations

import json
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QHostAddress
from PySide6.QtWebSockets import QWebSocket, QWebSocketProtocol, QWebSocketServer


class WebSocketBridge(QObject):
    """把 QWebSocketServer 的底层事件转成 Qt 信号，交给窗口/服务层处理。"""

    clientConnected = Signal(str, str)          # client_id, ip
    clientDisconnected = Signal(str)            # client_id
    messageReceived = Signal(str, str, object)  # client_id, ip, parsed JSON
    protocolError = Signal(str, str)            # client_id, 错误描述

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._server: QWebSocketServer | None = None
        self._clients: dict[str, QWebSocket] = {}
        self._counter = 0

    # ---------- 监听生命周期 ----------

    def start(self, port: int) -> tuple[bool, str]:
        """在 AnyIPv4 上监听指定端口；port=0 表示由系统分配空闲端口。"""
        self._close_listener()
        srv = QWebSocketServer("ExamDistributionServer", QWebSocketServer.NonSecureMode, self)
        if not srv.listen(QHostAddress(QHostAddress.AnyIPv4), int(port)):
            err = srv.errorString() or "未知错误"
            srv.deleteLater()
            return False, err
        self._server = srv
        srv.newConnection.connect(self._on_new_connection)
        return True, ""

    def _close_listener(self) -> None:
        if self._server is not None:
            srv = self._server
            self._server = None
            try:
                srv.newConnection.disconnect(self._on_new_connection)
            except (RuntimeError, TypeError):
                pass
            srv.close()
            srv.deleteLater()

    def stop(self) -> None:
        """停止监听并断开所有客户端。"""
        self._close_listener()
        for sock in list(self._clients.values()):
            try:
                sock.close()
            except RuntimeError:
                pass
        self._clients.clear()

    def is_listening(self) -> bool:
        return self._server is not None and self._server.isListening()

    def port(self) -> int:
        return int(self._server.serverPort()) if self._server is not None else 0

    # ---------- 连接事件 ----------

    def _on_new_connection(self) -> None:
        if self._server is None:
            return
        while self._server.hasPendingConnections():
            sock = self._server.nextPendingConnection()
            if sock is None:
                break
            self._counter += 1
            cid = f"c{self._counter}"
            self._clients[cid] = sock
            ip = self._normalize_ip(sock.peerAddress())
            sock.textMessageReceived.connect(lambda text, cid=cid: self._on_text(cid, text))
            sock.disconnected.connect(lambda cid=cid: self._on_disconnected(cid))
            sock.binaryMessageReceived.connect(lambda _data, cid=cid: self._on_binary(cid))
            self.clientConnected.emit(cid, ip)

    def _on_text(self, cid: str, text: str) -> None:
        try:
            data: Any = json.loads(text)
        except ValueError:
            self.protocolError.emit(cid, "消息不是合法的 JSON")
            self.send_json(cid, {"type": "error", "message": "消息格式错误：不是合法的 JSON"})
            return
        self.messageReceived.emit(cid, self._ip_of(cid), data)

    def _on_binary(self, cid: str) -> None:
        self.protocolError.emit(cid, "收到二进制消息")
        self.send_json(cid, {"type": "error", "message": "仅支持文本 JSON 消息"})

    def _on_disconnected(self, cid: str) -> None:
        sock = self._clients.pop(cid, None)
        if sock is not None:
            sock.deleteLater()
        self.clientDisconnected.emit(cid)

    # ---------- 辅助 ----------

    @staticmethod
    def _normalize_ip(addr: QHostAddress) -> str:
        text = addr.toString() if addr is not None else ""
        if text.startswith("::ffff:"):
            text = text[7:]
        return text or "未知"

    def _ip_of(self, cid: str) -> str:
        sock = self._clients.get(cid)
        if sock is None:
            return "未知"
        return self._normalize_ip(sock.peerAddress())

    def send_json(self, cid: str, payload: dict[str, Any]) -> bool:
        sock = self._clients.get(cid)
        if sock is None:
            return False
        try:
            sock.sendTextMessage(json.dumps(payload, ensure_ascii=False))
        except RuntimeError:
            return False
        return True

    def close_client(self, cid: str, code: int = 1008, reason: str = "client_tampered") -> bool:
        """向指定客户端发送 WebSocket 关闭帧并断开（已排队的文本消息会先发出）。"""
        sock = self._clients.get(cid)
        if sock is None:
            return False
        try:
            sock.close(QWebSocketProtocol.CloseCode(code), reason)
        except (RuntimeError, TypeError, ValueError):
            return False
        return True

    def broadcast_json(self, payload: dict[str, Any]) -> int:
        """向所有当前连接的客户端发送同一条 JSON 消息，返回成功发送的数量。"""
        text = json.dumps(payload, ensure_ascii=False)
        sent = 0
        for sock in list(self._clients.values()):
            try:
                sock.sendTextMessage(text)
                sent += 1
            except RuntimeError:
                pass
        return sent

    def close_all(self) -> None:
        self.stop()
