"""把单文件 HTML 模板注入服务端地址与端口，生成可直接分发的客户端。"""
from __future__ import annotations

import json
import re
from pathlib import Path

from .paths import app_dir, generated_dir

TEMPLATE_NAME = "client_template.html"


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
    return template.replace("__WS_URL__", ws_literal)


def generate_client(ip: str, port: int, out_dir: str | Path | None = None) -> Path:
    """生成客户端 HTML 并返回其路径。文件名带上 IP 与端口，便于区分。"""
    template = client_template_path().read_text(encoding="utf-8")
    html = build_client_html(template, f"ws://{ip}:{int(port)}")
    target_dir = Path(out_dir) if out_dir is not None else generated_dir()
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / _safe_filename(ip, port)
    target.write_text(html, encoding="utf-8")
    return target


def read_ws_url(html_path: str | Path) -> str:
    """从生成结果中读回注入的 WS_URL（供测试与自检使用）。"""
    text = Path(html_path).read_text(encoding="utf-8")
    m = re.search(r"var WS_URL = (\"[^\"]+\");", text)
    if not m:
        raise ValueError("生成结果中未找到 WS_URL")
    return json.loads(m.group(1))
