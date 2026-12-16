#!/usr/bin/env python3
"""Compare WeKnora hybrid-search vs knowledge-search (rerank) hit quality (T404).

The QA chain defaults to hybrid search. This diagnostic requests
the same query set through both paths (``rerank=False`` = raw hybrid-search,
``rerank=True`` = knowledge-search + rerank) and compares hit / citation /
refusal quality and latency, so the rerank switch can be judged on data instead
of feel. Current scoped CNZ retrieval does not support reranking. Never
remove knowledge scope to force a comparison. Invalid runs exit 1.

Dataset format matches ``scripts/run_weknora_eval.py``::

    {"cases":[{"id":"q01","question":"...","expect":"hit|refuse",
               "standard_no":"...","clause":"5.1","tag":"direct"}]}

Usage::

    python scripts/compare_retrieval.py --from-store \
      --dataset eval/weknora_qa.demo.json \
      --report /tmp/retrieval-compare.json --markdown /tmp/retrieval-compare.md
"""
from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import standard_qa, standard_store  # noqa: E402
from scripts.run_weknora_eval import _citation_matches, _refusal_result  # noqa: E402


def _percentile(values: list[float], percent: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round((percent / 100) * (len(ordered) - 1)))))
    return ordered[index]


def _backend_check(answer: dict, rerank: bool) -> tuple[str, str, bool]:
    """Return actual backend, failure category and path confirmation.

    F1: a local fallback or absent backend must not earn WeKnora credit.
    F2: scope failures are not legitimate out-of-domain refusals.
    F3: an answer needs the requested boolean rerank flag. A domain
    guard may refuse before search and cannot measure backend latency.
    F6: malformed answer envelopes cannot supply valid timing samples.
    F7: kb_id alone identifies a knowledge base, not the retrieval path.
    """
    meta = answer.get("retrieval")
    meta = meta if isinstance(meta, dict) else {}
    mode = meta.get("mode")
    if mode != "weknora":
        known = ("local-fallback", "keyword-fallback", "local", "keyword", "vector")
        return mode if mode in known else "unknown", "unexpected_backend", False
    if "knowledge_scope" in meta:
        return mode, "invalid_scope", False
    if not isinstance(answer.get("found"), bool) or not isinstance(answer.get("citations"), list):
        return mode, "invalid_response", False
    if (not answer["found"] and "kb_id" not in meta and "rerank" not in meta
            and any(meta.get(k) for k in ("domain_guard", "standard_filter", "clause_filter"))):
        return mode, "", False
    if meta.get("rerank") is not rerank:
        return mode, "unverified_path", False
    return mode, "", True


def evaluate(dataset: dict, *, rerank: bool, from_store: bool = False,
             repeat: int = 1) -> dict:
    kbs = standard_store.published_kbs() if from_store else (dataset.get("kbs") or [])
    cases = dataset.get("cases") or []
    if not isinstance(cases, list) or not cases:
        raise ValueError("dataset has no cases")
    latencies: list[float] = []
    hits = refusals = hit_ok = refusal_ok = citation_ok = 0
    results: list[dict] = []
    for case in cases:
        question = str(case.get("question") or "").strip()
        expected = str(case.get("expect") or "hit").strip().lower()
        expected_no = str(case.get("standard_no") or "").strip()
        expected_clause = str(case.get("clause") or "").strip()
        for _ in range(max(1, int(repeat))):
            started = time.perf_counter()
            try:
                answer = standard_qa.answer(question, kbs, mode="weknora", rerank=rerank)
            except Exception:  # F4: avoid leaking request or credential details.
                answer = {"found": False, "citations": []}
                mode, error, confirmed = "unavailable", "exception", False
            else:
                if not isinstance(answer, dict):
                    answer = {}
                mode, error, confirmed = _backend_check(answer, rerank)
            latency = (time.perf_counter() - started) * 1000
            if confirmed:
                latencies.append(latency)
            found = answer.get("found") is True
            citations = answer.get("citations")
            if expected == "refuse":
                refusals += 1
                ok, _ = _refusal_result(answer, error)
                refusal_ok += 1 if ok else 0
            else:
                hits += 1
                cited = not error and found and isinstance(citations, list) and _citation_matches(
                    citations, expected_no, expected_clause,
                    str(case["expected_kind"]).strip().lower() if case.get("expected_kind") is not None else None,
                    str(case["expected_item_name"]).strip() if case.get("expected_item_name") is not None else None,
                    case.get("expected_page"),
                )
                citation_ok += 1 if cited else 0
                ok = cited and not error
                hit_ok += 1 if ok else 0
            results.append({
                "id": case.get("id", ""),
                "question": question,
                "expect": expected,
                "mode": mode,
                "path_confirmed": confirmed,
                "ok": ok,
                "latency_ms": round(latency, 1),
                "error": error,
            })
    return {
        "rerank": rerank,
        "kb_count": len(kbs),
        "cases": len(cases),
        "runs": len(results),
        "actual_modes": dict(Counter(row["mode"] for row in results)),
        "invalid_runs": sum(bool(row["error"]) for row in results),
        "confirmed_runs": len(latencies),
        "hit": {"total": hits, "ok": hit_ok},
        "refusal": {"total": refusals, "ok": refusal_ok},
        "citation_ok": citation_ok,
        "latency_ms": {
            "p50": round(_percentile(latencies, 50), 1) if latencies else None,
            "p95": round(_percentile(latencies, 95), 1) if latencies else None,
            "avg": round(statistics.fmean(latencies), 1) if latencies else None,
        },
        "results": results,
    }


def _rate(part: int, total: int) -> str:
    return f"{part / total:.1%}" if total else "-"


def _usable(report: dict) -> bool:
    # F5: guard-only datasets provide no evidence for the requested path.
    return report["invalid_runs"] == 0 and report["confirmed_runs"] > 0


def markdown(hybrid: dict, rerank: dict) -> str:
    def modes(report):
        return ", ".join(f"{name} × {n}" for name, n in sorted(report["actual_modes"].items()))

    def latency(report, key):
        value = report["latency_ms"][key]
        return value if value is not None else "—"

    lines = [
        "| 指标 | hybrid-search（无 rerank） | knowledge-search（带 rerank） |",
        "|---|---|---|",
        f"| 实际模式 | {modes(hybrid)} | {modes(rerank)} |",
        f"| 异常次数 | {hybrid['invalid_runs']} | {rerank['invalid_runs']} |",
        f"| 已确认检索路径的次数 | {hybrid['confirmed_runs']} | {rerank['confirmed_runs']} |",
        f"| 库内命中率 | {_rate(hybrid['hit']['ok'], hybrid['hit']['total'])} | "
        f"{_rate(rerank['hit']['ok'], rerank['hit']['total'])} |",
        f"| 引用准确率 | {_rate(hybrid['citation_ok'], hybrid['hit']['total'])} | "
        f"{_rate(rerank['citation_ok'], rerank['hit']['total'])} |",
        f"| 库外拒答率 | {_rate(hybrid['refusal']['ok'], hybrid['refusal']['total'])} | "
        f"{_rate(rerank['refusal']['ok'], rerank['refusal']['total'])} |",
        f"| P50 延迟 (ms) | {latency(hybrid, 'p50')} | {latency(rerank, 'p50')} |",
        f"| P95 延迟 (ms) | {latency(hybrid, 'p95')} | {latency(rerank, 'p95')} |",
    ]
    if not all(map(_usable, (hybrid, rerank))):
        lines.extend(["", "存在异常或未确认的检索路径，本次结果不可用于两种检索方式的验收对比。"])
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dataset", required=True)
    parser.add_argument("--from-store", action="store_true")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--report", help="write JSON here")
    parser.add_argument("--markdown", help="write Markdown comparison here")
    args = parser.parse_args(argv)
    dataset = json.loads(Path(args.dataset).read_text(encoding="utf-8"))
    hybrid = evaluate(dataset, rerank=False, from_store=args.from_store, repeat=args.repeat)
    rerank = evaluate(dataset, rerank=True, from_store=args.from_store, repeat=args.repeat)
    text = markdown(hybrid, rerank)
    print(text)
    if args.report:
        Path(args.report).write_text(
            json.dumps({"hybrid": hybrid, "rerank": rerank}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    if args.markdown:
        Path(args.markdown).write_text("# WeKnora 检索命中质量对比（T404）\n\n" + text + "\n",
                                       encoding="utf-8")
    return 0 if _usable(hybrid) and _usable(rerank) else 1


if __name__ == "__main__":
    raise SystemExit(main())
