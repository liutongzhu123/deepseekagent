#!/usr/bin/env python3
"""Reproducible Q&A evaluation for the WeKnora knowledge base (P1-3).

Dataset shape (JSON)::

    {
      "name": "...",
      "kbs": [ ... published kb documents ... ],   # optional with --from-store
      "cases": [
        {"id":"q01","question":"...","expect":"hit",
         "standard_no":"Q/DEMO 001-2026","clause":"5.1",
         "expected_kind":"requirement","expected_item_name":"外观检查",
         "expected_page":2,"tag":"direct"},
        {"id":"q02","question":"...","expect":"refuse","tag":"out_of_kb"}
      ]
    }

With ``--from-store`` the local published KBs (``standard_store.published_kbs``)
replace ``kbs``. Online evaluation requires every selected KB to carry a
WeKnora knowledge ID (or an explicit ``--knowledge-id`` override) and rejects
more than 20 IDs, because an unbounded request would search beyond the
intended evaluation scope. ``--mode auto`` uses WeKnora when configured,
otherwise the keyword baseline; the demo dataset therefore reproduces without
the server.

The report records hit rate, refusal accuracy, citation accuracy and latency
(avg / p95), plus per-case results.  ``--strict`` exits non-zero on any miss, so
CI and release checks can gate on it.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import standard_qa, weknora  # noqa: E402

_ROOT = Path(__file__).resolve().parents[2]


def _checkout() -> tuple[str, str] | None:
    """F7: Git missing, incomplete or outside this checkout means unknown.
    F8: never report local edits as clean or include file names / Git errors.
    """
    if not (_ROOT / ".git").exists():
        return None

    def git(*args: str) -> bytes:
        result = subprocess.run(
            ["git", "--no-optional-locks", *args], cwd=_ROOT, capture_output=True,
            timeout=5, env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")},
        )
        result.check_returncode()
        return result.stdout

    try:
        commit = git("rev-parse", "--verify", "HEAD").strip()
        if not re.fullmatch(rb"[0-9a-f]{40}", commit):
            return None
        git("ls-files", "--error-unmatch", "--", "p0/scripts/run_weknora_eval.py")
        changes = git("status", "--porcelain=v1", "--untracked-files=normal")
        return commit.decode("ascii"), "dirty" if changes else "clean"
    except (OSError, subprocess.SubprocessError):
        return None


def _percentile(values: list[float], percent: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((percent / 100) * (len(ordered) - 1)))))
    return ordered[index]


def _citation_matches(
    citations: list[dict],
    expected_no: str,
    expected_clause: str,
    expected_kind: str | None = None,
    expected_item_name: str | None = None,
    expected_page: int | str | None = None,
) -> bool:
    # F3: when a dataset names citation metadata, missing metadata fails closed;
    # do not let a same-clause citation of the wrong kind/page pass.
    for citation in citations:
        # F4: malformed entries fail closed and do not abort the whole report.
        if not isinstance(citation, dict):
            continue
        if expected_no and str(citation.get("standard_no") or "").strip() != expected_no:
            continue
        clause = str(citation.get("clause") or "").strip()
        if expected_clause and not (
            clause == expected_clause or clause.startswith(expected_clause + ".")
        ):
            continue
        actual_kind = str(citation.get("kind") or "").strip().lower()
        if expected_kind is not None and actual_kind != expected_kind:
            continue
        actual_item = str(citation.get("item_name") or "").strip()
        if expected_item_name is not None and actual_item != expected_item_name:
            continue
        actual_page = str(citation.get("page") or "").strip()
        if expected_page is not None and actual_page != str(expected_page):
            continue
        return True
    return False


def _refusal_result(answer: dict, error: str) -> tuple[bool, bool]:
    """Return (correct refusal, empty citations) for both evaluation scripts.

    F11: a negative answer with any citations is not a clean refusal.
    F12: missing or malformed fields must not become False / [] by coercion.
    F13: service failures can carry a well-formed refusal payload.
    """
    raw = answer.get("citations")
    empty = isinstance(raw, list) and not raw
    return answer.get("found") is False and empty and not error, empty


def _citation_audit_record(citation: object) -> dict | None:
    """Return citation identity metadata suitable for a local eval report.

    Failure cases:
    F1: missing or malformed citations must not crash report generation.
    F2: retain IDs and match fields needed to diagnose wrong citations.
    F3: never copy quote text or arbitrary API fields into the audit record.
    """
    if not isinstance(citation, dict):
        return None
    fields = (
        "standard_id",
        "standard_no",
        "standard_name",
        "clause",
        "item_name",
        "page",
        "kind",
        "kind_label",
        "weknora_knowledge_id",
        "weknora_chunk_id",
        "score",
        "source",
    )
    return {field: citation[field] for field in fields if field in citation}


def _retrieval_audit_record(retrieval: object) -> dict:
    """Keep the effective backend and explicit scope without raw payloads."""
    if not isinstance(retrieval, dict):
        return {}
    record = {
        field: retrieval[field]
        for field in ("mode", "kb_id", "top_score", "rerank")
        if field in retrieval
    }
    knowledge_ids = retrieval.get("knowledge_ids")
    if isinstance(knowledge_ids, list) and all(
        isinstance(item, str) for item in knowledge_ids
    ):
        record["knowledge_ids"] = knowledge_ids
    rewrite = retrieval.get("query_rewrite")
    if isinstance(rewrite, dict):
        record["query_rewrite"] = {
            field: rewrite[field]
            for field in ("applied", "cached", "model", "reason")
            if field in rewrite
        }
    return record


def evaluate(
    dataset: dict,
    *,
    mode: str = "auto",
    from_store: bool = False,
    knowledge_id: str = "",
) -> dict:
    # F1: explicitly requesting WeKnora without a configured connection must
    # fail before reading a store or issuing cases; never label a local fallback
    # as a WeKnora evaluation.
    if mode not in {"auto", "weknora", "keyword"}:
        raise ValueError("mode must be auto/weknora/keyword")
    knowledge_id = str(knowledge_id or "").strip()
    if knowledge_id and (from_store or dataset.get("synthetic_only") is not True):
        raise ValueError("--knowledge-id is only allowed for a synthetic_only dataset, not --from-store")
    if mode == "weknora" and not weknora.configured():
        raise ValueError("mode=weknora requires a configured WeKnora endpoint, API key, and KB id")
    if from_store:
        from app import standard_store

        kbs = standard_store.published_kbs()
    else:
        kbs = dataset.get("kbs") or []
    trusted_eval_binding = None
    if knowledge_id:
        # F6: a CLI override bypasses the P0 publication snapshot only for a
        # marked, single-standard synthetic dataset; never for store/live data.
        standard_ids = {
            str(kb.get("standard_id") or "").strip()
            for kb in kbs
        }
        if len(kbs) != 1 or len(standard_ids) != 1 or not next(iter(standard_ids), ""):
            raise ValueError("synthetic WeKnora evaluation requires exactly one stable standard_id")
        expected_title = str(dataset.get("weknora_title") or "").strip()
        if not expected_title:
            raise ValueError("synthetic evaluation dataset must declare the exact uploaded weknora_title")
        trusted_eval_binding = (next(iter(standard_ids)), knowledge_id, expected_title)
        # Copy records so this never mutates a shared store or input dataset.
        kbs = [
            {
                **kb,
                "weknora": {
                    **(kb.get("weknora") or {}),
                    "knowledge_id": knowledge_id,
                },
            }
            for kb in kbs
        ]
    chosen_mode = mode
    if mode == "auto":
        chosen_mode = "weknora" if weknora.configured() else "keyword"
    # F4: an online evaluation must never issue an unscoped search. A missing
    # ID would make WeKnora search the whole KB; fail before evaluating any case.
    # F5: WeKnora silently omits knowledge_ids when there are more than 20, so
    # reject oversized scopes instead of accidentally broadening the search.
    if chosen_mode == "weknora":
        ids = [
            str((kb.get("weknora") or {}).get("knowledge_id") or "").strip()
            for kb in kbs
        ]
        if not ids or any(not item for item in ids):
            raise ValueError(
                "WeKnora evaluation requires an explicit knowledge_id scope; "
                "set it on every dataset KB or pass --knowledge-id"
            )
        if len(ids) > 20:
            raise ValueError("WeKnora evaluation supports at most 20 scoped knowledge IDs")
    cases = dataset.get("cases") or []
    if not isinstance(cases, list) or not cases:
        raise ValueError("dataset has no cases")
    results: list[dict] = []
    latencies: list[float] = []
    for case in cases:
        question = str(case.get("question") or "").strip()
        expected = str(case.get("expect") or "hit").strip().lower()
        started = time.perf_counter()
        error = ""
        try:
            if chosen_mode == "weknora" and trusted_eval_binding is not None:
                answer = standard_qa.answer_weknora(
                    question, kbs, trusted_eval_binding=trusted_eval_binding
                )
            else:
                answer = standard_qa.answer(question, kbs, mode=chosen_mode)
        except weknora.WeKnoraUnavailable as exc:
            answer = {"found": False, "answer": f"WeKnora 不可用：{exc}", "citations": []}
            error = "weknora_unavailable"
        except Exception as exc:  # noqa: BLE001 - report per-case failures
            answer = {"found": False, "answer": f"{type(exc).__name__}: {exc}", "citations": []}
            error = "exception"
        elapsed_ms = (time.perf_counter() - started) * 1000
        latencies.append(elapsed_ms)
        retrieval = answer.get("retrieval") or {}
        # Backend identity must come from the retrieval result itself. Missing
        # metadata is "unknown", never an inference from the requested mode.
        actual_mode = str(retrieval.get("mode") or "unknown")
        if error == "weknora_unavailable":
            actual_mode = "unavailable"
        # F2: a runtime outage may fall back when auto mode is allowed. An
        # explicitly requested WeKnora run must fail the affected case instead.
        if mode == "weknora" and actual_mode != "weknora" and not error:
            error = "unexpected_backend"
        found = bool(answer.get("found"))
        citations = answer.get("citations") or []
        citation_audit = (
            [
                record
                for citation in citations
                if (record := _citation_audit_record(citation)) is not None
            ]
            if isinstance(citations, list)
            else []
        )
        expected_no = str(case.get("standard_no") or "").strip()
        expected_clause = str(case.get("clause") or "").strip()
        # F1: older evaluation cases may omit the optional citation fields;
        # retain their standard/clause-only contract. F2: evaluate every
        # supplied field together, and accept any one citation matching all.
        expected_kind = (
            str(case["expected_kind"]).strip().lower()
            if case.get("expected_kind") is not None
            else None
        )
        expected_item_name = (
            str(case["expected_item_name"]).strip()
            if case.get("expected_item_name") is not None
            else None
        )
        expected_page = case.get("expected_page")
        if expected == "refuse":
            ok, citation_ok = _refusal_result(answer, error)
        else:
            citation_ok = found and _citation_matches(
                citations,
                expected_no,
                expected_clause,
                expected_kind,
                expected_item_name,
                expected_page,
            )
            ok = citation_ok and not error
        results.append(
            {
                "id": case.get("id", ""),
                "question": question,
                "expect": expected,
                "tag": case.get("tag", ""),
                "expected_standard_no": expected_no,
                "expected_clause": expected_clause,
                "expected_kind": expected_kind,
                "expected_item_name": expected_item_name,
                "expected_page": expected_page,
                "found": found,
                "ok": ok,
                "citation_ok": citation_ok,
                "mode": actual_mode,
                "top_score": retrieval.get("top_score"),
                "retrieval": _retrieval_audit_record(retrieval),
                "citations": citation_audit,
                "latency_ms": round(elapsed_ms, 1),
                "error": error,
                "answer": str(answer.get("answer") or "")[:500],
            }
        )

    hits = [item for item in results if item["expect"] == "hit"]
    refusals = [item for item in results if item["expect"] == "refuse"]
    hit_ok = sum(1 for item in hits if item["ok"])
    refusal_ok = sum(1 for item in refusals if item["ok"])
    by_tag: dict[str, dict] = {}
    for item in results:
        bucket = by_tag.setdefault(item["tag"] or "untagged", {"total": 0, "ok": 0})
        bucket["total"] += 1
        bucket["ok"] += 1 if item["ok"] else 0
    for bucket in by_tag.values():
        bucket["accuracy"] = round(bucket["ok"] / bucket["total"], 4) if bucket["total"] else 0.0
    actual_modes: dict[str, int] = {}
    for item in results:
        actual_modes[item["mode"]] = actual_modes.get(item["mode"], 0) + 1
    actual_modes = dict(sorted(actual_modes.items()))
    return {
        "name": dataset.get("name", ""),
        "requested_mode": mode,
        "mode": next(iter(actual_modes)) if len(actual_modes) == 1 else "mixed",
        "actual_modes": actual_modes,
        "kb_count": len(kbs),
        "chunk_count": sum(len(kb.get("chunks") or []) for kb in kbs),
        "total": len(results),
        "hit": {"total": len(hits), "ok": hit_ok, "accuracy": round(hit_ok / len(hits), 4) if hits else 0.0},
        "refusal": {
            "total": len(refusals),
            "ok": refusal_ok,
            "accuracy": round(refusal_ok / len(refusals), 4) if refusals else 0.0,
        },
        "citation_accuracy": round(hit_ok / len(hits), 4) if hits else 0.0,
        "latency_ms": {
            "avg": round(statistics.fmean(latencies), 1) if latencies else 0.0,
            "p95": round(_percentile(latencies, 95), 1),
        },
        "by_tag": by_tag,
        "results": results,
    }


def markdown(report: dict) -> str:
    lines = [
        f"# WeKnora Q&A 评测：{report['name']}",
        "",
        f"- 请求模式：`{report.get('requested_mode', report['mode'])}`；实际模式：`{report['mode']}`；知识库 {report['kb_count']} 份 / {report['chunk_count']} 片段",
        f"- 后端用例数：{', '.join(f'`{mode}` {count}' for mode, count in report.get('actual_modes', {report['mode']: report['total']}).items())}",
        f"- 用例：{report['total']}",
        f"- 库内命中：{report['hit']['ok']}/{report['hit']['total']}（{report['hit']['accuracy']:.1%}）",
        f"- 库外拒答：{report['refusal']['ok']}/{report['refusal']['total']}（{report['refusal']['accuracy']:.1%}）",
        f"- 引用准确：{report['citation_accuracy']:.1%}",
        f"- 延迟：平均 {report['latency_ms']['avg']} ms / P95 {report['latency_ms']['p95']} ms",
    ]
    if info := report.get("provenance"):
        lines.extend([
            f"- 评测开始时间（UTC） `{info['started_at_utc']}`",
            f"- 本地评测代码 `{info['commit'] or 'unknown'}`，工作区 `{info['worktree']}`",
            f"- 题集 SHA-256 `{info['dataset_sha256']}`",
        ])
    if report.get("by_tag"):
        lines.append("")
        lines.append("| 标签 | 正确/总数 | 准确率 |")
        lines.append("| --- | --- | --- |")
        for tag, bucket in sorted(report["by_tag"].items()):
            lines.append(f"| {tag} | {bucket['ok']}/{bucket['total']} | {bucket['accuracy']:.1%} |")
    failures = [item for item in report["results"] if not item["ok"]]
    lines.append("")
    lines.append("## 未通过用例" if failures else "## 结果：全部通过")
    for item in failures:
        lines.append(
            f"- `{item['id']}` {item['expect']} / {item['tag']}：{item['question']}"
            f"（found={item['found']}，citation_ok={item['citation_ok']}，error={item['error']}）"
        )
        for citation in item.get("citations") or []:
            citation_label = " ".join(
                str(citation.get(field) or "")
                for field in ("standard_no", "clause", "item_name", "kind", "page")
            ).strip()
            lines.append(
                f"  - 实际引用：{citation_label}；"
                f"knowledge_id={citation.get('weknora_knowledge_id') or '未提供'}；"
                f"chunk_id={citation.get('weknora_chunk_id') or '未提供'}"
            )
    return "\n".join(lines) + "\n"


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--from-store", action="store_true", help="use locally published KBs instead of dataset.kbs")
    parser.add_argument("--mode", choices=["auto", "weknora", "keyword"], default="auto")
    parser.add_argument(
        "--knowledge-id",
        default=os.getenv("P0_WEKNORA_EVAL_KNOWLEDGE_ID", ""),
        help="scope all dataset KBs to one synthetic WeKnora knowledge ID (or set P0_WEKNORA_EVAL_KNOWLEDGE_ID)",
    )
    parser.add_argument("--report", default="", help="write JSON report here")
    parser.add_argument("--markdown", default="", help="write Markdown report here")
    parser.add_argument("--strict", action="store_true", help="exit 1 if any case fails")
    args = parser.parse_args(argv)
    started = datetime.now(timezone.utc).isoformat(timespec="seconds")
    before = _checkout()
    # F9: hash exactly the input bytes parsed, never a later read of the file.
    raw = Path(args.dataset).read_bytes()
    dataset = json.loads(raw.decode("utf-8"))
    try:
        report = evaluate(
            dataset,
            mode=args.mode,
            from_store=args.from_store,
            knowledge_id=args.knowledge_id,
        )
    except (ValueError, weknora.WeKnoraError, weknora.WeKnoraUnavailable) as exc:
        print(f"评测失败：{exc}", file=sys.stderr)
        return 2
    # F10: a changed checkout cannot identify a single evaluation revision.
    after = _checkout()
    if before is None or after is None:
        commit, state = None, "unknown"
    elif before != after:
        commit, state = None, "changed"
    else:
        commit, state = before
    report["provenance"] = {
        "commit": commit, "worktree": state, "started_at_utc": started,
        "dataset_sha256": hashlib.sha256(raw).hexdigest(),
    }
    markdown_text = markdown(report)
    print(markdown_text)
    if args.report:
        Path(args.report).write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    if args.markdown:
        Path(args.markdown).write_text(markdown_text, encoding="utf-8")
    if args.strict and any(not item["ok"] for item in report["results"]):
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
