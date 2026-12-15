"""路径解析：兼容源码运行与 PyInstaller 打包运行。"""
from __future__ import annotations

import sys
from pathlib import Path


def app_dir() -> Path:
    """可写数据目录所在的根目录（源码根目录 / 打包后的 exe 所在目录）。"""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


def resource_path(rel: str) -> Path:
    """只读资源路径（模板、QSS 等）。"""
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", str(app_dir())))
        return base / rel
    return Path(__file__).resolve().parent.parent / rel


def data_dir() -> Path:
    return app_dir() / "data"


def generated_dir() -> Path:
    return app_dir() / "generated"


def questions_dir() -> Path:
    return app_dir() / "questions"


def bundled_questions_dir() -> Path:
    """随程序打包的示例题库目录（打包后位于 _MEIPASS/questions）。"""
    if getattr(sys, "frozen", False):
        return resource_path("questions")
    return questions_dir()
