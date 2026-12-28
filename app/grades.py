"""考试成绩导出：把当前一轮的作答结果写成 Excel（.xlsx）表格。

与 Qt 解耦：只接收普通数据（快照列表、导出时间、保存路径），便于单元测试。
表格使用 openpyxl 生成，生成后立即用 openpyxl 重新读回校验，确保文件可被 Excel 打开。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from pathlib import Path
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter

# 与界面客户端列表保持一致的状态文字（顺序即导出优先级）
STATUS_FINISHED = "已结束"
STATUS_TIMEOUT = "已超时"
STATUS_ANSWERING = "答题中"
STATUS_REJECTED = "次数已用完"
STATUS_DISCONNECTED = "已断开"
STATUS_WAITING = "等待开始"
STATUS_CONNECTED = "已连接"

SHEET_TITLE = "成绩表"
FILE_PREFIX = "成绩表_"
FILE_SUFFIX = ".xlsx"

# 表头（顺序即列顺序）：(字段键, 显示名, 列宽)
COLUMNS: list[tuple[str, str, int]] = [
    ("seq", "序号", 6),
    ("name", "姓名", 16),
    ("ip", "客户端 IP", 16),
    ("status", "状态", 12),
    ("score", "分数", 9),
    ("correct", "答对题数", 11),
    ("total", "总题数", 9),
    ("points_per_question", "每题分数", 11),
    ("progress", "测试进度", 11),
    ("started_at", "开始时间", 21),
    ("submitted_at", "提交/结束时间", 21),
    ("elapsed", "用时", 12),
    ("client_id", "客户端会话 ID", 18),
]

# 直接保存到磁盘的字段：写文件失败时不会破坏界面状态
_DATETIME_KEYS = {"started_at", "submitted_at"}

_THIN = Side(style="thin", color="D9E2F3")
_BORDER = Border(left=_THIN, right=_THIN, top=_THIN, bottom=_THIN)
_HEADER_FILL = PatternFill("solid", fgColor="1E40AF")
_HEADER_FONT = Font(name="Microsoft YaHei", bold=True, color="FFFFFF", size=11)
_BODY_FONT = Font(name="Microsoft YaHei", size=10)
_TITLE_FONT = Font(name="Microsoft YaHei", bold=True, color="1F2D49", size=14)
_SUB_FONT = Font(name="Microsoft YaHei", color="475569", size=9)
_CENTER = Alignment(horizontal="center", vertical="center")
_LEFT = Alignment(horizontal="left", vertical="center")


@dataclass(frozen=True)
class GradeRecord:
    """一条成绩记录（通常对应客户端列表中的一行）。"""

    seq: int
    name: str
    ip: str
    status: str
    score: int | float | None = None
    correct: int | None = None
    total: int | None = None
    points_per_question: int | None = None
    progress: str = ""
    started_at: float | None = None
    submitted_at: float | None = None
    elapsed_ms: int | None = None
    client_id: str = ""

    def value(self, key: str) -> Any:
        if key == "elapsed":
            return self.elapsed_ms
        return getattr(self, key)

    def as_row(self) -> list[Any]:
        return [self.value(key) for key, _, _ in COLUMNS]


@dataclass(frozen=True)
class ExportSummary:
    """一次成功导出的结果信息。"""

    path: Path
    rows: int
    exported_at: datetime
    title: str


def _fmt_dt(ts: float | None) -> datetime | None:
    if ts is None:
        return None
    try:
        return datetime.fromtimestamp(float(ts))
    except (OverflowError, OSError, ValueError):
        return None


def _fmt_elapsed(ms: int | None) -> str:
    if ms is None or ms < 0:
        return "—"
    seconds = int(ms // 1000)
    return f"{seconds // 60:02d}:{seconds % 60:02d}"


def build_rows(records: list[GradeRecord]) -> list[list[Any]]:
    """把成绩记录转成可直接写入单元格的行（时间转 datetime，用时转 mm:ss）。"""
    rows: list[list[Any]] = []
    for rec in records:
        row: list[Any] = []
        for key, _, _ in COLUMNS:
            value = rec.value(key)
            if key in _DATETIME_KEYS:
                value = _fmt_dt(value)
            elif key == "elapsed":
                value = _fmt_elapsed(rec.elapsed_ms)
            elif value is None:
                value = "—"
            elif key == "progress" and not value:
                value = "—"
            row.append(value)
        rows.append(row)
    return rows


def _put_text(cell, value: Any) -> None:
    """写入文本并强制按字符串保存：考生姓名以 = + - @ 开头也不会被当成公式。"""
    cell.value = value
    if isinstance(value, str):
        cell.data_type = "s"


def write_grades_xlsx(
    path: str | Path,
    records: list[GradeRecord],
    *,
    exported_at: datetime | None = None,
    title: str = "",
) -> ExportSummary:
    """生成成绩表 xlsx。写入失败时抛出 OSError，不留下半成品文件。"""
    target = Path(path)
    if target.suffix.lower() != ".xlsx":
        target = target.with_name(target.name + ".xlsx")
    when = exported_at or datetime.now()
    rows = build_rows(records)
    title = title or "考试成绩表"

    wb = Workbook()
    ws = wb.active
    ws.title = SHEET_TITLE
    ws.sheet_view.showGridLines = False
    ncols = len(COLUMNS)
    last_col = get_column_letter(ncols)

    # 第 1 行：标题；第 2 行：导出时间与统计；第 3 行：表头；第 4 行起：数据
    ws.merge_cells(f"A1:{last_col}1")
    _put_text(ws["A1"], title)
    ws["A1"].font = _TITLE_FONT
    ws["A1"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[1].height = 30

    finished = sum(1 for r in records if r.status in (STATUS_FINISHED, STATUS_TIMEOUT))
    summary = f"导出时间：{when.strftime('%Y-%m-%d %H:%M:%S')}    考生人数：{len(records)}    已交卷/已结束：{finished} 人"
    ws.merge_cells(f"A2:{last_col}2")
    _put_text(ws["A2"], summary)
    ws["A2"].font = _SUB_FONT
    ws["A2"].alignment = Alignment(horizontal="left", vertical="center")
    ws.row_dimensions[2].height = 20

    header_row = 3
    for col, (_, header, width) in enumerate(COLUMNS, start=1):
        cell = ws.cell(row=header_row, column=col)
        _put_text(cell, header)
        cell.font = _HEADER_FONT
        cell.fill = _HEADER_FILL
        cell.alignment = _CENTER
        cell.border = _BORDER
        ws.column_dimensions[get_column_letter(col)].width = width
    ws.row_dimensions[header_row].height = 24

    for r_offset, row in enumerate(rows):
        r = header_row + 1 + r_offset
        for c, value in enumerate(row, start=1):
            cell = ws.cell(row=r, column=c)
            key = COLUMNS[c - 1][0]
            if key in _DATETIME_KEYS:
                cell.value = value
                cell.number_format = "yyyy-mm-dd hh:mm:ss"
                cell.alignment = _CENTER
            elif isinstance(value, str):
                _put_text(cell, value)
                cell.alignment = _LEFT if key in ("name", "progress", "elapsed", "client_id") else _CENTER
            else:
                cell.value = value
                cell.alignment = _CENTER
            cell.font = _BODY_FONT
            cell.border = _BORDER
        ws.row_dimensions[r].height = 20

    ws.freeze_panes = f"A{header_row + 1}"
    if rows:
        ws.auto_filter.ref = f"A{header_row}:{last_col}{header_row + len(rows)}"
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True

    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        wb.save(tmp)
        # 重新读回校验：确保是合法 xlsx 且行数/列数完整，再原子替换到目标路径
        # （临时文件后缀不是 .xlsx，openpyxl 只接受其支持的扩展名，故从内存字节读回）
        check = load_workbook(BytesIO(tmp.read_bytes()), read_only=True)
        try:
            got = check[SHEET_TITLE]
            got_rows = got.max_row
            got_cols = got.max_column
            expected_rows = header_row + len(rows)
        finally:
            check.close()
        if got_rows != expected_rows or got_cols != ncols:
            raise OSError(f"生成的表格校验失败：期望 {expected_rows} 行 × {ncols} 列，实际 {got_rows} 行 × {got_cols} 列")
        tmp.replace(target)
    except BaseException:
        try:
            target.with_name(target.name + ".tmp").unlink(missing_ok=True)
        except OSError:
            pass
        raise

    return ExportSummary(path=target, rows=len(rows), exported_at=when, title=title)


def read_back_rows(path: str | Path) -> list[list[Any]]:
    """读回成绩表的数据行（从表头下一行开始），用于测试与校验。"""
    wb = load_workbook(path, read_only=True)
    try:
        ws = wb[SHEET_TITLE]
        return [list(r) for r in ws.iter_rows(min_row=4, values_only=True)]
    finally:
        wb.close()
