"""Regression cases for the two requested WeKnora retrieval paths."""
import json

import pytest

from scripts import compare_retrieval as compare


def dataset():
    return {"kbs": [{"standard_id": "demo"}], "cases": [
        {"id": "hit", "question": "hit", "expect": "hit", "clause": "5.1"},
        {"id": "out", "question": "out", "expect": "refuse"},
    ]}


def respond(monkeypatch, metadata):
    def answer(question, *args, **kwargs):
        return {"found": question == "hit", "retrieval": metadata,
                "citations": [{"clause": "5.1"}] if question == "hit" else []}

    monkeypatch.setattr(compare.standard_qa, "answer", answer)


@pytest.mark.parametrize("metadata", [
    {"mode": "keyword-fallback"}, {"mode": "local-fallback"}, {},
    {"mode": "keyword"}, "broken", None,
])
def test_fallback_or_unknown_cannot_score(monkeypatch, metadata):
    respond(monkeypatch, metadata)
    for rerank in (False, True):
        r = compare.evaluate(dataset(), rerank=rerank, repeat=2)
        assert r["hit"]["ok"] == r["refusal"]["ok"] == r["citation_ok"] == 0
        assert r["invalid_runs"] == 4 and r["latency_ms"]["p95"] is None
        assert all(row["error"] == "unexpected_backend" for row in r["results"])


@pytest.mark.parametrize("rerank", [True, False])
def test_confirmed_path_and_guard_refusal(monkeypatch, rerank):
    respond(monkeypatch, {"mode": "weknora", "rerank": rerank})
    r = compare.evaluate(dataset(), rerank=rerank)
    assert r["hit"]["ok"] == r["refusal"]["ok"] == r["citation_ok"] == 1
    assert r["invalid_runs"] == 0 and r["actual_modes"] == {"weknora": 2}
    assert r["latency_ms"]["p95"] is not None
    respond(monkeypatch, {"mode": "weknora", "domain_guard": "no_overlap"})
    r = compare.evaluate(dataset(), rerank=rerank)
    assert r["hit"]["ok"] == 0 and r["refusal"]["ok"] == 1
    assert r["results"][0]["error"] == "unverified_path"
    assert r["latency_ms"]["p95"] is None


@pytest.mark.parametrize("value", [True, 0, "false", None])
def test_incorrect_or_malformed_rerank_flag(monkeypatch, value):
    respond(monkeypatch, {"mode": "weknora", "rerank": value})
    r = compare.evaluate(dataset(), rerank=False)
    assert r["invalid_runs"] == 2
    assert not any(item["ok"] for item in r["results"])


def test_scope_error_is_not_a_valid_refusal(monkeypatch):
    respond(monkeypatch, {"mode": "weknora", "knowledge_scope": "remote_owner_missing"})
    r = compare.evaluate(dataset(), rerank=False)
    assert r["refusal"]["ok"] == 0
    assert r["results"][1]["error"] == "invalid_scope"


def test_cli_reports_actual_modes_and_rejects_fallback(tmp_path, monkeypatch):
    respond(monkeypatch, {"mode": "keyword-fallback"})
    src, dest, md = [tmp_path / name for name in ("in.json", "out.json", "out.md")]
    src.write_text(json.dumps(dataset()))
    assert compare.main(["--dataset", str(src), "--report", str(dest), "--markdown", str(md)]) == 1
    assert "keyword-fallback" in md.read_text() and "不可用于" in md.read_text()
    for report in json.loads(dest.read_text()).values():
        assert report["actual_modes"] == {"keyword-fallback": 2}
        assert report["results"][0]["mode"] == "keyword-fallback"


def test_no_sensitive_errors(monkeypatch):
    def fail(*a, **kw):
        raise RuntimeError("private details")

    monkeypatch.setattr(compare.standard_qa, "answer", fail)
    report = compare.evaluate(dataset(), rerank=False)
    assert "private details" not in json.dumps(report)
    assert report["invalid_runs"] == 2 and report["refusal"]["ok"] == 0


def test_guard_only_cannot_certify_either_path(monkeypatch):
    respond(monkeypatch, {"mode": "weknora", "standard_filter": ["other"]})
    data = dataset()
    data["cases"] = data["cases"][1:]
    report = compare.evaluate(data, rerank=False)
    assert report["refusal"]["ok"] == 1 and report["confirmed_runs"] == 0
    assert "不可用于" in compare.markdown(report, report)


def test_hit_needs_requested_metadata_when_declared(monkeypatch):
    respond(monkeypatch, {"mode": "weknora", "rerank": False})
    data = dataset()
    data["cases"][0]["expected_kind"] = "method"
    r = compare.evaluate(data, rerank=False)
    assert r["hit"]["ok"] == r["citation_ok"] == 0


def test_actual_keyword_fallback_is_not_a_comparison(monkeypatch):
    from app import weknora
    from pathlib import Path

    monkeypatch.setattr(weknora, "configured", lambda: False)
    monkeypatch.setattr(weknora, "required", lambda: False)
    monkeypatch.setattr(compare.standard_qa, "default_embedder", lambda: None)
    monkeypatch.setattr(compare.standard_qa.rewrite_cache, "from_env", lambda: None)
    data = json.loads((Path(__file__).resolve().parents[1] / "eval/weknora_qa.demo.json").read_bytes())
    for rerank in (True, False):
        r = compare.evaluate(data, rerank=rerank)
        assert r["actual_modes"] == {"keyword-fallback": 22}
        assert r["confirmed_runs"] == 0 and r["invalid_runs"] == 22
        assert r["refusal"]["ok"] == r["hit"]["ok"] == r["citation_ok"] == 0


@pytest.mark.parametrize("raw", [{"found": "no", "citations": []}, {"found": False}, {"found": True, "citations": {}}])
def test_bad_response_does_not_confirm_a_path(monkeypatch, raw):
    monkeypatch.setattr(compare.standard_qa, "answer", lambda *a, **kw: {
        **raw, "retrieval": {"mode": "weknora", "rerank": True}})
    report = compare.evaluate(dataset(), rerank=True)
    assert report["invalid_runs"] == 2 and report["confirmed_runs"] == 0


def test_kb_id_without_rerank_does_not_prove_a_path(monkeypatch):
    def answer(q, *a, **kw):
        result = {"found": q == "hit", "retrieval": {"mode": "weknora", "kb_id": "demo"}, "citations": []}
        if q == "hit":
            result["retrieval"]["rerank"] = True
            result["citations"] = [{"clause": "5.1"}]
        return result

    monkeypatch.setattr(compare.standard_qa, "answer", answer)
    report = compare.evaluate(dataset(), rerank=True)
    assert report["confirmed_runs"] == 1 and report["invalid_runs"] == 1
    assert report["refusal"]["ok"] == 0 and not compare._usable(report)
