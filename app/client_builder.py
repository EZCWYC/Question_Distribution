"""把单文件 HTML 模板注入服务端地址与端口，生成可直接分发的客户端。

同时提供客户端完整性校验所需的“规范化哈希”：
- 客户端启动时对自身 HTML（浏览器 DOM 序列化结果）去掉 var WS_URL 的地址值后求 SHA-256，随 hello 上报；
- 服务端对当前模板做同样处理（注入一个占位地址 → 规范化）得到期望哈希，两者不一致即判定被篡改。
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

from .paths import app_dir, generated_dir

TEMPLATE_NAME = "client_template.html"

# 规范化时用于占位的地址：任何合法 ws:// 地址在去掉地址值后都得到同一结果
_PLACEHOLDER_WS = "ws://hash-placeholder:1"
_HASH_MARKER = 'var WS_URL = "'


def canonical_client_html(html: str) -> str:
    """把 HTML 规范化成哈希输入文本：去掉 WS_URL 的地址值、统一换行为 \\n、去掉末尾空白。

    与客户端脚本里的 canonicalClientSource() 规则完全一致。
    客户端读的是 document.documentElement.outerHTML（从 <html> 开始、不含 DOCTYPE），
    所以这里也先截掉 DOCTYPE 之前的头部，保证两边哈希的是同一段文本。
    """
    at = html.find(_HASH_MARKER)
    if at >= 0:
        start = at + len(_HASH_MARKER)
        end = html.find('";', start)
        if end >= 0:
            # 去掉地址值与右引号，只保留左引号与分号：var WS_URL = ";
            html = html[:start] + html[end + 1:]
    html = html.replace("\r\n", "\n").replace("\r", "\n")
    root = html.find("<html")
    if root >= 0:
        html = html[root:]
    return html.rstrip()


def client_expected_hash(template: str | None = None) -> str:
    """服务端期望的客户端哈希：由模板生成（任意地址）后规范化，再求 SHA-256 十六进制。"""
    if template is None:
        template = client_template_path().read_text(encoding="utf-8")
    html = build_client_html(template, _PLACEHOLDER_WS)
    return hashlib.sha256(canonical_client_html(html).encode("utf-8")).hexdigest()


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
