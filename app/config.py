"""服务端配置读写（data/config.json）。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

# 客户端列表显示顺序（主界面“显示顺序”按钮设置）
DISPLAY_ORDER_SUBMIT = "submit_time"   # 按提交时间：测试完成的人在前，最先提交的排最前
DISPLAY_ORDER_SCORE = "score"          # 按成绩：测试完成的人在前，最高分排最前
DISPLAY_ORDER_MODES = (DISPLAY_ORDER_SUBMIT, DISPLAY_ORDER_SCORE)
DEFAULT_REASON_PRESETS = [
    "检测到异常行为",
    "请遵守考试纪律",
    "网络异常，请重新连接",
    "老师临时处理",
]

DEFAULT_CONFIG: dict[str, Any] = {
    "lan_ip": "",              # 保存的本机内网 IP，用于生成客户端
    "port": 7891,              # 服务端口，默认 7891，可自定义
    "points_per_question": 1,  # 每题分数
    "max_attempts_per_ip": 0,  # 同一 IP 最多可参加的测试次数，0 表示不限
    "max_exam_minutes": 0,     # 单次考试最长分钟数，0 表示不限
    "shuffle_questions": False,  # 是否给每位考生打乱出题顺序
    "show_explanation_after_exam": False,  # 考试结束后是否允许考生查看题目解析
    "show_explanation_when_attempts_exhausted": False,  # 次数用完后是否允许查看解析
    "client_integrity_check": True,   # 是否开启客户端完整性校验（连接时校验客户端哈希）
    "block_tampered_reconnect": True,  # 检测到篡改后本轮考试禁止该 IP 再次连接
    "prevent_screenshot": False,      # 是否开启客户端防截屏（拦截截屏快捷键/失焦遮罩，可随时开关）
    "display_order": DISPLAY_ORDER_SUBMIT,  # 客户端列表显示顺序：submit_time（按提交时间）/ score（按成绩）
    "reason_presets": list(DEFAULT_REASON_PRESETS),  # 右键操作“原因”输入框的预设列表（可新增/删除）
    "files": [],               # 最近一次扫描 questions 文件夹得到的题目文件（运行时自动生成，无需手填）
    "active_file": "",         # 当前选中的题目文件（仅记住上次选择；文件不存在时自动回退到第一份）
    "initialized": False,      # 是否已完成首次初始化
}


def _valid_port(v: Any, default: int = 7891) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return n if 1 <= n <= 65535 else default


def _valid_points(v: Any, default: int = 1) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return n if 1 <= n <= 1000 else default


def _valid_nonneg_int(v: Any, default: int = 0, maximum: int = 100000) -> int:
    try:
        n = int(v)
    except (TypeError, ValueError):
        return default
    return n if 0 <= n <= maximum else default


def load_config(path: str | Path) -> dict[str, Any]:
    cfg = dict(DEFAULT_CONFIG)
    cfg["files"] = []
    p = Path(path)
    if not p.exists():
        return cfg
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return cfg
    if not isinstance(raw, dict):
        return cfg
    if isinstance(raw.get("lan_ip"), str):
        cfg["lan_ip"] = raw["lan_ip"].strip()
    cfg["port"] = _valid_port(raw.get("port"))
    cfg["points_per_question"] = _valid_points(raw.get("points_per_question"))
    cfg["max_attempts_per_ip"] = _valid_nonneg_int(raw.get("max_attempts_per_ip"), 0, 999)
    cfg["max_exam_minutes"] = _valid_nonneg_int(raw.get("max_exam_minutes"), 0, 1440)
    cfg["shuffle_questions"] = bool(raw.get("shuffle_questions", False))
    cfg["show_explanation_after_exam"] = bool(raw.get("show_explanation_after_exam", False))
    cfg["show_explanation_when_attempts_exhausted"] = bool(
        raw.get("show_explanation_when_attempts_exhausted", False)
    )
    cfg["client_integrity_check"] = bool(raw.get("client_integrity_check", True))
    cfg["block_tampered_reconnect"] = bool(raw.get("block_tampered_reconnect", True))
    cfg["prevent_screenshot"] = bool(raw.get("prevent_screenshot", False))
    order = raw.get("display_order")
    cfg["display_order"] = order if order in DISPLAY_ORDER_MODES else DISPLAY_ORDER_SUBMIT
    raw_presets = raw.get("reason_presets")
    if isinstance(raw_presets, list):
        presets: list[str] = []
        seen_presets: set[str] = set()
        for item in raw_presets:
            if not isinstance(item, str):
                continue
            text = item.strip()
            if text and text not in seen_presets and len(text) <= 200:
                seen_presets.add(text)
                presets.append(text)
        cfg["reason_presets"] = presets[:50]
    else:
        cfg["reason_presets"] = list(DEFAULT_REASON_PRESETS)
    if isinstance(raw.get("files"), list):
        cfg["files"] = [str(x) for x in raw["files"] if isinstance(x, str) and x.strip()]
    if isinstance(raw.get("active_file"), str):
        cfg["active_file"] = raw["active_file"]
    cfg["initialized"] = bool(raw.get("initialized", False))
    return cfg


def save_config(path: str | Path, cfg: dict[str, Any]) -> None:
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
