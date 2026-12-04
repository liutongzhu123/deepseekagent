#!/usr/bin/env python3
"""WeKnora knowledge-base status and duplicate cleanup.

Read-only by default. Mutations require ``--apply`` and print exactly what they
will delete. P0 uses only its KB-scoped business key (retrieve + ingest).
Model catalog and KB model settings remain Owner operations in WeKnora's UI.

Failure cases guarded here:
F1: Missing runtime credentials stop status/cleanup before any HTTP request.
F2: Status must not call model-management routes with the runtime key.
F3: Cleanup rechecks the P0 prefix at deletion planning, even if status input is malformed.
F4: Active parse states (pending/processing/finalizing/deleting) and unknown states are never scheduled for deletion.
F5: Cleanup API calls are mocked in tests; tests never delete real records.
F6: A knowledge ID referenced by the published-reference snapshot is never planned for deletion.
F7: If published P0 references cannot be read, cleanup stops before planning mutations.
F8: `--apply` refreshes P0 references and the remote title/status before each deletion; read failures stop cleanup and changed records are skipped.

Examples::

    .venv/bin/python scripts/weknora_ops.py status
    .venv/bin/python scripts/weknora_ops.py cleanup --delete-failed --apply
"""
from __future__ import annotations

import argparse
import json
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import standard_store, weknora  # noqa: E402

ACTIVE_PARSE_STATUSES = frozenset({"pending", "processing", "finalizing", "deleting"})
SAFE_DELETE_PARSE_STATUSES = weknora.KNOWLEDGE_PARSE_TERMINAL_STATUSES
KNOWN_PARSE_STATUSES = weknora.KNOWLEDGE_PARSE_STATUSES


def _title(item: dict) -> str:
    return str(item.get("title") or "").strip()


def _is_p0_title(item: dict) -> bool:
    return _title(item).startswith("P0 |")


def _canonical(matches: list[dict]) -> dict:
    def key(item: dict) -> tuple:
        status = str(item.get("parse_status") or "")
        return (
            1 if status == "completed" else 0,
            str(item.get("updated_at") or item.get("created_at") or ""),
        )

    return max(matches, key=key)


def collect_status(cfg: weknora.WeKnoraConfig | None = None) -> dict:
    cfg = cfg or weknora.config_from_env()
    if cfg is None:
        raise weknora.WeKnoraUnavailable("未配置 P0_WEKNORA_API_KEY")
    kb = weknora.get_knowledge_base(cfg)
    items = weknora.iter_knowledge(cfg=cfg)
    groups: dict[str, list[dict]] = defaultdict(list)
    for item in items:
        groups[_title(item)].append(item)
    duplicates = {
        title: [
            {
                "id": item.get("id"),
                "parse_status": item.get("parse_status"),
                "updated_at": item.get("updated_at"),
            }
            for item in matches
        ]
        for title, matches in groups.items()
        if title and len(matches) > 1 and _is_p0_title(matches[0])
    }
    failed = [
        {
            "id": item.get("id"),
            "title": _title(item),
            "parse_status": item.get("parse_status"),
            "updated_at": item.get("updated_at"),
        }
        for item in items
        if str(item.get("parse_status") or "") == "failed"
    ]
    pending = [
        {
            "id": item.get("id"),
            "title": _title(item),
            "parse_status": item.get("parse_status"),
            "updated_at": item.get("updated_at"),
        }
        for item in items
        if str(item.get("parse_status") or "") in ACTIVE_PARSE_STATUSES
    ]
    status_counts: dict[str, int] = defaultdict(int)
    for item in items:
        status_counts[str(item.get("parse_status") or "unknown")] += 1
    summary_model_id = str(kb.get("summary_model_id") or "")
    warnings: list[str] = []
    if not summary_model_id:
        warnings.append("知识库未配置 summary_model_id（摘要/自动标签/AI 描述会缺失）")
    if duplicates:
        warnings.append(f"发现 {sum(len(v) - 1 for v in duplicates.values())} 条重复知识")
    if failed:
        warnings.append(f"发现 {len(failed)} 条解析失败知识")
    if pending:
        warnings.append(f"发现 {len(pending)} 条未完成解析知识（可能卡住）")
    return {
        "kb": {
            "id": kb.get("id"),
            "name": kb.get("name"),
            "embedding_model_id": kb.get("embedding_model_id"),
            "summary_model_id": summary_model_id,
            "vector": (kb.get("capabilities") or {}).get("vector"),
            "keyword": (kb.get("capabilities") or {}).get("keyword"),
        },
        "knowledge": {
            "total": len(items),
            "by_parse_status": dict(sorted(status_counts.items())),
            "duplicates": duplicates,
            "failed": failed,
            "pending": pending,
        },
        "warnings": warnings,
    }


def cleanup(
    apply: bool, delete_failed: bool, cfg: weknora.WeKnoraConfig | None = None
) -> dict:
    cfg = cfg or weknora.config_from_env()
    if cfg is None:
        raise weknora.WeKnoraUnavailable("未配置 P0_WEKNORA_API_KEY")
    status = collect_status(cfg)
    try:
        protected_ids = {
            str(item) for item in standard_store.published_knowledge_ids_strict() if item
        }
    except Exception as exc:
        raise weknora.WeKnoraError("无法读取 P0 当前已发布知识引用，拒绝规划清理") from exc
    plan: list[dict] = []
    planning_skipped: list[dict] = []
    blocked_group_titles: set[str] = set()
    blocked_group_ids: set[str] = set()
    for title, matches in status["knowledge"]["duplicates"].items():
        if not _is_p0_title({"title": title}):
            continue
        if any(
            not str(item.get("id") or "").strip()
            or str(item.get("parse_status") or "").strip() not in KNOWN_PARSE_STATUSES
            for item in matches
        ):
            planning_skipped.append({"title": title, "reason": "duplicate group has an unknown or incomplete record state"})
            blocked_group_titles.add(title)
            blocked_group_ids.update(
                str(item.get("id") or "").strip() for item in matches if item.get("id")
            )
            continue
        keep = _canonical(matches)
        for item in matches:
            if (
                str(item.get("id") or "") in protected_ids
                or not item.get("id")
                or item.get("id") == keep.get("id")
                or str(item.get("parse_status") or "") not in SAFE_DELETE_PARSE_STATUSES
            ):
                continue
            plan.append({
                "id": item.get("id"),
                "title": title,
                "reason": "duplicate",
                "keep": keep.get("id"),
                "expected_parse_status": str(item.get("parse_status") or ""),
            })
        if (
            delete_failed
            and str(keep.get("parse_status") or "") == "failed"
            and bool(keep.get("id"))
            and str(keep.get("id") or "") not in protected_ids
        ):
            plan.append({
                "id": keep.get("id"),
                "title": title,
                "reason": "parse_failed",
                "expected_parse_status": "failed",
            })
    if delete_failed:
        already = {item["id"] for item in plan}
        for item in status["knowledge"]["failed"]:
            if (
                str(item.get("id") or "") not in protected_ids
                and bool(item.get("id"))
                and str(item.get("id") or "").strip() not in blocked_group_ids
                and _title(item) not in blocked_group_titles
                and item.get("id") not in already
                and _is_p0_title(item)
            ):
                plan.append({
                    "id": item.get("id"),
                    "title": item.get("title"),
                    "reason": "parse_failed",
                    "expected_parse_status": "failed",
                })
    result = {
        "apply": apply,
        "delete_failed": delete_failed,
        "plan": plan,
        "deleted": [],
        "skipped": planning_skipped,
        "errors": [],
    }
    if apply:
        for item in plan:
            try:
                latest_protected_ids = {
                    str(value)
                    for value in standard_store.published_knowledge_ids_strict()
                    if value
                }
            except Exception as exc:
                result["errors"].append(
                    {"id": item["id"], "error": "无法重新读取 P0 引用，已停止清理"}
                )
                break
            if str(item["id"]) in latest_protected_ids:
                result["skipped"].append(
                    {"id": item["id"], "reason": "currently referenced by a published P0 standard"}
                )
                continue
            try:
                latest_remote = weknora.get_knowledge(str(item["id"]), cfg)
            except weknora.WeKnoraError as exc:
                result["errors"].append({"id": item["id"], "error": f"无法复核 WeKnora 当前记录，已停止清理：{exc}"})
                break
            live_title = _title(latest_remote)
            live_status = str(latest_remote.get("parse_status") or "")
            if (
                live_title != str(item.get("title") or "")
                or not _is_p0_title(latest_remote)
                or str(latest_remote.get("knowledge_base_id") or "") != str(cfg.kb_id)
                or live_status != str(item.get("expected_parse_status") or "")
                or live_status not in SAFE_DELETE_PARSE_STATUSES
            ):
                result["skipped"].append(
                    {"id": item["id"], "reason": "remote title or parse status changed after planning"}
                )
                continue
            try:
                weknora.delete_knowledge(str(item["id"]), cfg)
                result["deleted"].append(item)
            except weknora.WeKnoraError as exc:
                result["errors"].append({"id": item["id"], "error": str(exc)})
    return result


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["status", "cleanup"])
    parser.add_argument("--apply", action="store_true", help="actually delete/update (default: dry-run)")
    parser.add_argument("--delete-failed", action="store_true", help="also delete parse_status=failed documents")
    parser.add_argument("--json", action="store_true", help="print JSON")
    parser.add_argument("--report", default="", help="write the JSON report to this file")
    args = parser.parse_args(argv)
    try:
        if args.command == "status":
            cfg = weknora.config_from_env()
            if cfg is None:
                raise weknora.WeKnoraUnavailable("未配置 P0_WEKNORA_API_KEY")
            report = collect_status(cfg)
        elif args.command == "cleanup":
            cfg = weknora.config_from_env()
            if cfg is None:
                raise weknora.WeKnoraUnavailable("未配置 P0_WEKNORA_API_KEY")
            report = cleanup(args.apply, args.delete_failed, cfg)
    except (weknora.WeKnoraError, weknora.WeKnoraUnavailable) as exc:
        print(f"WeKnora 操作失败：{exc}", file=sys.stderr)
        return 1
    text = json.dumps(report, ensure_ascii=False, indent=1)
    print(text if args.json else text)
    if args.report:
        Path(args.report).write_text(text, encoding="utf-8")
    if report.get("errors"):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
