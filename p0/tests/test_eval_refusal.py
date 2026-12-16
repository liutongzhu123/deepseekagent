"""Both evaluators should enforce the published refusal contract."""
import json

import pytest

from scripts import compare_retrieval, run_weknora_eval as ev


def _case():
    return {"cases": [{"id": "out", "question": "无关问题", "expect": "refuse"}]}


@pytest.mark.parametrize("response,expected", [
    ({"found": False, "citations": []}, True),
    ({"found": False, "citations": [{"clause": "5.2"}]}, False),
    ({"found": False, "citations": [None]}, False),
    ({"found": False, "citations": {}}, False),
    ({"found": False, "citations": None}, False),
    ({"found": False}, False),
    ({"found": True, "citations": []}, False),
    ({"found": 0, "citations": []}, False),
    ({"citations": []}, False),
    ({}, False),
])
def test_refusal_needs_explicit_negative_and_empty_citations(monkeypatch, response, expected):
    monkeypatch.setattr(ev.standard_qa, "answer", lambda *a, **kw: {
        **response, "retrieval": {"mode": "weknora", "rerank": kw.get("rerank", False)}
    })
    report = ev.evaluate(_case(), mode="keyword")
    assert report["results"][0]["ok"] is expected
    assert report["results"][0]["citation_ok"] is (response.get("citations") == [])
    for other in (report, compare_retrieval.evaluate(_case(), rerank=False),
                  compare_retrieval.evaluate(_case(), rerank=True)):
        assert other["refusal"]["ok"] == int(expected)
        assert other["results"][0]["ok"] is expected


def test_exception_does_not_count_as_refusal(monkeypatch):
    def fail(*a, **kw):
        raise RuntimeError("synthetic outage")

    monkeypatch.setattr(ev.standard_qa, "answer", fail)
    for report in (ev.evaluate(_case(), mode="keyword"), compare_retrieval.evaluate(_case(), rerank=False)):
        assert not report["results"][0]["ok"]
        assert report["results"][0]["error"]


def test_strict_rejects_false_with_citation(tmp_path, monkeypatch, capsys):
    path = tmp_path / "case.json"
    path.write_text(json.dumps(_case()), encoding="utf-8")
    monkeypatch.setattr(ev.standard_qa, "answer",
                        lambda *a, **kw: {"found": False, "citations": [{"clause": "5.3"}]})
    assert ev.main(["--mode", "keyword", "--dataset", str(path), "--strict"]) == 1
    assert "citation_ok=False" in capsys.readouterr().out


def test_both_evaluators_normalize_refusal_label(monkeypatch):
    data = _case()
    data["cases"][0]["expect"] = " REFUSE "
    monkeypatch.setattr(ev.standard_qa, "answer",
                        lambda *a, **kw: {"found": True, "citations": [{"clause": "5.2"}]})
    for report in (ev.evaluate(data, mode="keyword"), compare_retrieval.evaluate(data, rerank=True)):
        assert report["refusal"]["total"] == 1
        assert report["hit"]["total"] == 0
        assert report["results"][0]["ok"] is False
