"""由服务端直接生成“单文件客户端 exe”：把生成的 HTML 内嵌到桌面客户端 stub 末尾。

格式（客户端 C# 程序启动时读取自身末尾）：
    [stub exe 原始字节][UTF-8 HTML 字节][8 字节小端 HTML 长度]["QDEMBEDHTML00001"]
这样每个 IP/端口生成一个独立 exe，学生双击即可，无需额外 HTML 或浏览器。
"""
from __future__ import annotations

import struct
from pathlib import Path

from .client_builder import (
    _safe_filename,
    build_client_html,
    client_template_path,
)
from .paths import app_dir, generated_dir, resource_path

EMBED_MAGIC = b"QDEMBEDHTML00001"
FOOTER_SIZE = 8 + len(EMBED_MAGIC)


class ClientStubMissing(RuntimeError):
    """找不到桌面客户端 stub（QuestionDistributionClient.exe）。"""


def client_stub_path() -> Path:
    """定位桌面客户端 stub：
    1. 打包后的服务端内嵌资源 stub/QuestionDistributionClient.exe；
    2. 源码运行时内部构建产物 native_client/bin/QuestionDistributionClient.exe（先运行 build_client.bat）。
    """
    candidates = [resource_path("stub/QuestionDistributionClient.exe")]
    candidates.extend([
        app_dir() / "native_client" / "bin" / "QuestionDistributionClient.exe",
        resource_path("native_client/bin/QuestionDistributionClient.exe"),
    ])
    for p in candidates:
        try:
            if p.is_file():
                return p
        except OSError:
            continue
    raise ClientStubMissing(
        "找不到桌面客户端模板 QuestionDistributionClient.exe，请先执行 build_client.bat 构建，"
        "或使用完整发行包中的服务端程序。"
    )


def build_embedded_client_bytes(stub_bytes: bytes, html: str) -> bytes:
    """把 HTML 追加内嵌到 stub exe 字节后，返回最终单文件客户端 exe 的字节。"""
    if not stub_bytes.startswith(b"MZ"):
        raise ValueError("客户端模板不是有效的 Windows exe")
    if len(stub_bytes) >= FOOTER_SIZE and stub_bytes[-len(EMBED_MAGIC):] == EMBED_MAGIC:
        raise ValueError("客户端模板不能已经是内嵌了 HTML 的成品客户端")
    html_bytes = html.encode("utf-8")
    if not html_bytes:
        raise ValueError("客户端 HTML 不能为空")
    return stub_bytes + html_bytes + struct.pack("<Q", len(html_bytes)) + EMBED_MAGIC


def read_embedded_html(exe_path: str | Path) -> str | None:
    """读取客户端 exe 末尾内嵌的 HTML；不是带内嵌格式的 exe 时返回 None。"""
    data = Path(exe_path).read_bytes()
    if len(data) < FOOTER_SIZE:
        return None
    footer = data[-FOOTER_SIZE:]
    if footer[8:] != EMBED_MAGIC:
        return None
    length = struct.unpack("<Q", footer[:8])[0]
    if length <= 0 or length > len(data) - FOOTER_SIZE:
        return None
    html_bytes = data[len(data) - FOOTER_SIZE - length: len(data) - FOOTER_SIZE]
    try:
        return html_bytes.decode("utf-8")
    except UnicodeDecodeError:
        return None


def generate_client_exe(
    ip: str,
    port: int,
    out_dir: str | Path | None = None,
    stub_path: str | Path | None = None,
) -> Path:
    """服务端直接生成内嵌当前服务器地址的客户端 exe（沿用客户端 HTML 的模板/哈希规则）。"""
    ws_url = f"ws://{ip}:{int(port)}"
    template = client_template_path().read_text(encoding="utf-8")
    html = build_client_html(template, ws_url)
    stub = Path(stub_path) if stub_path is not None else client_stub_path()
    try:
        stub_bytes = stub.read_bytes()
    except OSError as exc:
        raise ClientStubMissing(f"无法读取桌面客户端模板 {stub}：{exc}") from exc
    exe_bytes = build_embedded_client_bytes(stub_bytes, html)
    target_dir = Path(out_dir) if out_dir is not None else generated_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    base = _safe_filename(ip, port)
    target = target_dir / (base[:-5] + ".exe" if base.lower().endswith(".html") else base + ".exe")
    tmp = target.with_suffix(target.suffix + ".tmp")
    tmp.write_bytes(exe_bytes)
    tmp.replace(target)
    return target
