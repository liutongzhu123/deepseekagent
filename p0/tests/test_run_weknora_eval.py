import json
from pathlib import Path

import pytest

from scripts import run_weknora_eval as evaluator


def test_demo_hit_cases_pin_complete_citation_metadata():
    path = Path(__file__).resolve().parents[1] / "eval" / "weknora_qa.demo.json"
    dataset = json.loads(path.read_text(encoding="utf-8"))
    hits = [case for case in dataset["cases"] if case["expect"] == "hit"]

    assert len(hits) == 14
    assert all(
        case.get("expected_kind") in {"requirement", "method"}
        and case.get("expected_item_name")
        and isinstance(case.get("expected_page"), int)
        for case in hits
    )
    method_case = next(case for case in hits if case["id"] == "q14")
    assert (method_case["expected_kind"], method_case["expected_page"]) == ("method", 3)


def _dataset():
    return {
        "name": "synthetic eval-mode test",
        "kbs": [{"chunks": [{"id": "c1"}]}],
        "cases": [
            {
                "id": "q1",
                "question": "演示要求是什么？",
                "expect": "hit",
                "standard_no": "Q/DEMO 001-2026",
                "clause": "5.1",
                "expected_kind": "requirement",
                "expected_item_name": "外观检查",
                "expected_page": 2,
                "tag": "direct",
            }
        ],
    }


def _answer(mode, citation=None):
    return {
        "found": True,
        "answer": "合成答案",
        "citations": [citation or {
            "standard_no": "Q/DEMO 001-2026",
            "clause": "5.1",
            "kind": "requirement",
            "item_name": "外观检查",
            "page": 2,
        }],
        "retrieval": {"mode": mode, "top_score": 0.8},
    }


@pytest.mark.parametrize(
    "wrong_field,citation",
    [
        ("kind", {"kind": "method", "item_name": "外观检查", "page": 2}),
        ("item_name", {"kind": "requirement", "item_name": "密封性能", "page": 2}),
        ("page", {"kind": "requirement", "item_name": "外观检查", "page": 3}),
        ("missing_metadata", {"kind": "requirement", "page": 2}),
    ],
)
def test_supplied_citation_metadata_must_match(monkeypatch, wrong_field, citation):
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    monkeypatch.setattr(
        evaluator.standard_qa,
        "answer",
        lambda *args, **kwargs: _answer(
            "weknora",
            {"standard_no": "Q/DEMO 001-2026", "clause": "5.1", **citation},
        ),
    )

    report = evaluator.evaluate(_dataset(), mode="weknora")

    assert report["results"][0]["citation_ok"] is False, wrong_field
    assert report["hit"]["ok"] == 0


def test_one_fully_matching_citation_is_enough(monkeypatch):
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    answer = _answer("weknora")
    answer["citations"].insert(0, {
        "standard_no": "Q/DEMO 001-2026",
        "clause": "5.1",
        "kind": "method",
        "item_name": "外观检查",
        "page": 3,
    })
    monkeypatch.setattr(evaluator.standard_qa, "answer", lambda *args, **kwargs: answer)

    report = evaluator.evaluate(_dataset(), mode="weknora")

    assert report["results"][0]["citation_ok"] is True


def test_method_citation_passes_when_method_is_expected(monkeypatch):
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    dataset = _dataset()
    dataset["cases"][0].update(
        clause="5.3",
        expected_kind="method",
        expected_item_name="阻燃性能",
        expected_page=3,
    )
    answer = _answer(
        "weknora",
        {
            "standard_no": "Q/DEMO 001-2026",
            "clause": "5.3",
            "kind": "method",
            "item_name": "阻燃性能",
            "page": 3,
        },
    )
    monkeypatch.setattr(evaluator.standard_qa, "answer", lambda *args, **kwargs: answer)

    report = evaluator.evaluate(dataset, mode="weknora")

    assert report["results"][0]["citation_ok"] is True
    assert report["hit"]["ok"] == 1


def test_legacy_cases_keep_standard_clause_contract(monkeypatch):
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    dataset = _dataset()
    case = dataset["cases"][0]
    for key in ("expected_kind", "expected_item_name", "expected_page"):
        case.pop(key)
    answer = _answer("weknora", {"standard_no": "Q/DEMO 001-2026", "clause": "5.1"})
    monkeypatch.setattr(evaluator.standard_qa, "answer", lambda *args, **kwargs: answer)

    report = evaluator.evaluate(dataset, mode="weknora")

    assert report["results"][0]["ok"] is True


def test_explicit_weknora_mode_requires_configuration(monkeypatch):
    # F1: absent endpoint/key/KB must fail before any dataset case is evaluated.
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: False)
    monkeypatch.setattr(
        evaluator.standard_qa,
        "answer",
        lambda *args, **kwargs: pytest.fail("evaluation must stop before query"),
    )

    with pytest.raises(ValueError, match="requires a configured WeKnora"):
        evaluator.evaluate(_dataset(), mode="weknora")


def test_cli_returns_configuration_error_for_explicit_weknora_mode(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: False)
    dataset_path = tmp_path / "dataset.json"
    dataset_path.write_text('{"name":"synthetic","cases":[{"question":"q"}]}', encoding="utf-8")

    result = evaluator.main(["--dataset", str(dataset_path), "--mode", "weknora"])

    assert result == 2
    assert "mode=weknora requires a configured WeKnora" in capsys.readouterr().err


def test_explicit_weknora_mode_rejects_runtime_fallback(monkeypatch):
    # F2: if the client returns a keyword fallback, it cannot count as a
    # WeKnora hit even when its answer and citation otherwise look correct.
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    monkeypatch.setattr(
        evaluator.standard_qa,
        "answer",
        lambda *args, **kwargs: _answer("keyword-fallback"),
    )

    report = evaluator.evaluate(_dataset(), mode="weknora")

    assert report["requested_mode"] == "weknora"
    assert report["mode"] == "keyword-fallback"
    assert report["actual_modes"] == {"keyword-fallback": 1}
    assert report["results"][0]["error"] == "unexpected_backend"
    assert report["results"][0]["ok"] is False
    assert "实际模式：`keyword-fallback`" in evaluator.markdown(report)


def test_explicit_weknora_mode_rejects_missing_backend_metadata(monkeypatch):
    # Missing telemetry must not be inferred from the requested mode.
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    monkeypatch.setattr(
        evaluator.standard_qa,
        "answer",
        lambda *args, **kwargs: {
            "found": True,
            "answer": "合成答案",
            "citations": [{"standard_no": "Q/DEMO 001-2026", "clause": "5.1"}],
        },
    )

    report = evaluator.evaluate(_dataset(), mode="weknora")

    assert report["mode"] == "unknown"
    assert report["actual_modes"] == {"unknown": 1}
    assert report["results"][0]["error"] == "unexpected_backend"
    assert report["results"][0]["ok"] is False


def test_auto_mode_reports_the_backend_actually_used(monkeypatch):
    # Auto mode permits the fallback, but the report must name it accurately.
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    monkeypatch.setattr(
        evaluator.standard_qa,
        "answer",
        lambda *args, **kwargs: _answer("keyword-fallback"),
    )

    report = evaluator.evaluate(_dataset(), mode="auto")

    assert report["requested_mode"] == "auto"
    assert report["mode"] == "keyword-fallback"
    assert report["actual_modes"] == {"keyword-fallback": 1}
    assert report["results"][0]["ok"] is True
