"""服务端主窗口：管理页面（考试控制、题库管理、实时状态）与设置页面（网络与限制）。"""
from __future__ import annotations

import shutil
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from PySide6.QtCore import QFileSystemWatcher, Qt, QTimer, QUrl
from PySide6.QtGui import QColor, QDesktopServices
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QCheckBox,
    QDialog,
    QFileDialog,
    QFrame,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QScrollArea,
    QSpinBox,
    QStackedWidget,
    QStatusBar,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from .client_builder import make_expected_hash_provider
from .client_exe import ClientStubMissing, generate_client_exe
from .config import (
    DEFAULT_REASON_PRESETS,
    DISPLAY_ORDER_SCORE,
    DISPLAY_ORDER_SUBMIT,
    load_config,
    save_config,
)
from .grades import (
    FILE_PREFIX,
    FILE_SUFFIX,
    STATUS_ANSWERING,
    STATUS_CONNECTED,
    STATUS_DISCONNECTED,
    STATUS_FINISHED,
    STATUS_REJECTED,
    STATUS_TIMEOUT,
    STATUS_WAITING,
    GradeRecord,
    write_grades_xlsx,
)
from .netinfo import scan_lan_ips
from .paths import data_dir, generated_dir, questions_dir
from .questions import QuestionFileError, load_questions
from .server_core import (
    CLIENT_TAMPERED,
    CLIENT_TAMPERED_CODE,
    DEFAULT_DISCONNECT_REASON,
    DEFAULT_PERMANENT_BAN_REASON,
    DEFAULT_SUBMIT_REASON,
    DEFAULT_TEMP_BAN_REASON,
    DUPLICATE_CLIENT,
    DUPLICATE_CLIENT_CODE,
    EXAM_STOPPED,
    IP_TAMPER_BANNED,
    IP_TAMPER_BANNED_CODE,
    ExamService,
)
from .ws_server import WebSocketBridge

APP_TITLE = "信息技术测试 · 题目分发服务端"

# 服务端主界面“客户端列表”表头与列宽（第 0 列姓名自适应填满剩余宽度，其余为初始宽度）
CLIENT_TABLE_HEADERS = (
    "姓名",
    "客户端 IP",
    "测试进度",
    "状态",
    "分数",
    "答对题数",
    "总题数",
    "剩余次数",
    "开始时间",
    "提交/结束时间",
    "用时",
)
CLIENT_TABLE_WIDTHS = (None, 124, 82, 90, 84, 88, 70, 78, 90, 110, 76)

STYLE = """
QMainWindow, QWidget#central, QStackedWidget { background: #f3f6fb; }
QWidget#page { background: #f3f6fb; }
QGroupBox {
    background: #ffffff; border: 1px solid #dfe7f3; border-radius: 12px;
    margin-top: 14px; padding: 16px 14px 12px; font-weight: 700; color: #1f2d49;
}
QGroupBox::title { subcontrol-origin: margin; left: 14px; padding: 0 6px; color: #1e40af; }
QLabel { color: #35476a; font-size: 13px; }
QLabel#titleLabel { font-size: 22px; font-weight: 700; color: #0f1e3d; }
QLabel#subTitle { color: #64748b; font-size: 12px; }
QLabel#serverBadge {
    background: #e8f1ff; color: #1d4ed8; border: 1px solid #c7dcff;
    border-radius: 9px; padding: 6px 12px; font-weight: 700;
}
QLabel#serverBadge[listening="false"] { background: #fff1f0; color: #b42318; border-color: #ffd0cc; }
QLabel#dashboardBig { font-size: 26px; font-weight: 700; color: #0f1e3d; }
QCheckBox { color: #1f2d49; }
QComboBox, QSpinBox {
    background: #ffffff; border: 1px solid #cfd9ea; border-radius: 8px;
    padding: 6px 10px; min-height: 22px; color: #1f2d49; font-size: 13px;
}
QComboBox::drop-down { border: none; width: 24px; }
QComboBox QAbstractItemView {
    background: #ffffff; color: #1f2d49;
    selection-background-color: #dbeafe; selection-color: #1e3a8a;
}
QPushButton {
    background: #eef2f9; color: #24344f; border: 1px solid #d5dfee; border-radius: 8px;
    padding: 7px 14px; font-weight: 700; font-size: 13px;
}
QPushButton:hover { background: #e3eaf6; }
QPushButton:disabled { color: #a3adbd; background: #f2f5f9; }
QPushButton#primaryBtn { background: #2563eb; color: #ffffff; border-color: #2563eb; padding: 9px 22px; font-size: 14px; }
QPushButton#primaryBtn:hover { background: #1d4ed8; }
QPushButton#primaryBtn[running="true"] { background: #b42318; border-color: #b42318; }
QPushButton#accentBtn { background: #0891b2; color: #ffffff; border-color: #0891b2; padding: 9px 18px; font-size: 14px; }
QPushButton#accentBtn:hover { background: #0e7490; }
QTableWidget {
    background: #ffffff; border: 1px solid #dfe7f3; border-radius: 10px;
    gridline-color: #e8eef7; selection-background-color: #dbeafe; selection-color: #0f1e3d;
    font-size: 13px; alternate-background-color: #fafcff;
}
QHeaderView::section {
    background: #eef4fd; color: #1e3a8a; border: none; border-bottom: 1px solid #dbe5f4;
    padding: 8px 6px; font-weight: 700; font-size: 13px;
}
QStatusBar { background: #e9eff8; color: #3d4f70; }
QFrame#sideBar { background: #ffffff; border-right: 1px solid #dfe7f3; }
QLabel#sideBrand { font-size: 18px; font-weight: 700; color: #0f1e3d; padding: 0 8px; }
QLabel#sideHint { color: #7a8ba8; font-size: 12px; padding: 0 8px; }
QScrollArea { background: #f3f6fb; border: none; }
QScrollArea > QWidget > QWidget { background: #f3f6fb; }
QScrollBar:vertical { background: transparent; width: 10px; margin: 2px 0; }
QScrollBar::handle:vertical { background: #c7d4e8; border-radius: 5px; min-height: 30px; }
QScrollBar::handle:vertical:hover { background: #a9bcd8; }
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical { height: 0; }
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical { background: transparent; }
QPushButton#sideNav {
    background: transparent; color: #46597a; border: 1px solid transparent;
    text-align: left; padding: 11px 16px; font-size: 14px; font-weight: 700; border-radius: 10px;
}
QPushButton#sideNav:hover { background: #eef4ff; }
QPushButton#sideNav[active="true"] { background: #2563eb; color: #ffffff; border-color: #2563eb; }
QLabel#pageTitle { font-size: 20px; font-weight: 700; color: #0f1e3d; }
QLabel#pageSub { color: #64748b; font-size: 12px; }
"""


def _short_name(path: str) -> str:
    return Path(path).name


# 界面样式表全部按浅色设计（白底 + 深色文字）。Windows 深色模式下 Qt 调色板会把
# 默认文字/勾选框前景变成白色，而样式表指定的白底不变，导致下拉列表与复选框文字
# 变成“白底白字”看不见。这里把应用配色固定为浅色；旧版 Qt 没有 setColorScheme
# 时退回到显式写入浅色调色板。
_LIGHT_PALETTE = {
    "WindowText": "#000000",
    "Text": "#1f2d49",
    "ButtonText": "#1f2d49",
    "BrightText": "#ffffff",
    "Base": "#ffffff",
    "AlternateBase": "#f8fafc",
    "Window": "#f3f6fb",
    "Button": "#ffffff",
    "ToolTipBase": "#ffffff",
    "ToolTipText": "#1f2d49",
    "Highlight": "#2563eb",
    "HighlightedText": "#ffffff",
    "PlaceholderText": "#8a9ab3",
    "Mid": "#cfd9ea",
    "Dark": "#94a3b8",
    "Light": "#ffffff",
}


def apply_light_theme(app: QApplication | None = None) -> None:
    """强制服务端使用浅色外观，不受系统深色模式影响。"""
    from PySide6.QtGui import QPalette

    app = app or QApplication.instance()
    if app is None:
        return
    h = app.styleHints()
    setter = getattr(h, "setColorScheme", None)
    if setter is not None:
        try:
            setter(Qt.ColorScheme.Light)
        except (RuntimeError, TypeError, ValueError):
            pass
    pal = app.palette()
    for role_name, color in _LIGHT_PALETTE.items():
        role = getattr(QPalette.ColorRole, role_name, None)
        if role is not None:
            pal.setColor(role, QColor(color))
    for role_name in ("WindowText", "Text", "ButtonText"):
        role = getattr(QPalette.ColorRole, role_name, None)
        if role is not None:
            pal.setColor(QPalette.ColorGroup.Disabled, role, QColor("#94a3b8"))
    app.setPalette(pal)


class WheelSafeComboBox(QComboBox):
    """下拉列表：忽略鼠标滚轮对当前项的切换，避免滚动页面时误改选项。"""

    def wheelEvent(self, event: Any) -> None:  # noqa: N802 - Qt API
        event.ignore()


class ReasonDialog(QDialog):
    """右键操作的原因输入对话框：支持手动输入、选择预设、新增/删除预设；空输入使用默认原因。"""

    def __init__(
        self,
        parent: QWidget | None,
        window_title: str,
        heading: str,
        reason_label: str,
        presets: list[str] | None,
        default_reason: str,
        confirm_text: str = "确定",
        on_presets_changed: Any = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("reasonDialog")
        self.setWindowTitle(window_title)
        self.setModal(True)
        self.setMinimumWidth(460)
        self.default_reason = default_reason or ""
        self.presets: list[str] = list(presets or [])
        self._on_presets_changed = on_presets_changed
        self.reason_value = self.default_reason

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(8)
        self.heading_label = QLabel(heading)
        self.heading_label.setWordWrap(True)
        self.heading_label.setStyleSheet("font-size: 16px; font-weight: 700; color: #0f1e3d;")
        layout.addWidget(self.heading_label)
        layout.addSpacing(4)
        self.reason_label = QLabel(reason_label)
        layout.addWidget(self.reason_label)

        # 原因输入框与预设下拉列表分开：输入框负责手动输入，下拉列表只负责选择预设
        self.input = QLineEdit()
        self.input.setMaxLength(200)
        self.input.setPlaceholderText(f"可输入原因；留空使用默认原因：{self.default_reason}")
        layout.addWidget(self.input)
        layout.addWidget(QLabel("或从预设列表选择："))
        preset_row = QHBoxLayout()
        self.preset_combo = WheelSafeComboBox()
        self.preset_combo.addItems(self.presets)
        self.preset_combo.setCurrentIndex(-1)
        self.preset_combo.setPlaceholderText("请选择预设")
        self.preset_combo.currentIndexChanged.connect(self._on_preset_selected)
        self.add_preset_btn = QPushButton("新增预设…")
        self.add_preset_btn.clicked.connect(self._add_preset)
        self.delete_preset_btn = QPushButton("删除预设")
        self.delete_preset_btn.clicked.connect(self._delete_preset)
        preset_row.addWidget(self.preset_combo, 1)
        preset_row.addWidget(self.add_preset_btn)
        preset_row.addWidget(self.delete_preset_btn)
        layout.addLayout(preset_row)
        self.preset_hint = QLabel("")
        self.preset_hint.setWordWrap(True)
        layout.addWidget(self.preset_hint)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.cancel_btn = QPushButton("取消")
        self.confirm_btn = QPushButton(confirm_text, objectName="primaryBtn")
        self.confirm_btn.setDefault(True)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.confirm_btn)
        layout.addLayout(btn_row)
        self.cancel_btn.clicked.connect(self.reject)
        self.confirm_btn.clicked.connect(self._confirm)

    def _on_preset_selected(self, index: int) -> None:
        text = self.preset_combo.itemText(index).strip() if index >= 0 else ""
        if text:
            self.input.setText(text)
            self.preset_hint.setText("")

    def _notify_presets(self) -> None:
        if self._on_presets_changed is not None:
            self._on_presets_changed(list(self.presets))

    def _add_preset(self) -> None:
        text, ok = QInputDialog.getText(self, "新增预设", "输入新的原因预设：")
        if not ok:
            return
        clean = (text or "").strip()[:200]
        if not clean:
            self.preset_hint.setText("预设内容不能为空。")
            return
        if clean in self.presets:
            idx = self.preset_combo.findText(clean)
            if idx >= 0:
                self.preset_combo.setCurrentIndex(idx)
            self.input.setText(clean)
            self.preset_hint.setText("该预设已存在，已填入输入框：" + clean)
            return
        self.presets.append(clean)
        self.preset_combo.blockSignals(True)
        self.preset_combo.addItem(clean)
        self.preset_combo.setCurrentIndex(len(self.presets) - 1)
        self.preset_combo.blockSignals(False)
        self.input.setText(clean)
        self._notify_presets()
        self.preset_hint.setText("已新增预设：" + clean)

    def _delete_preset(self) -> None:
        idx = self.preset_combo.currentIndex()
        current = self.preset_combo.itemText(idx).strip() if idx >= 0 else ""
        if not current:
            current = (self.input.text() or "").strip()
            if current not in self.presets:
                self.preset_hint.setText("请先从下拉列表选择要删除的预设。")
                return
        if current not in self.presets:
            self.preset_hint.setText("这个原因不是已保存的预设，无需删除。")
            return
        self.presets.remove(current)
        self.preset_combo.blockSignals(True)
        combo_idx = self.preset_combo.findText(current)
        if combo_idx >= 0:
            self.preset_combo.removeItem(combo_idx)
        self.preset_combo.setCurrentIndex(-1)
        self.preset_combo.blockSignals(False)
        if (self.input.text() or "").strip() == current:
            self.input.clear()
        self._notify_presets()
        self.preset_hint.setText("已删除预设：" + current)

    def _confirm(self) -> None:
        value = (self.input.text() or "").strip()
        self.reason_value = value or self.default_reason
        self.accept()

    def reason(self) -> str:
        return self.reason_value or self.default_reason


class AmountDialog(QDialog):
    """右键“增加考试次数 / 增加剩余时间”的数量输入窗口（默认 1，可修改）。"""

    def __init__(
        self,
        parent: QWidget | None,
        window_title: str,
        heading: str,
        info_text: str,
        amount_label: str,
        default_amount: int = 1,
        suffix: str = "",
        confirm_text: str = "确定",
        minimum: int = 1,
        maximum: int = 999,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("amountDialog")
        self.setWindowTitle(window_title)
        self.setModal(True)
        self.setMinimumWidth(460)
        self.amount_value = int(default_amount)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(8)
        self.heading_label = QLabel(heading)
        self.heading_label.setWordWrap(True)
        self.heading_label.setStyleSheet("font-size: 16px; font-weight: 700; color: #0f1e3d;")
        layout.addWidget(self.heading_label)
        layout.addSpacing(4)
        self.info_label = QLabel(info_text)
        self.info_label.setWordWrap(True)
        self.info_label.setStyleSheet("font-size: 14px; color: #1f2d49;")
        layout.addWidget(self.info_label)

        row = QHBoxLayout()
        self.amount_label = QLabel(amount_label)
        row.addWidget(self.amount_label)
        self.amount_spin = QSpinBox()
        lo, hi = int(minimum), max(int(minimum), int(maximum))
        self.amount_spin.setRange(lo, hi)
        self.amount_spin.setValue(max(lo, min(int(default_amount), hi)))
        self.amount_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.amount_spin.setMinimumWidth(120)
        if suffix:
            self.amount_spin.setSuffix(f" {suffix}")
        row.addWidget(self.amount_spin)
        row.addStretch(1)
        layout.addLayout(row)

        btn_row = QHBoxLayout()
        btn_row.addStretch(1)
        self.cancel_btn = QPushButton("取消")
        self.confirm_btn = QPushButton(confirm_text, objectName="primaryBtn")
        self.confirm_btn.setDefault(True)
        btn_row.addWidget(self.cancel_btn)
        btn_row.addWidget(self.confirm_btn)
        layout.addLayout(btn_row)
        self.cancel_btn.clicked.connect(self.reject)
        self.confirm_btn.clicked.connect(self._confirm)

    def _confirm(self) -> None:
        self.amount_value = int(self.amount_spin.value())
        self.accept()

    def amount(self) -> int:
        return self.amount_value


class MainWindow(QMainWindow):
    def __init__(self, config_path: Path | None = None, auto_start: bool = True, initial_port: int | None = None) -> None:
        super().__init__()
        self.setWindowTitle(APP_TITLE)
        # 客户端列表新增多列后需要更宽的默认窗口；最小尺寸仍兼容常见笔记本屏幕
        self.resize(1360, 780)
        self.setMinimumSize(1240, 700)
        apply_light_theme(QApplication.instance())
        self.setStyleSheet(STYLE)

        self._config_path = config_path or (data_dir() / "config.json")
        self.cfg: dict[str, Any] = load_config(self._config_path)
        # 客户端完整性校验：期望哈希由内置模板（去掉服务器地址字段后）计算，客户端 hello 上报的哈希必须一致
        self.service = ExamService(
            on_sessions_changed=self.refresh_table,
            # 不写死/预计算固定哈希：按每个客户端 hello 上报的 ws_url（HTML 里的 IP/端口字段）现算期望哈希
            expected_hash_provider=make_expected_hash_provider(),
        )
        # 上一轮得分只在本次服务端运行期间保存在内存；重启服务端后不保留、不显示。
        # 兼容旧版本：若配置目录旁残留 last_scores.json，启动时清理，避免旧成绩被继续保存/误用。
        try:
            self._config_path.with_name("last_scores.json").unlink(missing_ok=True)
        except OSError:
            pass
        self.bridge = WebSocketBridge(self)
        self.bridge.clientConnected.connect(self._on_client_connected)
        self.bridge.clientDisconnected.connect(self._on_client_disconnected)
        self.bridge.messageReceived.connect(self._on_message)
        self.bridge.protocolError.connect(lambda cid, msg: self._set_status(f"客户端 {cid}：{msg}"))

        self._questions: list[dict[str, Any]] = []
        self._active_signature: tuple[str, int, int] | None = None
        self._listening = False
        self._row_ids: list[str] = []

        self._build_ui()
        self._refresh_ips()
        self._reload_file_choices()
        self._apply_config_to_widgets()
        # 周期检查单次考试最长测试时间：到期后由服务端主动推送 exam_timeout
        self._timeout_timer = QTimer(self)
        self._timeout_timer.setInterval(500)
        self._timeout_timer.timeout.connect(self._check_timeouts)
        self._timeout_timer.start()
        # 监听 questions 文件夹：外部放入/删除/改名题库后自动刷新下拉列表，无需手动导入
        self._dir_watcher = QFileSystemWatcher(self)
        self._dir_watcher.directoryChanged.connect(self._on_questions_dir_changed)
        self._dir_refresh_timer = QTimer(self)
        self._dir_refresh_timer.setSingleShot(True)
        self._dir_refresh_timer.setInterval(200)
        self._dir_refresh_timer.timeout.connect(self._refresh_from_questions_dir)
        self._watch_questions_dir()

        if auto_start:
            if initial_port is not None:
                self.port_spin.setValue(int(initial_port))
            self.start_server(initial_error_ok=True)
        else:
            self._set_listening(False)

    # ------------------------------------------------------------------ UI 构建
    def _make_nav_button(self, text: str) -> QPushButton:
        btn = QPushButton(text, objectName="sideNav")
        btn.setProperty("active", "false")
        btn.setCursor(Qt.PointingHandCursor)
        return btn

    def _build_ui(self) -> None:
        central = QWidget(objectName="central")
        self.setCentralWidget(central)
        outer = QHBoxLayout(central)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        # ===== 左侧导航 =====
        side = QFrame(objectName="sideBar")
        side.setFixedWidth(196)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(14, 22, 14, 18)
        side_layout.setSpacing(8)
        side_layout.addWidget(QLabel("题目分发服务端", objectName="sideBrand"))
        side_layout.addWidget(QLabel("局域网测试 · 服务端控制台", objectName="sideHint"))
        side_layout.addSpacing(16)
        self.nav_manage = self._make_nav_button("管理页面")
        self.nav_manage.clicked.connect(lambda: self.show_page(0))
        side_layout.addWidget(self.nav_manage)
        self.nav_settings = self._make_nav_button("设置")
        self.nav_settings.clicked.connect(lambda: self.show_page(1))
        side_layout.addWidget(self.nav_settings)
        side_layout.addStretch(1)
        self.badge = QLabel("服务未启动", objectName="serverBadge")
        self.badge.setProperty("listening", "false")
        self.badge.setWordWrap(True)
        side_layout.addWidget(self.badge)
        outer.addWidget(side)

        # ===== 右侧内容区 =====
        content = QWidget()
        content_layout = QVBoxLayout(content)
        content_layout.setContentsMargins(22, 18, 22, 12)
        content_layout.setSpacing(8)
        self.pages = QStackedWidget()
        content_layout.addWidget(self.pages, 1)
        outer.addWidget(content, 1)
        self.setStatusBar(QStatusBar())
        self._set_status("就绪")

        self.page_manage = self._build_manage_page()
        self.page_settings = self._build_settings_page()
        self.pages.addWidget(self.page_manage)
        self.pages.addWidget(self.page_settings)
        self.show_page(0)

    def show_page(self, index: int) -> None:
        """切换页面：0=管理页面，1=设置。"""
        index = 0 if index not in (0, 1) else index
        self.pages.setCurrentIndex(index)
        for btn, active in ((self.nav_manage, index == 0), (self.nav_settings, index == 1)):
            btn.setProperty("active", "true" if active else "false")
            btn.style().unpolish(btn)
            btn.style().polish(btn)

    def _build_manage_page(self) -> QWidget:
        page = QWidget(objectName="page")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        head = QHBoxLayout()
        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(QLabel("管理页面", objectName="pageTitle"))
        titles.addWidget(QLabel("开始或停止考试、选择题库，并实时查看每位考生的作答状态。", objectName="pageSub"))
        head.addLayout(titles)
        head.addStretch(1)
        layout.addLayout(head)

        # ===== 顶部三栏：考试控制 | 题库管理 | 实时状态（并排压缩顶部高度，把更多空间让给下方列表） =====
        top_row = QHBoxLayout()
        top_row.setSpacing(14)
        layout.addLayout(top_row)

        exam_box = QGroupBox("考试控制")
        exam = QVBoxLayout(exam_box)
        exam.setSpacing(10)
        row5 = QHBoxLayout()
        row5.addWidget(QLabel("每题分数："))
        self.points_spin = QSpinBox()
        self.points_spin.setRange(1, 1000)
        self.points_spin.setValue(1)
        self.points_spin.setMinimumWidth(110)
        self.points_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.points_spin.setToolTip("每题答对可得的分值，可自定义输入")
        self.points_spin.valueChanged.connect(self._on_points_changed)
        row5.addWidget(self.points_spin)
        row5.addWidget(QLabel("分"))
        row5.addStretch(1)
        exam.addLayout(row5)

        row6 = QHBoxLayout()
        self.btn_exam = QPushButton("开始考试", objectName="primaryBtn")
        self.btn_exam.clicked.connect(self._toggle_exam)
        row6.addWidget(self.btn_exam)
        self.btn_gen = QPushButton("生成客户端 EXE", objectName="accentBtn")
        self.btn_gen.setToolTip("生成内嵌当前服务器地址与客户端 HTML 的单文件客户端 exe，学生双击运行即可")
        self.btn_gen.clicked.connect(self._generate_client)
        row6.addWidget(self.btn_gen)
        row6.addStretch(1)
        exam.addLayout(row6)
        self.exam_hint = QLabel("考试未开始：客户端可连接并完成握手，但不会收到题目数据。")
        self.exam_hint.setWordWrap(True)
        exam.addWidget(self.exam_hint)
        top_row.addWidget(exam_box, 3)

        bank_box = QGroupBox("题库管理")
        bank = QVBoxLayout(bank_box)
        bank.setSpacing(10)
        row3 = QHBoxLayout()
        row3.addWidget(QLabel("当前下发的题目文件："))
        self.file_combo = QComboBox()
        self.file_combo.setMinimumWidth(140)
        self.file_combo.setToolTip("选择当前要下发给考生的题目文件（来自 questions 文件夹）")
        self.file_combo.currentIndexChanged.connect(self._on_file_changed)
        row3.addWidget(self.file_combo, 1)
        bank.addLayout(row3)
        row4 = QHBoxLayout()
        self.btn_import = QPushButton("导入题目文件")
        self.btn_import.setToolTip("选择 JSON 题库文件并复制到 questions 文件夹；放入该文件夹的题库会自动识别")
        self.btn_import.clicked.connect(self._import_files)
        self.btn_remove = QPushButton("删除选中")
        self.btn_remove.setToolTip("从 questions 文件夹删除当前选中的题目文件（删除前会确认）")
        self.btn_remove.clicked.connect(self._remove_file)
        self.btn_open_dir = QPushButton("打开题目文件夹")
        self.btn_open_dir.setToolTip("在文件管理器中打开题目文件夹，可直接放入或编辑 JSON 题库")
        self.btn_open_dir.clicked.connect(self._open_questions_dir)
        row4.addWidget(self.btn_import)
        row4.addWidget(self.btn_remove)
        row4.addWidget(self.btn_open_dir)
        row4.addStretch(1)
        bank.addLayout(row4)
        self.bank_info = QLabel("尚未导入题目文件")
        self.bank_info.setWordWrap(True)
        bank.addWidget(self.bank_info)
        top_row.addWidget(bank_box, 4)

        dash_box = QGroupBox("实时状态")
        dash = QVBoxLayout(dash_box)
        dash.setSpacing(6)
        dash_top = QHBoxLayout()
        self.dash_title = QLabel("正在测试人数：0 人", objectName="dashboardBig")
        dash_top.addWidget(self.dash_title)
        dash_top.addStretch(1)
        dash.addLayout(dash_top)
        self.dash_sub = QLabel("在线客户端 0 人 · 已提交 0 人", objectName="subTitle")
        dash.addWidget(self.dash_sub)
        dash.addStretch(1)
        top_row.addWidget(dash_box, 3)

        # 客户端列表放到下方通栏并占据剩余高度：列数较多时不再挤在右半栏里
        table_box = QGroupBox("客户端列表")
        table_layout = QVBoxLayout(table_box)
        self.table = QTableWidget(0, len(CLIENT_TABLE_HEADERS))
        self.table.setHorizontalHeaderLabels(list(CLIENT_TABLE_HEADERS))
        self.table.verticalHeader().setVisible(False)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setAlternatingRowColors(True)
        self.table.setShowGrid(True)
        self.table.setWordWrap(False)
        self.table.setContextMenuPolicy(Qt.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._show_client_context_menu)
        hh = self.table.horizontalHeader()
        hh.setMinimumSectionSize(64)
        hh.setStretchLastSection(False)
        # 姓名列自适应填满剩余宽度，其余列按内容长度给足固定宽度（可手动拖动调整）
        hh.setSectionResizeMode(0, QHeaderView.Stretch)
        for col, width in enumerate(CLIENT_TABLE_WIDTHS):
            if col == 0:
                continue
            hh.setSectionResizeMode(col, QHeaderView.Interactive)
            self.table.setColumnWidth(col, width)
        self.table.verticalHeader().setDefaultSectionSize(36)
        table_layout.addWidget(self.table)
        layout.addWidget(table_box, 1)

        # 成绩导出：把当前一轮的成绩写成 Excel（.xlsx）表格
        export_row = QHBoxLayout()
        self.btn_display_order = QPushButton("显示顺序")
        self.btn_display_order.setToolTip("设置客户端列表的显示顺序：按提交时间 / 按成绩")
        self.btn_display_order.clicked.connect(self._open_display_order_dialog)
        export_row.addWidget(self.btn_display_order)
        self.btn_export = QPushButton("导出成绩")
        self.btn_export.setToolTip("把当前考试成绩导出为 Excel 表格（.xlsx）")
        self.btn_export.clicked.connect(self._export_grades)
        export_row.addWidget(self.btn_export)
        export_row.addStretch(1)
        layout.addLayout(export_row)
        return page

    def _open_display_order_dialog(self) -> None:
        """“显示顺序”设置对话框：选择按提交时间或按成绩显示，点击“保存”后立即生效并写入配置。"""
        dlg = QDialog(self)
        dlg.setObjectName("displayOrderDialog")
        dlg.setWindowTitle("显示顺序")
        dlg.setModal(True)
        dlg.setMinimumWidth(430)
        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(22, 18, 22, 16)
        layout.setSpacing(8)
        layout.addWidget(QLabel("选择客户端列表的显示顺序："))

        rb_submit = QRadioButton("按提交时间显示")
        rb_submit.setObjectName("displayOrderSubmit")
        rb_submit.setToolTip("优先显示最先提交的人")
        layout.addWidget(rb_submit)
        hint_submit = QLabel(
            "优先显示最先提交的人；测试完成的人排在前（按提交时间从早到晚），"
            "正在测试或其他状态显示在下方，相同状态排在一起。"
        )
        hint_submit.setWordWrap(True)
        layout.addWidget(hint_submit)

        rb_score = QRadioButton("按成绩显示")
        rb_score.setObjectName("displayOrderScore")
        rb_score.setToolTip("先显示最高分")
        layout.addWidget(rb_score)
        hint_score = QLabel(
            "先显示最高分；优先显示测试完成的人，正在测试或其他状态显示在下方，相同状态显示在一起。"
        )
        hint_score.setWordWrap(True)
        layout.addWidget(hint_score)

        current = self.cfg.get("display_order", DISPLAY_ORDER_SUBMIT)
        rb_submit.setChecked(current != DISPLAY_ORDER_SCORE)
        rb_score.setChecked(current == DISPLAY_ORDER_SCORE)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_cancel = QPushButton("取消")
        btn_save = QPushButton("保存", objectName="primaryBtn")
        btn_save.setDefault(True)
        buttons.addWidget(btn_cancel)
        buttons.addWidget(btn_save)
        layout.addSpacing(4)
        layout.addLayout(buttons)

        btn_cancel.clicked.connect(dlg.reject)

        def save() -> None:
            mode = DISPLAY_ORDER_SCORE if rb_score.isChecked() else DISPLAY_ORDER_SUBMIT
            self.cfg["display_order"] = mode
            self._save_cfg()
            self.refresh_table()
            label = "按成绩显示" if mode == DISPLAY_ORDER_SCORE else "按提交时间显示"
            self._set_status(f"已保存显示顺序：{label}")
            dlg.accept()

        btn_save.clicked.connect(save)
        # 保存引用：测试可在模态窗口打开期间操作选项/点击保存
        self.display_order_dialog = dlg
        self.display_order_submit_radio = rb_submit
        self.display_order_score_radio = rb_score
        self.display_order_save_btn = btn_save
        self.display_order_cancel_btn = btn_cancel
        dlg.exec()

    def _build_settings_page(self) -> QWidget:
        # 设置项较多，放进滚动区：窗口高度不足时出现滚动条，标签不再被纵向挤压/重叠
        scroll = QScrollArea(objectName="settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        page = QWidget(objectName="page")
        scroll.setWidget(page)
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.setSpacing(10)

        titles = QVBoxLayout()
        titles.setSpacing(2)
        titles.addWidget(QLabel("设置", objectName="pageTitle"))
        titles.addWidget(QLabel("配置服务端监听地址，以及每轮考试的 IP 重测次数与最长作答时间。修改后立即保存并生效。", objectName="pageSub"))
        layout.addLayout(titles)

        # 服务端网络
        net_box = QGroupBox("服务端网络")
        net = QVBoxLayout(net_box)
        net.setSpacing(10)
        row1 = QHBoxLayout()
        row1.addWidget(QLabel("本机内网 IP："))
        self.ip_combo = QComboBox()
        self.ip_combo.setMinimumWidth(170)
        self.ip_combo.setToolTip("客户端将连接此地址；启动时自动扫描本机内网 IP")
        row1.addWidget(self.ip_combo, 1)
        btn_rescan = QPushButton("重新扫描")
        btn_rescan.clicked.connect(self._refresh_ips)
        row1.addWidget(btn_rescan)
        net.addLayout(row1)

        row2 = QHBoxLayout()
        row2.addWidget(QLabel("监听端口："))
        self.port_spin = QSpinBox()
        self.port_spin.setRange(1, 65535)
        self.port_spin.setValue(7891)
        self.port_spin.setMinimumWidth(110)
        self.port_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.port_spin.setToolTip("默认 7891，自定义后点击“应用并重启监听”")
        row2.addWidget(self.port_spin)
        self.btn_apply_port = QPushButton("应用并重启监听")
        self.btn_apply_port.clicked.connect(self._apply_port)
        row2.addWidget(self.btn_apply_port)
        row2.addStretch(1)
        net.addLayout(row2)
        self.ip_hint = QLabel("")
        self.ip_hint.setWordWrap(True)
        net.addWidget(self.ip_hint)
        self.ip_combo.currentTextChanged.connect(self._on_ip_changed)
        layout.addWidget(net_box)

        # 考试限制
        limit_box = QGroupBox("考试限制")
        lim = QVBoxLayout(limit_box)
        lim.setSpacing(10)

        r_ip = QHBoxLayout()
        r_ip.addWidget(QLabel("同一 IP 最多测试次数："))
        self.max_attempts_spin = QSpinBox()
        self.max_attempts_spin.setRange(0, 999)
        self.max_attempts_spin.setValue(0)
        self.max_attempts_spin.setMinimumWidth(110)
        self.max_attempts_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.max_attempts_spin.setSuffix(" 次")
        self.max_attempts_spin.setToolTip("每轮考试同一 IP 最多可开始的测试次数；填 0 表示不限制")
        self.max_attempts_spin.valueChanged.connect(self._on_limits_changed)
        r_ip.addWidget(self.max_attempts_spin)
        self.btn_attempts_reset = QPushButton("恢复不限制")
        self.btn_attempts_reset.clicked.connect(lambda: self.max_attempts_spin.setValue(0))
        r_ip.addWidget(self.btn_attempts_reset)
        r_ip.addStretch(1)
        lim.addLayout(r_ip)
        self.attempts_hint = QLabel(
            "按客户端 IP 统计：设为 N 次时，首次测试计 1 次，剩余的 N-1 次为可重测次数；"
            "同一 IP 的不同浏览器/标签页共用这份额度。每次老师重新点击“开始考试”后重新计数。"
            "“不限制”表示允许该 IP 反复测试。"
        )
        self.attempts_hint.setWordWrap(True)
        lim.addWidget(self.attempts_hint)

        r_time = QHBoxLayout()
        r_time.addWidget(QLabel("单次考试最长测试时间："))
        self.max_minutes_spin = QSpinBox()
        self.max_minutes_spin.setRange(0, 1440)
        self.max_minutes_spin.setValue(0)
        self.max_minutes_spin.setMinimumWidth(110)
        self.max_minutes_spin.setButtonSymbols(QAbstractSpinBox.NoButtons)
        self.max_minutes_spin.setSuffix(" 分钟")
        self.max_minutes_spin.setToolTip("从考生点击“开始答题”起算；填 0 表示不限制")
        self.max_minutes_spin.valueChanged.connect(self._on_limits_changed)
        r_time.addWidget(self.max_minutes_spin)
        self.btn_minutes_reset = QPushButton("恢复不限制")
        self.btn_minutes_reset.clicked.connect(lambda: self.max_minutes_spin.setValue(0))
        r_time.addWidget(self.btn_minutes_reset)
        r_time.addStretch(1)
        lim.addLayout(r_time)
        self.time_hint = QLabel(
            "从考生在客户端点击“开始答题”的时刻起算，到最长测试时间后服务端会主动结束该考生的作答并提示“考试时间已到”，"
            "不再接受后续题目请求或提交。老师重新点击“开始考试”后重新计时。填 0 表示不限时长。"
        )
        self.time_hint.setWordWrap(True)
        lim.addWidget(self.time_hint)

        self.limits_hint = QLabel("当前设置：不限同一 IP 测试次数，不限单次考试时长。")
        self.limits_hint.setWordWrap(True)
        lim.addWidget(self.limits_hint)
        layout.addWidget(limit_box)

        # 出题顺序
        order_box = QGroupBox("出题顺序")
        order = QVBoxLayout(order_box)
        order.setSpacing(10)
        self.shuffle_check = QCheckBox("打乱出题顺序（每位考生的题目顺序不同，避免抄袭）")
        self.shuffle_check.setToolTip("开启后每位考生拿到同一批题目的不同顺序；客户端仍按 1、2、3… 显示题号")
        self.shuffle_check.toggled.connect(self._on_shuffle_toggled)
        order.addWidget(self.shuffle_check)
        self.shuffle_hint = QLabel(
            "开启后，每位考生（同一 IP 的每次重测也算新的一次）都会得到不同的题目顺序；"
            "题号仍从第 1 题递增显示，不会暴露题目的原始 id。关闭则所有人都按题库原顺序作答。"
        )
        self.shuffle_hint.setWordWrap(True)
        order.addWidget(self.shuffle_hint)
        layout.addWidget(order_box)

        # 题目解析查看
        explain_box = QGroupBox("题目解析")
        ex = QVBoxLayout(explain_box)
        ex.setSpacing(10)
        self.explain_check = QCheckBox("考试结束后允许考生查看题目解析")
        self.explain_check.setToolTip("开启后，教师点击“停止考试”后考生可在客户端查看答案正误与题目解析")
        self.explain_check.toggled.connect(self._on_explain_toggled)
        ex.addWidget(self.explain_check)
        self.explain_hint = QLabel(
            "开启后，考试结束（教师点击“停止考试”）后，考生可在客户端点击“查看解析”查看每道题的正确答案、"
            "自己的作答是否正确以及题目解析。考试进行中不提供解析内容。"
        )
        self.explain_hint.setWordWrap(True)
        ex.addWidget(self.explain_hint)
        # 两个解析开关各自的说明紧跟在对应开关下方，避免所有说明堆在分组底部难以对应
        self.explain_exhausted_check = QCheckBox("允许考试尝试次数用完后查看解析")
        self.explain_exhausted_check.setToolTip("开启后，同一 IP 的测试次数用完后，考生无需等教师停止考试即可查看解析")
        self.explain_exhausted_check.toggled.connect(self._on_explain_exhausted_toggled)
        ex.addWidget(self.explain_exhausted_check)
        self.explain_exhausted_hint = QLabel(
            "开启后，同一 IP 的测试次数用完后即可查看解析，即使教师尚未停止本轮考试；"
            "正在作答最后一次考试期间不可提前查看。"
        )
        self.explain_exhausted_hint.setWordWrap(True)
        ex.addWidget(self.explain_exhausted_hint)
        layout.addWidget(explain_box)

        # 客户端完整性校验
        integrity_box = QGroupBox("客户端完整性校验")
        itg = QVBoxLayout(integrity_box)
        itg.setSpacing(10)
        self.integrity_check = QCheckBox("是否开启客户端完整性校验")
        self.integrity_check.setToolTip("开启后，客户端输入姓名后上报姓名与自身哈希，由服务端校验客户端是否被篡改")
        self.integrity_check.toggled.connect(self._on_integrity_toggled)
        itg.addWidget(self.integrity_check)
        self.integrity_hint = QLabel(
            "开启后，考生打开客户端先输入姓名，再上报姓名与客户端哈希由服务端校验："
            "哈希一致显示“校验通过”并正常开考；不一致显示“检测到篡改”并在客户端提示、由服务端断开连接。"
            "关闭后不校验客户端哈希，任何客户端均可握手作答，导出成绩的完整性列显示“未开启校验”。"
        )
        self.integrity_hint.setWordWrap(True)
        itg.addWidget(self.integrity_hint)
        self.block_tampered_check = QCheckBox("检测到篡改单轮考试禁止再次连接")
        self.block_tampered_check.setToolTip("开启后，某台电脑在本轮被检测到篡改，本轮考试内该 IP 再次连接一律拒绝")
        self.block_tampered_check.toggled.connect(self._on_block_tampered_toggled)
        itg.addWidget(self.block_tampered_check)
        self.block_tampered_hint = QLabel(
            "开启后，检测到篡改的客户端所在 IP 在本轮考试内禁止再次连接（即使换回原始客户端也会被拒绝），"
            "直到老师重新点击“开始考试”开启新一轮才解除。关闭后仅拒绝被篡改的那条连接，同 IP 仍可重连。"
        )
        self.block_tampered_hint.setWordWrap(True)
        itg.addWidget(self.block_tampered_hint)
        layout.addWidget(integrity_box)

        # 客户端防截屏
        screenshot_box = QGroupBox("客户端防截屏")
        sg = QVBoxLayout(screenshot_box)
        sg.setSpacing(10)
        self.screenshot_check = QCheckBox("是否开启客户端防截屏")
        self.screenshot_check.setToolTip("开启后客户端会调用窗口级捕获排除，并拦截截屏快捷键、清空剪贴板（不显示遮罩、不打断作答）")
        self.screenshot_check.toggled.connect(self._on_screenshot_toggled)
        sg.addWidget(self.screenshot_check)
        self.screenshot_hint = QLabel(
            "开启后，配套桌面版答题客户端（QuestionDistributionClient.exe）会调用 Windows 窗口级捕获排除，"
            "在系统截屏/录屏开始前把答题窗口排除在捕获之外（Win+Shift+S、PrintScreen、录屏软件抓不到窗口内容），"
            "并同时拦截截屏快捷键、清除剪贴板；普通浏览器打开时则拦截截屏快捷键、禁止复制/剪切，"
            "不显示任何遮罩、不打断作答界面。开关修改后立即保存并实时推送给在线客户端。"
            "任何软件都无法阻止手机拍照或外部采集卡，这些仍需现场监考。"
        )
        self.screenshot_hint.setWordWrap(True)
        sg.addWidget(self.screenshot_hint)
        layout.addWidget(screenshot_box)
        layout.addStretch(1)
        return scroll

    # ------------------------------------------------------------------ 配置与监听
    def _set_status(self, text: str) -> None:
        self.statusBar().showMessage(text, 6000)

    def _set_listening(self, ok: bool) -> None:
        self._listening = ok
        self.badge.setText(f"服务运行中 · {self.current_ip()}:{self.bridge.port()}" if ok else "服务未启动")
        self.badge.setProperty("listening", "true" if ok else "false")
        self.badge.style().unpolish(self.badge)
        self.badge.style().polish(self.badge)

    def current_ip(self) -> str:
        return self.ip_combo.currentText().strip()

    def _refresh_ips(self) -> None:
        """扫描本机内网 IP，保留原选择；若保存的 IP 已不存在则改用首选地址。"""
        ips = scan_lan_ips()
        prev = self.ip_combo.currentText().strip() if self.ip_combo.count() else ""
        saved = self.cfg.get("lan_ip", "")
        self.ip_combo.blockSignals(True)
        self.ip_combo.clear()
        self.ip_combo.addItems(ips)
        target = prev if prev in ips else (saved if saved in ips else ips[0])
        self.ip_combo.setCurrentText(target)
        self.ip_combo.blockSignals(False)
        self.cfg["lan_ip"] = target
        self._save_cfg()
        self.ip_hint.setText(
            f"已扫描到 {len(ips)} 个内网地址：{'、'.join(ips)}。客户端将连接 ws://{target}:{self.port_spin.value()}。"
        )
        if self._listening:
            self._set_listening(True)

    def _on_ip_changed(self, text: str) -> None:
        self.cfg["lan_ip"] = text.strip()
        self._save_cfg()
        self._update_ip_hint()
        if self._listening:
            self._set_listening(True)

    def _update_ip_hint(self) -> None:
        ip = self.current_ip()
        port = self.bridge.port() if self._listening else self.port_spin.value()
        self.ip_hint.setText(f"客户端将连接 ws://{ip}:{port}（重新生成 exe 即可同步新地址与端口）。")

    def _save_cfg(self) -> None:
        save_config(self._config_path, self.cfg)

    def _apply_config_to_widgets(self) -> None:
        self.port_spin.blockSignals(True)
        self.port_spin.setValue(int(self.cfg.get("port", 7891)))
        self.port_spin.blockSignals(False)
        self.points_spin.blockSignals(True)
        self.points_spin.setValue(int(self.cfg.get("points_per_question", 1)))
        self.points_spin.blockSignals(False)
        self.max_attempts_spin.blockSignals(True)
        self.max_attempts_spin.setValue(int(self.cfg.get("max_attempts_per_ip", 0)))
        self.max_attempts_spin.blockSignals(False)
        self.max_minutes_spin.blockSignals(True)
        self.max_minutes_spin.setValue(int(self.cfg.get("max_exam_minutes", 0)))
        self.max_minutes_spin.blockSignals(False)
        self.shuffle_check.blockSignals(True)
        self.shuffle_check.setChecked(bool(self.cfg.get("shuffle_questions", False)))
        self.shuffle_check.blockSignals(False)
        self.explain_check.blockSignals(True)
        self.explain_check.setChecked(bool(self.cfg.get("show_explanation_after_exam", False)))
        self.explain_check.blockSignals(False)
        self.explain_exhausted_check.blockSignals(True)
        self.explain_exhausted_check.setChecked(
            bool(self.cfg.get("show_explanation_when_attempts_exhausted", False))
        )
        self.explain_exhausted_check.blockSignals(False)
        self.integrity_check.blockSignals(True)
        self.integrity_check.setChecked(bool(self.cfg.get("client_integrity_check", True)))
        self.integrity_check.blockSignals(False)
        self.block_tampered_check.blockSignals(True)
        self.block_tampered_check.setChecked(bool(self.cfg.get("block_tampered_reconnect", True)))
        self.block_tampered_check.blockSignals(False)
        self.screenshot_check.blockSignals(True)
        self.screenshot_check.setChecked(bool(self.cfg.get("prevent_screenshot", False)))
        self.screenshot_check.blockSignals(False)
        self.service.set_points(self.points_spin.value())
        self.service.set_limits(
            self.max_attempts_spin.value(),
            self.max_minutes_spin.value(),
            self.shuffle_check.isChecked(),
            self.explain_check.isChecked(),
            self.explain_exhausted_check.isChecked(),
            self.integrity_check.isChecked(),
            self.block_tampered_check.isChecked(),
            prevent_screenshot=self.screenshot_check.isChecked(),
        )
        self._update_limits_hint()

    def _update_limits_hint(self) -> None:
        attempts = self.max_attempts_spin.value()
        minutes = self.max_minutes_spin.value()
        ip_text = "不限同一 IP 测试次数" if attempts <= 0 else f"同一 IP 最多测试 {attempts} 次"
        time_text = "不限单次考试时长" if minutes <= 0 else f"单次考试最长 {minutes} 分钟"
        self.limits_hint.setText(f"当前设置：{ip_text}，{time_text}。")

    def _on_limits_changed(self, _value: int = 0) -> None:
        attempts = int(self.max_attempts_spin.value())
        minutes = int(self.max_minutes_spin.value())
        self.cfg["max_attempts_per_ip"] = attempts
        self.cfg["max_exam_minutes"] = minutes
        self._save_cfg()
        self.service.set_limits(attempts, minutes)
        self._update_limits_hint()
        self._set_status(f"设置已保存：{self.limits_hint.text()}")

    def _on_shuffle_toggled(self, checked: bool) -> None:
        self.cfg["shuffle_questions"] = bool(checked)
        self._save_cfg()
        self.service.set_limits(shuffle_questions=bool(checked))
        self._set_status("已开启打乱出题顺序：下一位开始测试的考生将拿到不同顺序" if checked else "已关闭打乱出题顺序")

    def _push_limits_to_clients(self) -> None:
        """把最新的解析开关/考试态立即推给允许接收的在线客户端（客户端据此刷新“查看解析”入口）。

        已判定篡改/封禁或尚未通过完整性校验的会话不推送：不给被拒客户端发送剩余次数等无用数据。
        """
        now = time.time()
        for cid, s in list(self.service.sessions.items()):
            if not self.service.should_push(s):
                continue
            self.bridge.send_json(cid, self.service._limits_message(s, now))

    def _on_explain_toggled(self, checked: bool) -> None:
        self.cfg["show_explanation_after_exam"] = bool(checked)
        self._save_cfg()
        self.service.set_limits(show_explanation=bool(checked))
        self._push_limits_to_clients()
        if checked and not self.service.state.has_started:
            self._set_status("已开启：考试结束后考生可查看题目解析（本轮考试尚未开始，开始前不可查看）")
        else:
            self._set_status("已开启：考试结束后考生可查看题目解析" if checked else "已关闭：考试结束后不提供题目解析")

    def _on_explain_exhausted_toggled(self, checked: bool) -> None:
        self.cfg["show_explanation_when_attempts_exhausted"] = bool(checked)
        self._save_cfg()
        self.service.set_limits(show_explanation_when_attempts_exhausted=bool(checked))
        self._push_limits_to_clients()
        self._set_status(
            "已开启：次数用完后考生可查看题目解析" if checked else "已关闭：次数用完后不提供题目解析"
        )

    def _on_integrity_toggled(self, checked: bool) -> None:
        self.cfg["client_integrity_check"] = bool(checked)
        self._save_cfg()
        self.service.set_limits(verify_integrity=bool(checked))
        self._set_status(
            "已开启客户端完整性校验：客户端输入姓名后上报哈希校验，不一致将提示篡改并断开"
            if checked
            else "已关闭客户端完整性校验：不校验客户端哈希，任何客户端均可连接"
        )

    def _on_screenshot_toggled(self, checked: bool) -> None:
        self.cfg["prevent_screenshot"] = bool(checked)
        self._save_cfg()
        self.service.set_limits(prevent_screenshot=bool(checked))
        self._push_limits_to_clients()
        self._set_status(
            "已开启客户端防截屏：窗口级捕获排除/快捷键拦截，已实时推送给在线客户端"
            if checked
            else "已关闭客户端防截屏：客户端恢复普通显示与复制"
        )

    def _on_block_tampered_toggled(self, checked: bool) -> None:
        self.cfg["block_tampered_reconnect"] = bool(checked)
        self._save_cfg()
        self.service.set_limits(block_tampered_reconnect=bool(checked))
        self._set_status(
            "已开启：检测到篡改的 IP 在本轮考试内禁止再次连接（重新开始考试后解除）"
            if checked
            else "已关闭：检测到篡改仅断开当前连接，同 IP 仍可重新连接"
        )

    def _check_timeouts(self) -> None:
        """定时器回调：把到期的会话标记结束并立即推送 exam_timeout。"""
        for target, payload in self.service.check_timeouts():
            self.bridge.send_json(target, payload)

    def start_server(self, initial_error_ok: bool = False) -> bool:
        ip = self.current_ip() or "127.0.0.1"
        port = self.port_spin.value()
        ok, err = self.bridge.start(port)
        if not ok:
            self._set_listening(False)
            self.cfg["lan_ip"] = ip
            self._save_cfg()
            if not initial_error_ok:
                QMessageBox.warning(self, "无法监听端口", f"端口 {port} 启动失败：{err}\n请更换端口后点击“应用并重启监听”。")
            self._set_status(f"端口 {port} 监听失败：{err}")
            return False
        self.cfg["lan_ip"] = ip
        self.cfg["port"] = int(self.bridge.port())
        self._save_cfg()
        self._set_listening(True)
        self._update_ip_hint()
        self._set_status(f"服务已启动，监听 {ip}:{self.bridge.port()}")
        return True

    def _apply_port(self) -> None:
        new_port = self.port_spin.value()
        if self._listening and self.bridge.port() == new_port:
            self._set_status(f"当前已在端口 {new_port} 监听，无需重启")
            return
        old_port = self.bridge.port() if self._listening else int(self.cfg.get("port", 7891))
        was_running = self._listening
        # 先停止旧监听，再尝试新端口
        if was_running:
            self.bridge.stop()
            self.service.stop_exam()
            # 重启监听视为重置：回到“本轮未开始”，旧轮次的解析权限一并失效
            self.service.reset_exam_round()
            self._sync_exam_button()
            self.refresh_table()
        ok, err = self.bridge.start(new_port)
        if not ok:
            # 新端口失败：回滚到原端口（若原端口仍可用）
            restored = False
            if was_running:
                ok2, _ = self.bridge.start(old_port)
                if ok2:
                    restored = True
                    self._set_listening(True)
                    self._update_ip_hint()
            if not restored:
                self._set_listening(False)
            QMessageBox.warning(
                self, "端口启动失败",
                f"端口 {new_port} 启动失败：{err}\n" + (f"已恢复在原端口 {old_port} 监听。" if restored else "请更换其他端口后重试。"),
            )
            return
        self.cfg["port"] = int(self.bridge.port())
        self._save_cfg()
        self._set_listening(True)
        self._update_ip_hint()
        self._set_status(f"已切换端口并重启监听：{self.bridge.port()}，考试状态已重置，请重新生成客户端 HTML")

    # ------------------------------------------------------------------ 题库
    # 题库来源就是 questions 文件夹：放在里面的 *.json 会被自动识别（启动时扫描 +
    # 运行中监听文件夹变化），不需要手动导入。“导入题目文件”只是把外部文件复制进来。
    def _questions_dir_path(self) -> Path:
        """题目文件夹：优先用已存在的 questions/，不存在则创建。"""
        target = questions_dir()
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            return Path.home()
        return target

    def _scan_question_files(self) -> list[str]:
        """扫描 questions 文件夹下所有 .json 文件（按文件名排序），返回绝对路径。"""
        folder = questions_dir()
        if not folder.is_dir():
            return []
        try:
            found = [p for p in folder.iterdir() if p.is_file() and p.suffix.lower() == ".json"]
        except OSError:
            return []
        return [str(p.resolve()) for p in sorted(found, key=lambda p: p.name.lower())]

    def _watch_questions_dir(self) -> None:
        """确保正在监听 questions 文件夹（文件夹被删除重建后重新加入监听）。"""
        folder = questions_dir()
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError:
            return
        watched = self._dir_watcher.directories()
        path = str(folder)
        if path not in watched:
            for old in watched:
                self._dir_watcher.removePath(old)
            self._dir_watcher.addPath(path)

    def _on_questions_dir_changed(self, _path: str = "") -> None:
        # 文件复制/删除往往连续触发多次事件，稍作合并后再刷新
        self._dir_refresh_timer.start()

    def _refresh_from_questions_dir(self) -> None:
        """文件夹内容变化：有增删改时自动刷新下拉列表与当前题库。"""
        self._watch_questions_dir()
        files = self._scan_question_files()
        if files == list(self.cfg.get("files", [])):
            # 列表没变时仍检查当前文件是否被原地修改（mtime/大小变化）
            active = self.cfg.get("active_file", "")
            if self._file_signature(active) == self._active_signature:
                return
        self._reload_file_choices()

    @staticmethod
    def _file_signature(path: str) -> tuple[str, int, int] | None:
        try:
            st = Path(path).stat()
        except OSError:
            return None
        return (str(Path(path).resolve()), int(st.st_mtime_ns), int(st.st_size))

    def _reload_file_choices(self) -> None:
        """按 questions 文件夹的实际内容重建下拉列表，并加载当前选中的题库。"""
        files = self._scan_question_files()
        self.cfg["files"] = files
        active = self.cfg.get("active_file", "")
        if active not in files:
            active = files[0] if files else ""
        self.cfg["active_file"] = active
        self.file_combo.blockSignals(True)
        self.file_combo.clear()
        for idx, f in enumerate(files):
            self.file_combo.addItem(_short_name(f), f)
            # 显式写入列表项前景/背景色：不依赖平台调色板，避免深色主题下白底白字
            self.file_combo.setItemData(idx, QColor("#1f2d49"), Qt.ForegroundRole)
            self.file_combo.setItemData(idx, QColor("#ffffff"), Qt.BackgroundRole)
        if active:
            self.file_combo.setCurrentIndex(files.index(active))
        self.file_combo.blockSignals(False)
        self._apply_active_file(active, save=False)

    def _on_file_changed(self, _index: int) -> None:
        path = self.file_combo.currentData() or ""
        if path and path != self.cfg.get("active_file", ""):
            self._apply_active_file(path, save=True)

    def _apply_active_file(self, path: str, save: bool) -> None:
        if not path:
            self._questions = []
            self.cfg["active_file"] = ""
            self._active_signature = None
            self.service.set_questions([])
            self.bank_info.setText(
                "questions 文件夹里还没有题目文件。把 JSON 题库放进该文件夹会自动识别，也可以点击“导入题目文件”复制进来。"
            )
            # 没有可用题库：回到“考试未开始”，旧轮次/旧题库的解析权限一并失效
            self._set_exam_running(False, silent=True)
            self.service.reset_exam_round()
            self._push_limits_to_clients()
            return
        signature = self._file_signature(path)
        if (
            signature is not None
            and signature == self._active_signature
            and path == self.cfg.get("active_file", "")
        ):
            # 当前题库内容未变（例如文件夹里只是新增了别的文件）：保持现状，不打断考试
            return
        try:
            questions = load_questions(path)
        except QuestionFileError as exc:
            self._questions = []
            self.cfg["active_file"] = ""
            self._active_signature = None
            self.bank_info.setText(f"题目文件无法加载：{_short_name(path)} —— {exc}")
            self._set_exam_running(False, silent=True)
            # 题目文件不可用：清空题目并回到“未开始”，避免用旧题库的解析/状态继续
            self._questions = []
            self.service.set_questions([])
            self.service.reset_exam_round()
            self._push_limits_to_clients()
            if save:
                self._save_cfg()
            return
        self._questions = questions
        self.cfg["active_file"] = path
        self._active_signature = signature
        self.service.set_questions(questions)
        self.bank_info.setText(
            f"已加载 {_short_name(path)}：共 {len(questions)} 题，首题 id = {questions[0]['id']}，末题 id = {questions[-1]['id']}。"
            "下发给客户端的数据已去除 answer 字段。"
        )
        # 切换/更新题库后结束当前考试，等待老师重新点击“开始考试”
        if self.service.state.running:
            self._set_exam_running(False, silent=True)
            self.exam_hint.setText("题目文件已切换或更新，考试已结束。请确认后重新点击“开始考试”。")
        # 题库变了就回到“考试未开始”：即使旧轮次已结束且开启了“考试结束后查看解析”，
        # 也不能用新题库直接提供“上一轮”的解析，必须老师重新开始并结束本轮。
        self.service.reset_exam_round()
        self._push_limits_to_clients()
        if save:
            self._save_cfg()
            self._set_status(f"当前题目文件：{_short_name(path)}（共 {len(questions)} 题）")

    def _import_files(self) -> None:
        """导入 = 把所选 JSON 文件复制到 questions 文件夹，随后自动识别并出现在下拉列表中。"""
        start_dir = questions_dir() if questions_dir().is_dir() else Path.home()
        paths, _ = QFileDialog.getOpenFileNames(
            self, "导入题目文件（可多选，将复制到 questions 文件夹）", str(start_dir),
            "JSON 题目文件 (*.json);;所有文件 (*.*)",
        )
        if not paths:
            return
        target_dir = self._questions_dir_path()
        added: list[str] = []
        renamed: list[str] = []
        already: list[str] = []
        errors: list[str] = []
        for raw in paths:
            source = Path(raw).resolve()
            try:
                load_questions(source)  # 先校验，非法 JSON 不复制
            except QuestionFileError as exc:
                errors.append(f"{source.name}：{exc}")
                continue
            try:
                target_dir = self._questions_dir_path()
                dst = (target_dir / source.name).resolve()
                if dst.parent == source.parent:
                    already.append(source.name)
                    continue
                if dst.exists():
                    if dst.read_bytes() == source.read_bytes():
                        already.append(source.name)
                        continue
                    # 同名但内容不同：不覆盖已有题库，自动改名保存
                    stem, suffix = source.stem, source.suffix
                    n = 2
                    while True:
                        candidate = target_dir / f"{stem} ({n}){suffix}"
                        if not candidate.exists():
                            dst = candidate.resolve()
                            break
                        n += 1
                    renamed.append(f"{source.name} → {dst.name}")
                shutil.copy2(source, dst)
                added.append(str(dst))
            except OSError as exc:
                errors.append(f"{source.name}：复制失败（{exc}）")
        had_active = bool(self.cfg.get("active_file")) and bool(self.file_combo.currentData())
        if added:
            if not had_active:
                self.cfg["active_file"] = added[0]
            self._save_cfg()
            self._reload_file_choices()
            if self.file_combo.count():
                idx = self.file_combo.findData(self.cfg.get("active_file", ""))
                if idx >= 0:
                    self.file_combo.setCurrentIndex(idx)
        if errors:
            QMessageBox.warning(self, "部分文件导入失败", "\n".join(errors))
        parts: list[str] = []
        if added:
            parts.append(f"已复制 {len(added)} 个题目文件到 questions 文件夹")
        if renamed:
            parts.append("同名文件已自动改名：" + "、".join(renamed))
        if already:
            parts.append(f"{len(already)} 个文件已在 questions 文件夹中")
        if parts:
            self._set_status("；".join(parts))
        elif not errors:
            self._set_status("没有可导入的题目文件")

    def _open_questions_dir(self) -> None:
        """在系统文件管理器中打开题目文件夹，方便直接放入/编辑 JSON 题库。"""
        target = self._questions_dir_path()
        if not QDesktopServices.openUrl(QUrl.fromLocalFile(str(target))):
            QMessageBox.warning(self, "打开失败", f"无法打开题目文件夹：\n{target}\n请手动前往该目录。")
            return
        count = len(self._scan_question_files())
        self._set_status(f"已打开题目文件夹：{target}（当前 {count} 个 JSON 文件，放入即自动识别）")

    def _remove_file(self) -> None:
        """删除当前选中的题目文件（仅限 questions 文件夹内的文件，删除前确认）。"""
        idx = self.file_combo.currentIndex()
        if idx < 0:
            return
        path = self.file_combo.currentData()
        if not path:
            return
        target = Path(path)
        try:
            in_questions = target.resolve().parent == questions_dir().resolve()
        except OSError:
            in_questions = False
        if not in_questions:
            self._reload_file_choices()
            return
        answer = QMessageBox.question(
            self,
            "删除题目文件",
            f"确定要从 questions 文件夹删除“{_short_name(path)}”吗？\n\n删除后无法恢复。",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        try:
            target.unlink()
        except OSError as exc:
            QMessageBox.warning(self, "删除失败", f"无法删除题目文件：\n{target}\n\n{exc}")
            return
        self.cfg["files"] = [f for f in self.cfg.get("files", []) if f != path]
        if self.cfg.get("active_file") == path:
            self.cfg["active_file"] = ""
        self._save_cfg()
        self._reload_file_choices()
        self._set_status(f"已删除题目文件 {_short_name(path)}，下拉列表已自动更新")

    # ------------------------------------------------------------------ 考试控制
    def _sync_exam_button(self) -> None:
        running = self.service.state.running
        self.btn_exam.setText("停止考试" if running else "开始考试")
        self.btn_exam.setProperty("running", "true" if running else "false")
        self.btn_exam.style().unpolish(self.btn_exam)
        self.btn_exam.style().polish(self.btn_exam)

    def _set_exam_running(self, running: bool, silent: bool = False) -> None:
        if running:
            self.service.start_exam(self._questions, self.points_spin.value())
            self.exam_hint.setText(
                f"考试进行中：共 {len(self._questions)} 题，每题 {self.points_spin.value()} 分，满分 {len(self._questions) * self.points_spin.value()} 分。"
                "已允许向客户端下发题目。"
                + ("已开启打乱出题顺序。" if self.shuffle_check.isChecked() else "")
            )
            # 新一轮开始：主动推送给在线客户端，使“次数已用完”的客户端恢复可用
            for target, payload in self.service.exam_started_notifications():
                self.bridge.send_json(target, payload)
        else:
            was_running = self.service.state.running
            stopped = self.service.stop_exam()
            if was_running:
                # 主动通知所有已连接客户端，无需等它们下一次请求
                for target, payload in stopped:
                    self.bridge.send_json(target, payload)
            if not silent:
                self.exam_hint.setText("考试已结束：不再下发题目数据。重新开始将清空本轮成绩与进度。")
        self._sync_exam_button()
        self.refresh_table()

    def _toggle_exam(self) -> None:
        if self.service.state.running:
            self._set_exam_running(False)
            self._set_status("考试已结束，已通知在线客户端“考试已停止”")
            return
        if not self._questions:
            QMessageBox.information(self, "没有题目", "请先导入并选择一个可用的题目文件，再开始考试。")
            return
        self.cfg["points_per_question"] = self.points_spin.value()
        self._save_cfg()
        self._set_exam_running(True)
        self._set_status(f"考试已开始：共 {len(self._questions)} 题，每题 {self.points_spin.value()} 分")

    def _on_points_changed(self, value: int) -> None:
        self.cfg["points_per_question"] = int(value)
        self._save_cfg()
        if self.service.state.running:
            self.service.set_points(int(value))
            self.exam_hint.setText(
                f"考试进行中：共 {len(self._questions)} 题，每题 {value} 分，满分 {len(self._questions) * value} 分。"
            )

    # ------------------------------------------------------------------ WebSocket 事件
    def _find_session_row(self, cid: str) -> int:
        try:
            return self._row_ids.index(cid)
        except ValueError:
            return -1

    def _on_client_connected(self, cid: str, ip: str) -> None:
        self.service.client_connected(cid, ip)
        s = self.service.sessions.get(cid)
        if s is not None and getattr(s, "ban_kind", ""):
            # 被临时/永久封禁的 IP 再连接：只发送封禁提示并断开，不进入列表
            self.bridge.send_json(cid, self.service.ban_notice_for_session(s))
            self.bridge.close_client(cid, 1008, s.ban_kind)
            scope = "封禁" if s.ban_kind == "permanent_ban" else "临时封禁"
            self._set_status(f"已拒绝客户端 {ip}：该 IP 已被{scope}（已断开）")
            self.refresh_table()
            return
        if s is not None and getattr(s, "duplicate_rejected", False):
            # 同一 IP 已有客户端正在测试：立即把拒绝错误发给第二个连接并断开，不进入列表
            self.bridge.send_json(cid, self.service._duplicate_client_error())
            self._reject_duplicate_client(cid, ip)
            return
        self._set_status(f"客户端已连接：{ip}")

    def _on_client_disconnected(self, cid: str) -> None:
        self.service.client_disconnected(cid)

    def _on_message(self, cid: str, ip: str, payload: Any) -> None:
        for target, reply in self.service.handle(cid, ip, payload):
            self.bridge.send_json(target, reply)
            if isinstance(reply, dict) and reply.get("type") == "server_notice":
                action = reply.get("action")
                if action in ("temp_ban", "ban_forever"):
                    self.bridge.close_client(cid, 1008, action)
                continue
            if isinstance(reply, dict) and reply.get("type") == "result" and reply.get("teacher_action") == "force_submit":
                self._set_status(f"{reply.get('name') or '考生'} 已交卷，成绩 {reply.get('score')} 分")
                continue
            if isinstance(reply, dict) and reply.get("type") == "error":
                code = reply.get("code")
                if code == CLIENT_TAMPERED_CODE:
                    # 客户端哈希校验不通过：已回复“检测到客户端篡改，拒绝连接”，随即断开该连接
                    self._reject_tampered_client(cid, ip)
                elif code == IP_TAMPER_BANNED_CODE:
                    # 本轮被封禁的 IP 重新连接：已回复“此ip因篡改客户端被封禁 / 请联系老师”，随即断开
                    self._reject_banned_client(cid, ip)
                elif code == DUPLICATE_CLIENT_CODE:
                    # 同一 IP 已有客户端正在测试：拒绝第二个连接并断开
                    self._reject_duplicate_client(cid, ip)
        if isinstance(payload, dict) and payload.get("type") == "screenshot_attempt":
            s = self.service.sessions.get(cid)
            if s is not None and self.service.state.prevent_screenshot:
                method = s.last_screenshot_method or "截屏操作"
                self._set_status(f"{s.name or ip} 触发了防截屏保护（{method}）")

    def _reject_tampered_client(self, cid: str, ip: str) -> None:
        self.bridge.close_client(cid, 1008, CLIENT_TAMPERED_CODE)
        self._set_status(f"已拒绝客户端 {ip}：{CLIENT_TAMPERED}（已断开）")
        self.refresh_table()

    def _reject_banned_client(self, cid: str, ip: str) -> None:
        self.bridge.close_client(cid, 1008, IP_TAMPER_BANNED_CODE)
        self._set_status(f"已拒绝客户端 {ip}：{IP_TAMPER_BANNED}（已断开）")
        self.refresh_table()

    def _reject_duplicate_client(self, cid: str, ip: str) -> None:
        self.bridge.close_client(cid, 1008, DUPLICATE_CLIENT_CODE)
        self._set_status(f"已拒绝客户端 {ip}：{DUPLICATE_CLIENT}（已断开）")
        self.refresh_table()

    # ------------------------------------------------------------------ 右键客户端操作
    def _feedback(self, title: str, text: str, warning: bool = False) -> None:
        """操作反馈：状态栏 + 弹窗提示（例如“消息发送成功”）。"""
        self._set_status(text)
        if warning:
            QMessageBox.warning(self, title, text)
        else:
            QMessageBox.information(self, title, text)

    def _save_reason_presets(self, presets: list[str]) -> None:
        self.cfg["reason_presets"] = list(presets)
        self._save_cfg()
        self._set_status(f"已保存原因预设（共 {len(presets)} 条）")

    def _ask_reason(
        self,
        window_title: str,
        heading: str,
        reason_label: str,
        default_reason: str,
        confirm_text: str = "确定",
    ) -> tuple[bool, str]:
        """弹出原因对话框；返回 (是否确定, 原因)；空输入时使用 default_reason。"""
        presets = self.cfg.get("reason_presets")
        if not isinstance(presets, list):
            presets = list(DEFAULT_REASON_PRESETS)
        dlg = ReasonDialog(
            self, window_title, heading, reason_label, presets, default_reason,
            confirm_text, on_presets_changed=self._save_reason_presets,
        )
        self.last_reason_dialog = dlg
        if dlg.exec() == QDialog.Accepted:
            return True, dlg.reason()
        return False, ""

    def _ask_message(self, recipient_label: str) -> tuple[bool, str]:
        text, ok = QInputDialog.getText(self, "发送消息", f"发送给 {recipient_label} 的消息：")
        if not ok:
            return False, ""
        return True, (text or "").strip()

    @staticmethod
    def _session_label(s: Any) -> str:
        return f"{s.name or '未填写姓名'}({s.ip})"

    def _resolve_action_session(self, cid: str) -> Any:
        """右键/反馈操作实际作用的会话。

        同一 IP 在列表中可能仍显示已完成测试的旧会话（保成绩行），但此时客户端可能已重新连上：
        只要该 IP 有在线连接，断开连接/发送消息/立即交卷/封禁等操作都应作用于这个在线会话，
        不能再把列表里的旧会话 id 当作“离线客户端”。
        """
        s = self.service.sessions.get(cid)
        if s is None:
            return None
        if s.connected and not getattr(s, "duplicate_rejected", False) and not getattr(s, "ban_kind", ""):
            return s
        for other in reversed(list(self.service.sessions.values())):
            if (
                other.ip == s.ip
                and other.connected
                and not getattr(other, "duplicate_rejected", False)
                and not getattr(other, "ban_kind", "")
            ):
                return other
        return s

    def _resolve_action_cid(self, cid: str) -> str | None:
        s = self._resolve_action_session(cid)
        return s.client_id if s is not None else None

    def _build_client_context_menu(self, cid: str) -> QMenu:
        menu = QMenu(self)
        s = self._resolve_action_session(cid)
        if s is not None:
            cid = s.client_id
        ip = s.ip if s is not None else ""
        temp_banned = bool(ip and ip in self.service.ip_temp_bans)
        perm_banned = bool(ip and ip in self.service.ip_permanent_bans)
        act_disconnect = menu.addAction("断开连接")
        act_disconnect.triggered.connect(lambda _checked=False, cid=cid: self._action_disconnect_client(cid))
        act_submit = menu.addAction("立即交卷")
        act_submit.triggered.connect(lambda _checked=False, cid=cid: self._action_force_submit_client(cid))
        act_add_attempts = menu.addAction("设置考试次数")
        act_add_attempts.triggered.connect(lambda _checked=False, cid=cid: self._action_add_attempts(cid))
        act_add_time = menu.addAction("设置剩余时间")
        act_add_time.triggered.connect(lambda _checked=False, cid=cid: self._action_add_time(cid))
        act_temp = menu.addAction("解除临时封禁" if temp_banned else "临时封禁该ip")
        if perm_banned:
            act_temp.setEnabled(False)
        elif temp_banned:
            act_temp.triggered.connect(lambda _checked=False, cid=cid: self._action_unban_client(cid, False))
        else:
            act_temp.triggered.connect(lambda _checked=False, cid=cid: self._action_ban_client(cid, False))
        act_perm = menu.addAction("解除封禁" if perm_banned else "封禁该ip")
        if perm_banned:
            act_perm.triggered.connect(lambda _checked=False, cid=cid: self._action_unban_client(cid, True))
        else:
            act_perm.triggered.connect(lambda _checked=False, cid=cid: self._action_ban_client(cid, True))
        menu.addSeparator()
        act_msg = menu.addAction("发送消息")
        act_msg.triggered.connect(lambda _checked=False, cid=cid: self._action_send_message(cid))
        return menu

    def _show_client_context_menu(self, pos: Any) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0 or row >= len(self._row_ids):
            return
        cid = self._row_ids[row]
        if cid not in self.service.sessions:
            return
        menu = self._build_client_context_menu(cid)
        menu.exec(self.table.viewport().mapToGlobal(pos))

    def _action_disconnect_client(self, cid: str) -> None:
        s = self._resolve_action_session(cid)
        if s is None:
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        cid = s.client_id
        label = self._session_label(s)
        ok, reason = self._ask_reason(
            "断开连接", f"确定断开与{label}的连接吗", "断开连接原因", DEFAULT_DISCONNECT_REASON, "确定断开",
        )
        if not ok:
            return
        if not s.connected:
            self._feedback("无法断开", f"客户端 {label} 当前未连接。", warning=True)
            return
        payload = self.service.teacher_disconnect(cid, reason)
        if payload is None:
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        self.bridge.send_json(cid, payload)
        self.bridge.close_client(cid, 1008, "server_disconnect")
        self._feedback("操作成功", f"已断开与{label}的连接，对方重新连接后将重新开始测试。")
        self.refresh_table()

    def _action_force_submit_client(self, cid: str) -> None:
        s = self._resolve_action_session(cid)
        if s is None:
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        cid = s.client_id
        label = self._session_label(s)
        ok, reason = self._ask_reason(
            "立即交卷", f"确定要求{label}立即交卷吗", "立即交卷原因", DEFAULT_SUBMIT_REASON, "确定交卷",
        )
        if not ok:
            return
        payload = self.service.teacher_force_submit(cid, reason)
        if payload is None:
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        if s.connected:
            if payload.get("type") == "teacher_force_submit":
                self.bridge.send_json(cid, payload)
                self._feedback("操作成功", f"已通知{label}立即交卷，正在结算成绩。")
            elif not s.finished and not s.attempt_counted and s.started_at is None:
                # 客户端尚未开始考试：不向客户端发送任何提示，只在服务端告知老师
                self._feedback("操作成功", f"{label} 尚未开始答题，无需交卷。")
            else:
                self.bridge.send_json(cid, payload)
                self._feedback("操作成功", f"已告知{label}：当前无需交卷。")
        else:
            self._feedback("操作成功", f"客户端 {label} 当前离线，无法通知其立即交卷。")
        self.refresh_table()

    @staticmethod
    def _attempts_display(remaining: int | None) -> str:
        return "不限" if remaining is None else f"{remaining} 次"

    def _remaining_time_display(self, s: Any) -> str:
        if self.service.state.max_exam_minutes <= 0:
            return "不限"
        if s.finished:
            return "已结束"
        if s.started_at is None or not s.attempt_counted:
            return "未开始"
        remaining = self.service.remaining_seconds(s, time.time())
        if remaining is None:
            return "不限"
        return self._fmt_elapsed_ms(int(remaining) * 1000)

    def _ask_amount(
        self,
        window_title: str,
        heading: str,
        info_text: str,
        amount_label: str,
        default_amount: int,
        suffix: str,
        confirm_text: str,
        minimum: int = 1,
        maximum: int = 999,
    ) -> int | None:
        dlg = AmountDialog(
            self, window_title, heading, info_text, amount_label,
            default_amount, suffix, confirm_text, minimum, maximum,
        )
        if dlg.exec() != QDialog.Accepted:
            return None
        return dlg.amount()

    def _action_add_attempts(self, cid: str) -> None:
        """右键“设置考试次数”：正数增加、负数减少选中客户端本轮剩余可测试次数（默认 +1 次）。"""
        s = self._resolve_action_session(cid)
        if s is None:
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        cid = s.client_id
        label = self._session_label(s)
        before = self.service.remaining_attempts(s.ip)
        amount = self._ask_amount(
            "设置考试次数",
            f"设置{label}的考试次数",
            f"剩余次数：{self._attempts_display(before)}",
            "设置次数（正数增加，负数减少）：",
            1,
            "次",
            "确定设置",
            minimum=-999,
            maximum=999,
        )
        if amount is None:
            return
        if not self.service.teacher_add_attempts(cid, amount):
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        after = self.service.remaining_attempts(s.ip)
        self._push_limits_to_clients()
        if amount == 0:
            text = f"{label} 的考试次数未修改（设置 0 次）"
        elif after is None:
            text = f"已为{label}设置考试次数 {amount:+d} 次（当前不限次数）"
        else:
            text = f"已为{label}设置考试次数 {amount:+d} 次，当前剩余次数：{self._attempts_display(after)}"
        self._feedback("操作成功", text)
        self.refresh_table()

    def _action_add_time(self, cid: str) -> None:
        """右键“设置剩余时间”：正数增加、负数减少选中客户端当前作答的剩余分钟数。"""
        s = self._resolve_action_session(cid)
        if s is None:
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        cid = s.client_id
        label = self._session_label(s)
        before_text = self._remaining_time_display(s)
        minutes = self._ask_amount(
            "设置剩余时间",
            f"设置{label}的剩余时间",
            f"剩余时间：{before_text}",
            "设置时间（正数增加，负数减少）：",
            1,
            "分钟",
            "确定设置",
            minimum=-1440,
            maximum=1440,
        )
        if minutes is None:
            return
        if not self.service.teacher_add_time(cid, minutes):
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        after_text = self._remaining_time_display(s)
        self._push_limits_to_clients()
        if minutes == 0:
            text = f"{label} 的剩余时间未修改（设置 0 分钟）"
        elif self.service.state.max_exam_minutes <= 0:
            text = f"已为{label}设置剩余时间 {minutes:+d} 分钟（当前不限考试时间）"
        else:
            text = f"已为{label}设置剩余时间 {minutes:+d} 分钟，当前剩余时间：{after_text}"
        self._feedback("操作成功", text)
        self.refresh_table()

    def _action_ban_client(self, cid: str, permanent: bool) -> None:
        s = self._resolve_action_session(cid)
        if s is None:
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        cid = s.client_id
        label = self._session_label(s)
        if permanent:
            title, heading = "封禁该ip", f"确定封禁{label}吗"
            reason_label, default_reason, confirm_text = "封禁原因", DEFAULT_PERMANENT_BAN_REASON, "确定封禁"
        else:
            title, heading = "临时封禁该ip", f"确定临时封禁{label}吗"
            reason_label, default_reason, confirm_text = "临时封禁原因", DEFAULT_TEMP_BAN_REASON, "确定临时封禁"
        ok, reason = self._ask_reason(title, heading, reason_label, default_reason, confirm_text)
        if not ok:
            return
        payload = self.service.teacher_ban_ip(cid, reason, permanent=permanent)
        if payload is None:
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        if s.connected:
            self.bridge.send_json(cid, payload)
            self.bridge.close_client(cid, 1008, "ban_forever" if permanent else "temp_ban")
        if permanent:
            text = f"已封禁{label}，重启服务端后会自动解除。"
        else:
            text = f"已临时封禁{label}，本轮考试结束或开始新一轮后会自动解除。"
        if not s.connected:
            text += "（客户端当前离线，限制已记录）"
        self._feedback("操作成功", text)
        self.refresh_table()

    def _action_unban_client(self, cid: str, permanent: bool) -> None:
        s = self._resolve_action_session(cid)
        if s is None:
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        cid = s.client_id
        label = self._session_label(s)
        kind = self.service.teacher_unban_ip(cid, permanent=permanent)
        if kind is None:
            what = "封禁" if permanent else "临时封禁"
            self._feedback("操作失败", f"{label} 当前没有被{what}。", warning=True)
            return
        if kind == "permanent_ban":
            self._feedback("操作成功", f"已解除对 {label} 的封禁。")
        else:
            self._feedback("操作成功", f"已解除对 {label} 的临时封禁。")
        self.refresh_table()

    def _action_send_message(self, cid: str) -> None:
        s = self._resolve_action_session(cid)
        if s is None:
            self._feedback("操作失败", "找不到该客户端会话。", warning=True)
            return
        cid = s.client_id
        label = self._session_label(s)
        ok, information = self._ask_message(label)
        if not ok:
            return
        if not information:
            self._feedback("发送失败", "消息内容不能为空。", warning=True)
            return
        if not s.connected:
            self._feedback("发送失败", f"客户端 {label} 当前离线，消息未发送。", warning=True)
            return
        payload = self.service.teacher_message_payload(cid, information)
        if payload is None:
            self._feedback("发送失败", "消息内容不能为空。", warning=True)
            return
        self.bridge.send_json(cid, payload)
        self._feedback("操作成功", "消息发送成功")

    # ------------------------------------------------------------------ 表格刷新
    @staticmethod
    def _session_has_attempt_progress(s: Any) -> bool:
        """该会话是否已经真正开始/完成过一次作答（用于区分“刚连上的空会话”）。"""
        return bool(
            s.finished
            or s.attempt_counted
            or s.started_at is not None
            or s.current_index > 0
            or s.answered > 0
        )

    def _visible_sessions(self) -> list[Any]:
        """客户端列表实际显示的行：同一 IP 只占一行。

        一般取该 IP 最后一次会话的状态；但若该 IP 最近一次已完成测试（交卷/超时，已有成绩），
        之后只是重新打开客户端/刷新连接（新会话尚未真正开始新的作答），仍保留显示那条已完成成绩，
        避免客户端重连后列表里的上一轮得分/状态消失。只有新会话真的开始/完成了新一轮作答才替换。
        """
        merged: dict[str, Any] = {}
        for s in list(self.service.sessions.values()):
            if getattr(s, "duplicate_rejected", False) or getattr(s, "ban_kind", ""):
                # 重复连接 / 被封禁 IP 的拒绝连接：不参与列表显示与合并
                continue
            prev = merged.get(s.ip)
            if (
                prev is not None
                and getattr(prev, "finished", False)
                and not getattr(prev, "tampered", False)
                and not getattr(s, "tampered", False)
                and not self._session_has_attempt_progress(s)
            ):
                # 新的空会话（刚连上/被拒绝/尚未开始）不覆盖已完成的成绩行；
                # 但被判定为篡改的新会话必须显示出来（带姓名与“检测到篡改”），便于老师看到是谁被拒
                continue
            merged[s.ip] = s
        return self._apply_display_order(list(merged.values()))

    def _apply_display_order(self, rows: list[Any]) -> list[Any]:
        """按“显示顺序”设置对客户端列表行排序（同一 IP 已合并为一行）。

        两种模式都把测试完成的人排在前面，正在测试及其他状态排在下方，相同状态排在一起：
        - 按提交时间显示（默认）：已完成（已结束 → 已超时）内按提交/结束时间从早到晚（最先提交的最前）；
        - 按成绩显示：已完成内先按分数从高到低，同分按提交时间从早到晚；
        - 其余状态依次为：答题中 → 等待开始 → 已连接 → 次数已用完 → 检测到篡改 → 已断开，
          同状态内保持原有顺序（超时同样按提交/结束时间或分数排序）。
        """
        mode = self.cfg.get("display_order", DISPLAY_ORDER_SUBMIT)
        if mode not in (DISPLAY_ORDER_SUBMIT, DISPLAY_ORDER_SCORE):
            mode = DISPLAY_ORDER_SUBMIT
        status_rank = {
            STATUS_FINISHED: 0,
            STATUS_TIMEOUT: 1,
            STATUS_ANSWERING: 2,
            "考试已停止": 3,
            STATUS_WAITING: 4,
            STATUS_CONNECTED: 5,
            STATUS_REJECTED: 6,
            "检测到篡改": 7,
            STATUS_DISCONNECTED: 8,
        }

        def sort_key(item: tuple[int, Any]) -> tuple[Any, ...]:
            idx, s = item
            status = self._session_view(s)["status"]
            rank = status_rank.get(status, 99)
            submitted = s.submitted_at if s.submitted_at is not None else float("inf")
            if mode == DISPLAY_ORDER_SCORE:
                return (rank, -float(s.score or 0), submitted, idx)
            return (rank, submitted, idx)

        return [s for _, s in sorted(enumerate(rows), key=sort_key)]

    def _session_view(self, s: Any) -> dict[str, Any]:
        """把会话换算成界面/导出共用的状态文字、进度与分数。"""
        total_q = self.service.state.total
        running = self.service.state.running
        if getattr(s, "tampered", False):
            status = "检测到篡改"
            progress = "—"
            score = "—"
            color = QColor("#b42318")
        elif s.rejected:
            status = STATUS_REJECTED
            progress = "—"
            score = "—"
            color = QColor("#b42318")
        elif s.finished:
            status = STATUS_TIMEOUT if s.timed_out else STATUS_FINISHED
            progress = f"{total_q}/{total_q}"
            score = f"分数：{s.score}"
            color = QColor("#b45309") if s.timed_out else QColor("#0f7b4f")
        elif not s.connected:
            status = STATUS_DISCONNECTED
            progress = f"{s.current_index}/{total_q}" if s.current_index and total_q else "—"
            score = "—"
            color = QColor("#94a3b8")
        elif not running and s.current_index == 0 and s.answered == 0 and s.started_at is None:
            status = STATUS_CONNECTED
            progress = "—"
            score = "—"
            color = QColor("#64748b")
        elif not running and (s.started_at is not None or s.current_index > 0):
            # 老师已停止本轮，正在等待客户端自动提交结算（正常瞬间完成；离线/无响应会保持该状态）
            status = "考试已停止"
            progress = f"{s.current_index}/{total_q}" if total_q and s.current_index else "—"
            score = "—"
            color = QColor("#b45309")
        elif s.started_at is not None or s.current_index > 0:
            status = STATUS_ANSWERING
            progress = f"{s.current_index}/{total_q}" if total_q else "—"
            score = "—"
            color = QColor("#1d4ed8")
        else:
            status = STATUS_WAITING
            progress = "—"
            score = "—"
            color = QColor("#64748b")
        return {"status": status, "progress": progress, "score": score, "color": color}

    def refresh_table(self) -> None:
        rows = self._visible_sessions()

        # 正在测试人数：考试进行中、已连接、已点击开始答题且尚未交卷/超时结束/被拒/被篡改的客户端数（同一 IP 只算 1 人）
        running = self.service.state.running
        active = [
            s for s in rows
            if running and s.connected and not s.finished and not getattr(s, "tampered", False)
            and s.started_at is not None
        ]
        self.dash_title.setText(f"正在测试人数：{len(active)} 人")
        # 在线人数按原始会话统计：同一 IP 有多个连接只算 1 人（即使列表行保留的是该 IP 上一轮已完成成绩）
        online = len({
            s.ip for s in self.service.sessions.values()
            if (
                s.connected
                and not getattr(s, "tampered", False)
                and not getattr(s, "duplicate_rejected", False)
                and not getattr(s, "ban_kind", "")
            )
        })
        submitted = sum(1 for s in rows if s.finished)
        self.dash_sub.setText(f"在线客户端 {online} 人 · 已提交 {submitted} 人")

        self._row_ids = [s.client_id for s in rows]
        self.table.setRowCount(len(rows))
        total_q = self.service.state.total
        for row, s in enumerate(rows):
            view = self._session_view(s)
            graded = view["status"] in (STATUS_FINISHED, STATUS_TIMEOUT)
            values = [
                s.name or "—",
                s.ip,
                view["progress"],
                view["status"],
                view["score"],
                str(s.correct) if graded else "—",
                str(total_q) if total_q else "—",
                self._remaining_attempts_text(s.ip),
                self._fmt_clock(s.started_at),
                self._fmt_clock(s.submitted_at) if graded else "—",
                self._fmt_elapsed_ms(s.elapsed_ms) if graded else "—",
            ]
            tooltips = {
                1: s.ip,
                8: self._fmt_clock_tooltip(s.started_at),
                9: self._fmt_clock_tooltip(s.submitted_at) if graded else "",
            }
            for col, text in enumerate(values):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignCenter)
                if col == 0:
                    item.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
                item.setForeground(view["color"])
                tip = tooltips.get(col, "")
                if tip:
                    item.setToolTip(tip)
                self.table.setItem(row, col, item)

    def _remaining_attempts_text(self, ip: str) -> str:
        """客户端列表“剩余次数”列：显示该 IP 本轮剩余可测试次数；不限次数显示“不限”。"""
        remaining = self.service.remaining_attempts(ip)
        return "不限" if remaining is None else str(remaining)

    @staticmethod
    def _fmt_clock(ts: float | None) -> str:
        """列表时间列：显示本机时区的 时:分:秒（完整日期时间见单元格悬停提示）。"""
        if ts is None:
            return "—"
        try:
            return datetime.fromtimestamp(float(ts)).strftime("%H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return "—"

    @staticmethod
    def _fmt_clock_tooltip(ts: float | None) -> str:
        if ts is None:
            return ""
        try:
            return datetime.fromtimestamp(float(ts)).strftime("%Y-%m-%d %H:%M:%S")
        except (OverflowError, OSError, ValueError):
            return ""

    @staticmethod
    def _fmt_elapsed_ms(ms: int | None) -> str:
        """列表“用时”列：与导出的用时格式一致（分:秒）。"""
        if ms is None or ms < 0:
            return "—"
        seconds = int(ms // 1000)
        return f"{seconds // 60:02d}:{seconds % 60:02d}"

    # ------------------------------------------------------------------ 导出成绩
    def _grade_records(self) -> list[GradeRecord]:
        """按客户端列表当前显示的行生成成绩记录（同一 IP 只取最后一次会话）。"""
        state = self.service.state
        records: list[GradeRecord] = []
        for seq, s in enumerate(self._visible_sessions(), start=1):
            view = self._session_view(s)
            # 只有正常交卷/超时结束的会话才有成绩；次数已用完、答题中、已断开的会话不导出分数
            graded = view["status"] in (STATUS_FINISHED, STATUS_TIMEOUT)
            records.append(
                GradeRecord(
                    seq=seq,
                    name=s.name or "",
                    ip=s.ip,
                    status=view["status"],
                    score=s.score if graded else None,
                    correct=s.correct if graded else None,
                    total=state.total,
                    points_per_question=state.points_per_question,
                    progress=view["progress"],
                    started_at=s.started_at,
                    submitted_at=s.submitted_at if graded else None,
                    elapsed_ms=s.elapsed_ms if graded else None,
                    integrity=self._integrity_text(s),
                )
            )
        return records

    def _integrity_text(self, s: Any) -> str:
        """成绩表“客户端完整性校验”列：未开启校验 / 检测到篡改 / 校验通过 / 未校验。"""
        if not self.service.verify_active():
            return "未开启校验"
        if getattr(s, "tampered", False):
            return "检测到篡改"
        if getattr(s, "verified", False):
            return "校验通过"
        return "未校验"

    def _export_grades(self) -> None:
        """把当前一轮成绩导出为 Excel（.xlsx）。无成绩时提示；取消保存不写文件。"""
        records = self._grade_records()
        if not records:
            QMessageBox.information(self, "暂无可导出的成绩", "当前还没有考生记录，开始考试并有人作答后再导出成绩。")
            return
        # 已交卷/已结束的排前面，其余按列表顺序，方便老师在表格里直接看成绩
        records.sort(key=lambda r: (0 if r.status in (STATUS_FINISHED, STATUS_TIMEOUT) else 1, r.seq))
        records = [replace(rec, seq=i) for i, rec in enumerate(records, start=1)]
        default_dir = generated_dir()
        try:
            default_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            default_dir = Path.home()
        default_name = FILE_PREFIX + datetime.now().strftime("%Y%m%d_%H%M%S") + FILE_SUFFIX
        suggested = str(default_dir / default_name)
        path, _ = QFileDialog.getSaveFileName(
            self, "导出成绩", suggested, "Excel 工作簿 (*.xlsx);;所有文件 (*.*)"
        )
        if not path:
            return
        title = f"{Path(self.cfg.get('active_file', '')).stem} · 考试成绩表" if self.cfg.get("active_file") else "考试成绩表"
        try:
            summary = write_grades_xlsx(path, records, title=title)
        except Exception as exc:  # noqa: BLE001 - 磁盘已满/无权限/文件被占用等都要提示老师
            QMessageBox.warning(self, "导出失败", f"写入成绩表失败：\n{exc}")
            self._set_status(f"导出成绩失败：{exc}")
            return
        self._set_status(f"成绩已导出：{summary.path}（{summary.rows} 名考生）")
        box = QMessageBox(self)
        box.setWindowTitle("成绩已导出")
        box.setIcon(QMessageBox.Information)
        box.setText(f"已导出 Excel 成绩表：\n{summary.path}\n\n共 {summary.rows} 条记录。")
        open_file = box.addButton("打开成绩表", QMessageBox.ActionRole)
        box.addButton("确定", QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() is open_file:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(summary.path)))

    # ------------------------------------------------------------------ 生成客户端
    def _generate_client(self) -> None:
        ip = self.current_ip()
        if not ip:
            QMessageBox.warning(self, "没有可用地址", "未扫描到本机内网 IP，请点击“重新扫描”。")
            return
        if not self._listening:
            QMessageBox.warning(self, "服务未启动", "请先成功启动服务监听，再生成客户端程序。")
            return
        port = self.bridge.port()
        try:
            target = generate_client_exe(ip, port, generated_dir())
        except ClientStubMissing as exc:
            QMessageBox.warning(self, "缺少客户端模板", str(exc))
            return
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, "生成失败", f"写入客户端程序失败：{exc}")
            return
        self._set_status(f"客户端程序已生成：{target}（ws://{ip}:{port}）")
        box = QMessageBox(self)
        box.setWindowTitle("客户端程序已生成")
        box.setIcon(QMessageBox.Information)
        box.setText(
            f"已生成单文件客户端程序：\n{target}\n\n连接地址：ws://{ip}:{port}\n\n"
            "已内嵌客户端 HTML 与当前服务器地址，把该 exe 发送到学生电脑，双击运行即可（无需浏览器、无需额外 HTML）。"
        )
        open_dir = box.addButton("打开所在文件夹", QMessageBox.ActionRole)
        box.addButton("确定", QMessageBox.AcceptRole)
        box.exec()
        if box.clickedButton() is open_dir:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(target.parent)))

    def closeEvent(self, event) -> None:  # noqa: N802
        self._timeout_timer.stop()
        self._dir_refresh_timer.stop()
        if self._dir_watcher.directories():
            self._dir_watcher.removePaths(self._dir_watcher.directories())
        self.bridge.stop()
        super().closeEvent(event)
