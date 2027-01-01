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
    parser.add_argument("--smoke-client-exe", default=None, help=argparse.SUPPRESS)
    parser.add_argument("--smoke-export", default=None, help=argparse.SUPPRESS)
    args, qt_args = parser.parse_known_args(argv if argv is not None else sys.argv[1:])

    if args.smoke_generate:
        # 打包自检：不创建窗口，仅验证内置模板可读并生成客户端 HTML。
        from .client_builder import generate_client

        target = generate_client("127.0.0.1", 7891, Path(args.smoke_generate))
        print(str(target))
        return 0

    if args.smoke_client_exe:
        # 打包自检：内嵌客户端 stub 可读取/复制并追加 HTML，生成内嵌客户端 exe。
        from .client_exe import generate_client_exe, read_embedded_html

        target = generate_client_exe("127.0.0.1", 7891, Path(args.smoke_client_exe))
        if not read_embedded_html(target):
            print("smoke client exe failed: embedded html missing", file=sys.stderr)
            return 1
        print(str(target))
        return 0

    if args.smoke_export:
        # 打包自检：不创建窗口，仅验证 openpyxl 已打进 exe 且能生成并读回成绩表。
        from .grades import GradeRecord, read_back_rows, write_grades_xlsx

        target = Path(args.smoke_export) / "smoke_grades.xlsx"
        try:
            write_grades_xlsx(
                target,
                [GradeRecord(seq=1, name="自检", ip="127.0.0.1", status="已结束", score=10, correct=2, total=2,
                             points_per_question=5, progress="2/2", integrity="校验通过")],
            )
            rows = read_back_rows(target)
        except Exception as exc:  # noqa: BLE001 - 自检失败只返回非零退出码
            print(f"smoke export failed: {exc}", file=sys.stderr)
            return 1
        # 列顺序：序号、姓名、客户端 IP、分数、…（成绩表不再导出状态/进度列，分数在第 4 列）
        ok = len(rows) == 1 and rows[0][1] == "自检" and rows[0][3] == 10 and rows[0][10] == "校验通过"
        print(str(target) if ok else "smoke export verification failed")
        return 0 if ok else 1

    from PySide6.QtCore import Qt
    from PySide6.QtGui import QFont
    from PySide6.QtWidgets import QApplication

    from .config import load_config, save_config
    from .paths import data_dir
    from .ui import APP_TITLE, MainWindow, apply_light_theme

    _ensure_sample_questions()

    QApplication.setHighDpiScaleFactorRoundingPolicy(Qt.HighDpiScaleFactorRoundingPolicy.PassThrough)
    qt = QApplication([sys.argv[0], *qt_args])
    qt.setApplicationName(APP_TITLE)
    apply_light_theme(qt)
    qt.setFont(QFont("Microsoft YaHei UI", 9))

    # 首次启动：只标记已初始化并确保配置目录存在。题库不写死进配置——
    # MainWindow 启动时会自动扫描 questions 文件夹，放在里面的 *.json 都会被识别。
    cfg_path = data_dir() / "config.json"
    cfg = load_config(cfg_path)
    if not cfg.get("initialized"):
        cfg["initialized"] = True
        save_config(cfg_path, cfg)

    window = MainWindow(config_path=cfg_path, auto_start=not args.no_autostart, initial_port=args.port)
    window.show()
    return qt.exec()


if __name__ == "__main__":
    raise SystemExit(main())
