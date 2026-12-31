"""把单文件 HTML 模板注入服务端地址与端口，生成可直接分发的客户端。

同时提供客户端完整性校验所需的哈希：
- 客户端启动时对自身完整 HTML（含注入的 var WS_URL 服务器地址/端口字段，仅统一换行/浏览器尾部空白）求 SHA-256，随 hello 上报；
- 服务端按 hello 上报的 ws_url（客户端 HTML 中的服务器地址字段）用当前模板现算期望哈希并比对，
  不再去掉地址字段、也不写死固定哈希；任何脚本/样式/页面结构改动都会导致哈希不一致。
"""
from __future__ import annotations

import hashlib
import json
import re
from functools import lru_cache
from pathlib import Path
from typing import Callable

from .paths import app_dir, generated_dir

TEMPLATE_NAME = "client_template.html"
# 未显式提供 ws_url 时的默认地址（仅用于兼容旧测试/默认哈希；实际校验由 hello 上报的 ws_url 决定）
DEFAULT_CLIENT_WS_URL = "ws://127.0.0.1:7891"


def canonical_client_html(html: str) -> str:
    """把 HTML 规范化成哈希输入文本：保留 WS_URL 的地址字段，仅统一换行为 \\n、去掉末尾空白。

    与客户端脚本里的 canonicalClientSource() 规则完全一致。
    客户端读的是 document.documentElement.outerHTML（从 <html> 开始、不含 DOCTYPE），
    所以这里也先截掉 DOCTYPE 之前的头部，保证两边哈希的是同一段文本。
    """
    html = html.replace("\r\n", "\n").replace("\r", "\n")
    root = html.find("<html")
    if root >= 0:
        html = html[root:]
    return html.rstrip()


def client_expected_hash(ws_url: str = DEFAULT_CLIENT_WS_URL, template: str | None = None) -> str:
    """按客户端 HTML 中的服务器地址字段 ws_url 现算期望哈希（包含 IP/端口字段）。

    与生成该地址的客户端 HTML 规范化后求 SHA-256 完全一致；不同地址/端口生成的客户端哈希不同。
    """
    if template is None:
        template = client_template_path().read_text(encoding="utf-8")
    html = build_client_html(template, ws_url or DEFAULT_CLIENT_WS_URL)
    return hashlib.sha256(canonical_client_html(html).encode("utf-8")).hexdigest()


def make_expected_hash_provider(template: str | None = None) -> Callable[[str], str]:
    """返回服务端按客户端上报的 ws_url 现算期望哈希的缓存函数。

    ws_url 为空时使用默认地址（兼容不发送 ws_url 的旧测试载荷）；真实客户端始终发送自身 WS_URL。
    """
    template_text = template
    if template_text is None:
        template_text = client_template_path().read_text(encoding="utf-8")

    @lru_cache(maxsize=64)
    def _hash_for(url: str) -> str:
        return client_expected_hash(url or DEFAULT_CLIENT_WS_URL, template_text)

    def provider(ws_url: str = "") -> str:
        return _hash_for(ws_url or DEFAULT_CLIENT_WS_URL)

    return provider


def client_template_path() -> Path:
    """模板位置：源码在 app/ 下；PyInstaller 打包后位于 _MEIPASS/app 下。"""
    from .paths import resource_path

    candidate = app_dir() / "app" / TEMPLATE_NAME
    if candidate.is_file():
        return candidate
    frozen = resource_path(f"app/{TEMPLATE_NAME}")
    if frozen.is_file():
        return frozen
    raise FileNotFoundError(f"找不到客户端模板：{candidate}")


def _safe_filename(ip: str, port: int) -> str:
    safe_ip = re.sub(r"[^0-9A-Za-z._-]", "_", ip) or "server"
    return f"client_{safe_ip}_{int(port)}.html"


def build_client_html(template: str, ws_url: str) -> str:
    """注入 WS_URL；占位符必须恰好出现一次。"""
    if not ws_url.startswith("ws://"):
        raise ValueError("ws_url 必须以 ws:// 开头")
    ws_literal = json.dumps(ws_url, ensure_ascii=False)
    if template.count("__WS_URL__") != 1:
        raise ValueError("客户端模板中的占位符 __WS_URL__ 应恰好出现一次")
    # 生成的 HTML 统一用 \n 换行（写入时不转换），与浏览器 DOM 序列化的换行一致
    template = template.replace("\r\n", "\n").replace("\r", "\n")
    return template.replace("__WS_URL__", ws_literal)


def generate_client(ip: str, port: int, out_dir: str | Path | None = None) -> Path:
    """生成客户端 HTML 并返回其路径。文件名带上 IP 与端口，便于区分。"""
    template = client_template_path().read_text(encoding="utf-8")
    html = build_client_html(template, f"ws://{ip}:{int(port)}")
    target_dir = Path(out_dir) if out_dir is not None else generated_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / _safe_filename(ip, port)
    # newline="\n"：不做 Windows 的 \r\n 转换，生成文件与规范化哈希的输入保持同一套换行
    with open(target, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(html)
    return target


def read_ws_url(html_path: str | Path) -> str:
    """从生成结果中读回注入的 WS_URL（供测试与自检使用）。"""
    text = Path(html_path).read_text(encoding="utf-8")
    m = re.search(r"var WS_URL = (\"[^\"]+\");", text)
    if not m:
        raise ValueError("生成结果中未找到 WS_URL")
    return json.loads(m.group(1))
