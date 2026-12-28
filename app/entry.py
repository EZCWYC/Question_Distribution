"""程序入口：创建 QApplication 并显示服务端主窗口。"""
from __future__ import annotations

import argparse
import shutil
import sys
from pathlib import Path


def _ensure_sample_questions() -> None:
    """首次运行时把随程序打包的示例题库释放到 exe 同目录的 questions/ 下。

    单文件打包时资源在临时解压目录 _MEIPASS 中，程序退出即消失，
    因此复制一份到 exe 旁边的 questions/ 才能让配置里保存的路径长期有效。
    """
    from .paths import bundled_questions_dir, questions_dir

    target = questions_dir()
    if target.is_dir() and any(target.glob("*.json")):
        return
    source = bundled_questions_dir()
    if not source.is_dir() or source.resolve() == target.resolve():
        return
    target.mkdir(parents=True, exist_ok=True)
    for src in sorted(source.glob("*.json")):
        dst = target / src.name
        if not dst.exists():
            shutil.copy2(src, dst)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="信息技术测试 · 题目分发服务端")
    parser.add_argument("--port", type=int, default=None, help="本次启动使用的监听端口（不写入长期配置的默认值时可省略）")
    parser.add_argument("--no-autostart", action="store_true", help="启动时不自动监听，稍后在界面里应用端口")
    parser.add_argument("--smoke-generate", default=None, help=argparse.SUPPRESS)
    args, qt_args = parser.parse_known_args(argv if argv is not None else sys.argv[1:])

    if args.smoke_generate:
        # 打包自检：不创建窗口，仅验证内置模板可读并生成客户端 HTML。
        from .client_builder import generate_client

        target = generate_client("127.0.0.1", 7891, Path(args.smoke_generate))
        print(str(target))
        return 0

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from .config import load_config, save_config
    from .paths import data_dir, questions_dir
    from .ui import APP_TITLE, MainWindow, apply_light_theme

    _ensure_sample_questions()

    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    qt = QApplication([sys.argv[0], *qt_args])
    qt.setApplicationName(APP_TITLE)
    apply_light_theme(qt)
    qt.setFont(QFont("Microsoft YaHei UI", 9))

    # 首次启动：确保配置目录存在，并导入随程序提供的示例题库
    cfg_path = data_dir() / "config.json"
    cfg = load_config(cfg_path)
    if not cfg.get("initialized"):
        samples = sorted(questions_dir().glob("*.json")) if questions_dir().is_dir() else []
        cfg["files"] = [str(p.resolve()) for p in samples]
        if cfg["files"]:
            cfg["active_file"] = cfg["files"][0]
        cfg["initialized"] = True
        save_config(cfg_path, cfg)

    window = MainWindow(config_path=cfg_path, auto_start=not args.no_autostart, initial_port=args.port)
    window.show()
    return qt.exec()


if __name__ == "__main__":
    raise SystemExit(main())
