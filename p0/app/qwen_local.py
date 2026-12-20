"""Opt-in structured responses for the tested local Qwen3 deployment.

F1 never select on public routes, other models or without explicit opt-in.
F2 incomplete, non-text or unstructured answers never become business output.
F3 do not cache a query which changes numbers or contains reasoning.
F4 accept only audit findings grounded in the submitted redacted text.
F5 isolate rewrite cache entries from the default protocol.
"""
import json
import os
import re
import unicodedata

from . import model_endpoint


def enabled(url: str, model: str) -> bool:
    return (os.getenv("P0_LOCAL_QWEN3_STRUCTURED") == "1"
            and model_endpoint.local_only() and model_endpoint.is_local_endpoint(url)
            and model.lower() == "qwen3:4b")


def _object(fields: dict) -> dict:
    return {"type": "object", "properties": fields, "required": list(fields), "additionalProperties": False}


def configure(payload: dict, *, audit: bool) -> None:
    text = {"type": "string"}
    if audit:
        row = _object({
            "rule_id": {"type": "string", "enum": ["S01", "S02", "S03", "S04"]},
            "status": {"type": "string", "enum": ["fail", "warn"]},
            "severity": {"type": "string", "enum": ["high", "medium", "low"]},
            "message": text, "evidence": text, "suggestion": text,
        })
        fields = {"evidence_check": text, "findings": {"type": "array", "items": row}}
        payload["max_tokens"] = 768
        user = payload["messages"][-1]
        user["content"] = user["content"].replace('只输出 JSON：{"findings"', '只输出 JSON：{"evidence_check":"核对摘要","findings"', 1)
        payload["messages"][-1]["content"] += (
            "\n复核步骤：先逐项对照限值、单位、实测值和最终判定。若规定为上限且测量值更大，"
            "或规定为下限且测量值更小，同时结论写合格或符合，必须报告 S03。"
            "例如规定不小于 8 N，结果 7 N，却写合格，需报告 S03。等于允许边界时不要误报。"
            "再复核文字、名称及项目。只返回报告原文支持的缺陷。"
        )
        instruction = ('证据必须逐字摘录报告中一段连续原文。每条说明具体错误。'
                       '项目名称与样品名称可以不同。不能确认存在错误时也要填写 evidence_check，findings 返回空数组。')
    else:
        fields = {"query": text}
        instruction = '只返回含 query 字段的 JSON 对象。不得输出分析过程，保持全部数字原样。'
    payload["messages"][0]["content"] += "\n" + instruction
    if audit:
        payload["messages"][0]["content"] += "先在 evidence_check 中用一句话列出报告里的实测值、限值、判定及其是否矛盾，无数值填无。再在 findings 数组列出具体问题。"
    payload["reasoning_effort"] = "none"
    payload["response_format"] = {"type": "json_schema", "json_schema": {
        "name": "review" if audit else "query", "strict": True, "schema": _object(fields),
    }}


def decode(choice: dict, field: str):
    if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
        raise ValueError("incomplete local response")
    message = choice.get("message")
    if not isinstance(message, dict) or not isinstance(message.get("content"), str):
        raise ValueError("invalid local message")
    data = json.loads(message["content"])
    # F7: comparison assists classification only, never publish it as evidence.
    if field == "findings" and isinstance(data, dict):
        check = data.pop("evidence_check", None)
        if not isinstance(check, str) or not check.strip():
            raise ValueError("missing measurement comparison")
    if not isinstance(data, dict) or set(data) != {field}:
        raise ValueError("invalid local response")
    return data[field]


def valid_query(query: str, question: str, limit: int) -> bool:
    def numbers(value: str):
        normalized = unicodedata.normalize("NFKC", value).replace("−", "-")
        return re.findall(r"(?:[+±-]\s*)?(?:\d+(?:[.]\d+)*|[.]\d+)", normalized)
    return (isinstance(query, str) and bool(query.strip()) and len(query) <= limit
            and len(query.splitlines()) == 1
            and not re.search(r"</?think\b|思考过程|推理过程|首先[，,]|作为.*助手|我认为|^\s*(分析|解释|思考|推理|reasoning)[:：]", query, re.I)
            and numbers(query) == numbers(question))


def audit_content(choice: dict, report: str) -> str:
    rows = decode(choice, "findings")
    keys = {"rule_id", "status", "severity", "message", "evidence", "suggestion"}
    if not isinstance(rows, list):
        raise ValueError("invalid local findings")
    for row in rows:
        if (not isinstance(row, dict) or set(row) != keys
                or not all(isinstance(v, str) and v.strip() for v in row.values())
                or row["rule_id"] not in {"S01", "S02", "S03", "S04"}
                or row["status"] not in {"fail", "warn"}
                or row["evidence"] not in report or row["severity"] not in {"high", "medium", "low"}):
            raise ValueError("invalid local finding or evidence")
    return json.dumps({"findings": rows})
