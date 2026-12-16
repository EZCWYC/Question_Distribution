"""题库读取、校验与“去答案”后的安全题目数据。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any


class QuestionFileError(ValueError):
    """题目文件格式不合法。"""


def _norm_id(value: Any) -> int | str:
    if isinstance(value, bool):
        raise QuestionFileError("题目 id 不能是布尔值")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip():
        return value.strip()
    raise QuestionFileError("题目 id 必须是整数或非空字符串")


def normalize_questions(raw: Any) -> list[dict[str, Any]]:
    """校验并规范化题目列表，返回只含 id/question/options/answer 的新列表。"""
    if not isinstance(raw, list):
        raise QuestionFileError("题目文件的顶层必须是 JSON 数组")
    if not raw:
        raise QuestionFileError("题目文件里没有题目")

    result: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for i, item in enumerate(raw, start=1):
        if not isinstance(item, dict):
            raise QuestionFileError(f"第 {i} 题不是 JSON 对象")
        for key in ("id", "question", "options", "answer"):
            if key not in item:
                raise QuestionFileError(f"第 {i} 题缺少字段 {key!r}")
        qid = _norm_id(item["id"])
        if str(qid) in seen_ids:
            raise QuestionFileError(f"第 {i} 题的 id 重复：{qid!r}")
        seen_ids.add(str(qid))

        stem = item["question"]
        if not isinstance(stem, str) or not stem.strip():
            raise QuestionFileError(f"第 {i} 题的 question 必须是非空字符串")

        options = item["options"]
        if not isinstance(options, list) or len(options) < 2:
            raise QuestionFileError(f"第 {i} 题的 options 必须是至少包含 2 个选项的数组")
        clean_options: list[str] = []
        for opt in options:
            if not isinstance(opt, str) or not opt.strip():
                raise QuestionFileError(f"第 {i} 题的选项必须是非空字符串")
            clean_options.append(opt.strip())
        if len(set(clean_options)) != len(clean_options):
            raise QuestionFileError(f"第 {i} 题存在重复选项")

        answer = item["answer"]
        if not isinstance(answer, str) or not answer.strip():
            raise QuestionFileError(f"第 {i} 题的 answer 必须是非空字符串")
        answer = answer.strip()
        if answer not in clean_options:
            raise QuestionFileError(f"第 {i} 题的 answer 不在 options 中")

        explanation = item.get("explanation", "")
        if not isinstance(explanation, str):
            explanation = ""

        result.append(
            {
                "id": qid,
                "question": stem.strip(),
                "options": clean_options,
                "answer": answer,
                "explanation": explanation.strip(),
            }
        )
    return result


def load_questions(path: str | Path) -> list[dict[str, Any]]:
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
    except OSError as exc:
        raise QuestionFileError(f"无法读取文件：{exc}") from exc
    except ValueError as exc:
        raise QuestionFileError(f"不是合法的 JSON：{exc}") from exc
    return normalize_questions(raw)


def public_question(q: dict[str, Any]) -> dict[str, Any]:
    """下发给客户端的题目：只含 id/question/options，绝不包含 answer。"""
    return {"id": q["id"], "question": q["question"], "options": list(q["options"])}


def explanation_question(q: dict[str, Any]) -> dict[str, Any]:
    """考试结束后查看解析时下发的题目：包含正确答案与解析。"""
    return {
        "id": q["id"],
        "question": q["question"],
        "options": list(q["options"]),
        "answer": q["answer"],
        "explanation": q.get("explanation", "") if isinstance(q.get("explanation", ""), str) else "",
    }
