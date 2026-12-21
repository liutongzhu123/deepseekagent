"""DeepSeek semantic review (stage 2.1).

The module is disabled by default and never sends report text unless
``P0_SEMANTIC_ENABLED=1`` and ``DEEPSEEK_API_KEY`` are set (D5 compliance
gate).  Any transport/schema failure degrades to ``error``/``skip``; it never
returns a passing semantic result.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from . import model_endpoint, qwen_local
from .docx_parser import ReportData

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "semantic.yaml"
CHECK_IDS = ("S01", "S02", "S03", "S04")
DEFAULT_SYSTEM_PROMPT = "你是授权签字人前的语义复核助手，只报告明确、可指认的文本缺陷，不替代签字。"
DEFAULT_CRITERIA = {
    "S01": "错别字/病句：出现错别字、别字、明显病句或语义不通的句子。",
    "S02": "产品名称异常：报告中的产品/样品名称前后不一致，或出现与样品名称明显不同的产品名称，或样品名称是无法识别产品的占位符。",
    "S03": "结论表述：结论与检验数据或符合性判定矛盾（如数据超限值但结论写符合、判定写不符合但结论写符合、写“不判定”但表格有判定）。",
    "S04": "项目对应：结论中的检验项目与报告检验项目/结果表项目不一致，或结论项目与结果表项目缺失对应。",
}
_VIN = re.compile(r"\b[A-HJ-NPR-Z0-9]{17}\b")
_PHONE = re.compile(r"\b1[3-9]\d{9}\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}\b")


@dataclass
class SemanticConfig:
    enabled: bool = False
    api_key: str = ""
    base_url: str = "https://api.deepseek.com"
    model: str = "deepseek-chat"
    timeout_seconds: int = 20
    max_chars: int = 12000
    checks: dict[str, str] = field(default_factory=lambda: {key: key for key in CHECK_IDS})
    criteria: dict[str, str] = field(default_factory=lambda: dict(DEFAULT_CRITERIA))
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    max_segments: int = 1


def _yaml_config() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    try:
        import yaml  # type: ignore
    except ImportError:
        return {}
    try:
        loaded = yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, Exception):  # noqa: BLE001 - config boundary
        return {}
    return loaded if isinstance(loaded, dict) else {}


def load_config() -> SemanticConfig:
    data = _yaml_config()
    checks = data.get("checks") if isinstance(data.get("checks"), dict) else {}
    criteria = data.get("criteria") if isinstance(data.get("criteria"), dict) else {}
    segments = os.getenv("P0_SEMANTIC_SEGMENTS", "")
    return SemanticConfig(
        max_segments=int(segments) if segments in tuple("12345678") else 1,
        enabled=os.getenv("P0_SEMANTIC_ENABLED", "0") == "1" or bool(data.get("enabled")),
        api_key=os.getenv("DEEPSEEK_API_KEY", ""),
        base_url=os.getenv("P0_SEMANTIC_BASE_URL", str(data.get("base_url") or "https://api.deepseek.com")),
        model=os.getenv("P0_SEMANTIC_MODEL", str(data.get("model") or "deepseek-chat")),
        timeout_seconds=int(os.getenv("P0_SEMANTIC_TIMEOUT", str(data.get("timeout_seconds") or 20))),
        max_chars=int(data.get("max_chars") or 12000),
        checks={key: str(checks.get(key, key)) for key in CHECK_IDS},
        criteria={key: str(criteria.get(key) or DEFAULT_CRITERIA[key]) for key in CHECK_IDS},
        system_prompt=str(data.get("system_prompt") or DEFAULT_SYSTEM_PROMPT),
    )


def redact(text: str) -> str:
    text = _VIN.sub("[VIN]", text or "")
    text = _PHONE.sub("[PHONE]", text)
    return _EMAIL.sub("[EMAIL]", text)


def _post_json(url: str, payload: dict, headers: dict, timeout: int) -> dict:
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={**headers, "Content-Type": "application/json"},
        method="POST",
    )
    with model_endpoint.open_model_request(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8"))


def build_prompt(cfg: SemanticConfig) -> tuple[str, str]:
    """Return ``(system_prompt, instruction)`` for the semantic call.

    Keeping the criteria in config lets business users tighten or relax a
    check without a code change; the JSON contract stays fixed.
    """
    criteria = cfg.criteria or cfg.checks
    lines = [
        "只报告“明确、可指认”的文本缺陷，不报告风格、完整性、缺字段、格式规范等主观问题。",
        "检查项及判定标准：",
    ]
    for key in CHECK_IDS:
        lines.append(f"- {key} {criteria.get(key) or cfg.checks.get(key, key)}")
    lines += [
        "严格要求：",
        "1. 没有明确缺陷时 findings 必须为空数组，不要为了完整性而报问题。",
        "2. 每个缺陷只报一条，选择最具体的 rule_id；不要把同一问题拆成多条。",
        "3. 只输出 JSON：{\"findings\":[{\"rule_id\":\"S01|S02|S03|S04\",\"status\":\"fail|warn\",\"severity\":\"high|medium|low\",\"message\":\"...\",\"evidence\":\"...\",\"suggestion\":\"...\"}]}。",
        "4. 同一处文本不一致只报一条；如果既像产品名称不一致又像检验项目不对应，优先报 S04（项目对应），不要重复报 S02。",
        "5. S03 先按同一项目的单位、方向及边界比较，再核对原判定。≤、≥含等号。"
        "超限且判不合格、符合限值且判合格均一致，不报错。不能只因数值超限就报错。",
        "6. 表格优先按竖线分隔的同一行及表头核对。重复出现的单元格只报一次。"
        "每个规则最多一条，evidence 逐字复制连续原文，表格保留竖线，禁止拼接不同摘录。",
    ]
    return cfg.system_prompt or DEFAULT_SYSTEM_PROMPT, "\n".join(lines)


def _parse_findings(content: str, allowed: dict[str, str], *, strict=False) -> list[dict]:
    cleaned = content.strip()
    if cleaned.startswith("```"):
        cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned, flags=re.S)
    data = json.loads(cleaned)
    findings = data.get("findings") if isinstance(data, dict) else None
    if not isinstance(findings, list):
        raise ValueError("missing findings array")
    parsed: list[dict] = []
    seen: set[str] = set()
    for item in findings:
        if not isinstance(item, dict):
            raise ValueError("finding must be an object")
        rule_id = str(item.get("rule_id") or "")
        if rule_id not in allowed:
            raise ValueError(f"unknown semantic rule {rule_id}")
        if strict and (rule_id in seen or not isinstance(item.get("evidence"), str)):
            raise ValueError("重复规则或无效证据格式")
        if rule_id in seen:
            # One finding per check keeps rule_id a stable review key in the workbench.
            continue
        seen.add(rule_id)
        status = str(item.get("status") or "warn")
        if status not in {"fail", "warn"}:
            raise ValueError(f"invalid semantic status {status}")
        message = str(item.get("message") or "").strip()
        if not message:
            raise ValueError("empty semantic message")
        severity = str(item.get("severity") or "medium")
        if severity not in {"high", "medium", "low"}:
            severity = "medium"
        parsed.append(
            {
                "rule_id": rule_id,
                "title": allowed[rule_id],
                "status": status,
                "severity": severity,
                "message": message,
                "evidence": str(item.get("evidence") or ""),
                "suggestion": str(item.get("suggestion") or ""),
                "location": {"page": 0, "section": "语义审核", "cell": ""},
                "layer": "semantic",
            }
        )
    return parsed


# F1 Compare the verdict, not just the measurement (see prompt).
# F2/F3 Keep intact evidence from beyond the prefix, without forwarding rule labels.
# F4 Never accept a quote stitched across excerpts. F5 Fall back to a bounded prefix.
GAP = "\n【非连续摘录】\n"


def _candidates(data: ReportData):
    from . import format_rules as fmt
    from .docx_parser import _expand_table

    for status, start, end, _ in fmt._paragraph_checks(data):
        if status == "fail":
            yield "\n".join(p.strip() for p in data.paragraphs[start:end+1] if p.strip())
    for table in data.tables:
        if table and fmt._r26_rows(_expand_table(table)).status == "fail":
            lines = [" | ".join(c.text.strip() for c in row if c and c.text.strip()) for row in table]
            yield "\n".join(filter(None, lines))


def select_parts(full: str, limit: int, data: ReportData | None) -> list[str]:
    """Use only slices of the redacted report. Reserve at least half for its opening."""
    if len(full) <= limit or data is None:
        return [full[:limit]]
    # F6 Assign each source character to at most one excerpt. A line break
    # near the start must not shrink the opening below half the budget.
    remaining = limit
    floor = (limit + 1) // 2
    ranges = []
    for candidate in _candidates(data):
        part = redact(candidate)
        cost = len(GAP) + len(part)
        if not part or remaining - cost < floor:
            continue
        start = full.find(part)
        end = start + len(part)
        if start < 0 or any(start < b and end > a for a, b in ranges):
            continue
        if start < floor:
            floor = max(floor, end)
            continue
        ranges.append((start, end))
        remaining -= cost
        if len(ranges) >= 5:
            break
    if not ranges:
        return [full[:limit]]
    ranges.sort()
    remaining = min(remaining, ranges[0][0])
    split = full.rfind("\n", floor, remaining + 1)
    return [full[:split if split >= floor else remaining], *(full[a:b] for a, b in ranges)]


def _verify_quotes(findings: list[dict], parts: list[str]) -> None:
    for finding in findings:
        quote = finding["evidence"].strip()
        if not quote or not any(quote in part for part in parts):
            raise ValueError("语义证据无法在单段送审原文中定位，请人工复核")


# F1 Opt in, never exceed the per-report cap. F2 Keep rows together and
# count source characters once. F3 Stop on failure, retaining earlier evidence.
# F4 Keep one review key per rule without discarding independent findings.
def _segments(text, cfg, data, post):
    headers = {}
    if data:
        start = len(text)
        for table in reversed(data.tables):
            rows = [redact(" | ".join(c.text.strip() for c in row if c and c.text.strip())) for row in table]
            rows = [r for r in rows if r]
            if not rows:
                continue
            block = "\n".join(rows)
            if not text.endswith(block, 0, start):
                break
            start -= len(block)
            offset = start + len(rows[0]) + 1
            header = rows[0] + "\n"
            for row in rows[1:]:
                if len(header) >= cfg.max_chars or offset >= cfg.max_chars * cfg.max_segments + 8:
                    break
                headers[offset] = header
                offset += len(row) + 1
            start -= 1
    offset = count = skipped = 0
    merged = {}
    reason = ""
    while offset < len(text) and count < cfg.max_segments:
        header = headers.get(offset, "")
        size = cfg.max_chars
        if len(header) + len(text[offset:offset + size].split("\n", 1)[0]) > size:
            header = ""
        end = min(len(text), offset + size - len(header))
        if end < len(text) and text[end] != "\n":
            boundary = text.rfind("\n", offset, end)
            if boundary >= offset and text[offset:boundary].strip():
                end = boundary + 1
        chunk = text[offset:end]
        result = _submit([header, chunk] if header else [chunk], cfg, post, True, separator="")
        if result["status"] != "ok":
            reason = "segment_failed"
            break
        count += 1
        offset = end
        if text[offset:offset+1] == "\n":
            offset += 1
            skipped += 1
        for item in result["findings"]:
            key = item["rule_id"]
            if key not in merged:
                merged[key] = item.copy()
                for name in ("evidence", "message", "suggestion"):
                    merged[key][name] = ""
            current = merged[key]
            for name in ("evidence", "message", "suggestion"):
                if item[name]:
                    current[name] += f"【第{count}段】{item[name]}\n"
            if item["status"] == "fail":
                current["status"] = "fail"
            levels = ["low", "medium", "high"]
            current["severity"] = max(current["severity"], item["severity"], key=levels.index)
    return dict(status="ok" if count else "error", model=cfg.model, segments=count, reason=reason,
                findings=list(merged.values()), manual_review_required=True, truncated=offset < len(text),
                submitted_chars=offset-skipped, skipped_delimiters=skipped, total_chars=len(text))


# F2 Never reconcile partial/multiple verdicts or a separate overall conclusion.
# F3 Require a complete grounded measurement. F4 Keep other model issues and
# surface the disagreement for review. F5 Use the exact R26 comparison.
_MEASUREMENTS = {
    "绝缘电阻": "resistance", "电阻": "resistance", "工作电流": "current", "电流": "current",
    "扭矩": "torque", "转动阻力矩": "torque", "紧固扭矩": "torque", "位移": "length",
    "厚度": "length", "压力": "pressure", "密封压力": "pressure", "闭合力": "force",
    "拔出力": "force", "电压": "voltage",
}


def _verified_negative(text, evidence):
    from . import format_rules as fmt

    lines = text.strip().splitlines()
    if len(lines) == 2 and re.fullmatch(
        r"送检样品名称为([一-龥]{2,24})，本次实际被测产品名称为\1。", lines[0]
    ):
        lines = lines[1:]
    if len(lines) != 1 or len(lines[0]) > 256:
        return False
    line = lines[0]
    normalized = line.translate(fmt._REQ_TRANS)
    match = fmt._PROSE_LIMIT.fullmatch(normalized)
    if not match or not match["result"].startswith("不"):
        return False
    if not match["item"].endswith("要求") or "。" in line.rstrip("。"):
        return False
    dimension = _MEASUREMENTS.get(match["item"][:-2])
    if not dimension or fmt._UNIT_CONVERSIONS.get(match["unit"], (None,))[0] != dimension:
        return False
    return (line.rstrip("。") in evidence and fmt._prose_status(normalized) == "pass")


def audit_semantics(
    report_text: str,
    config: SemanticConfig | None = None,
    post: Callable[[str, dict, dict, int], dict] | None = None,
    *, data: ReportData | None = None,
) -> dict:
    cfg = config or load_config()
    if not cfg.enabled:
        return {"status": "skipped", "reason": "semantic_disabled", "findings": []}
    if not model_endpoint.endpoint_allowed(cfg.base_url):
        return {"status": "error", "reason": "non_local_model_endpoint", "findings": []}
    if not cfg.api_key:
        return {"status": "skipped", "reason": "missing_api_key", "findings": []}
    if not (report_text or "").strip():
        return {"status": "skipped", "reason": "empty_report", "findings": []}
    # F4 A bounded model input cannot certify the unseen suffix.
    redacted = redact(report_text)
    if cfg.max_chars <= 0:
        return {"status": "error", "reason": "invalid_max_chars", "findings": []}
    if len(redacted) > cfg.max_chars and 2 <= cfg.max_segments <= 8:
        return _segments(redacted, cfg, data, post)
    parts = select_parts(redacted, cfg.max_chars, data)
    result = _submit(parts, cfg, post, data is not None, total=len(redacted))
    if data is not None and parts == [redacted] and not data.tables:
        for issue in result["findings"]:
            if issue["rule_id"] == "S03" and _verified_negative(redacted, issue["evidence"]):
                result["verified_negative"] = redacted.strip().splitlines()[-1]
                result["manual_review_required"] = True
                result["findings"].remove(issue)
                break
    return result


def _submit(parts, cfg, post, strict, *, total=0, separator=GAP):
    system_prompt, instruction = build_prompt(cfg)
    submitted = separator.join(parts)
    payload = {
        "model": cfg.model,
        "temperature": 0,
        "response_format": {"type": "json_object"},
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": f"{instruction}\n\n报告文本：\n{submitted}"},
        ],
    }
    structured = qwen_local.enabled(cfg.base_url, cfg.model)
    if structured:
        qwen_local.configure(payload, audit=True)
    try:
        response = (post or _post_json)(
            f"{cfg.base_url.rstrip('/')}/chat/completions",
            payload,
            {"Authorization": f"Bearer {cfg.api_key}"},
            cfg.timeout_seconds,
        )
        # F7 Refusals and incomplete generations are not clean reviews.
        choices = response["choices"]
        if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
            raise ValueError("模型应只返回一份结果")
        choice = choices[0]
        message = choice.get("message")
        if (not isinstance(message, dict) or choice.get("finish_reason", "stop") != "stop"
                or message.get("refusal") or message.get("tool_calls")):
            raise ValueError("模型拒答或输出不完整")
        content = qwen_local.audit_content(choice, submitted) if structured else choice["message"]["content"]
        if not isinstance(content, str):
            raise ValueError("invalid semantic content")
        findings = _parse_findings(content, cfg.checks, strict=strict)
        if strict:
            _verify_quotes(findings, parts if separator else parts[-1:])
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return {"status": "error", "reason": f"transport: {exc}", "findings": []}
    except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError) as exc:
        return {"status": "error", "reason": f"schema: {exc}", "findings": []}
    provider = "local" if model_endpoint.is_local_endpoint(cfg.base_url) else "deepseek"
    result = {"status": "ok", "provider": provider, "model": cfg.model, "findings": findings}
    if len(submitted) < total:
        result["truncated"] = True
        if len(parts) > 1:
            result["excerpted"] = True
        result["submitted_chars"] = sum(map(len, parts))
        result["total_chars"] = total
        result["manual_review_required"] = True
    if structured and not findings:
        result["manual_review_required"] = True
    return result
