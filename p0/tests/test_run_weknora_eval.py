import json
from pathlib import Path

import pytest

from scripts import run_weknora_eval as evaluator


def test_demo_hit_cases_pin_complete_citation_metadata():
    path = Path(__file__).resolve().parents[1] / "eval" / "weknora_qa.demo.json"
    dataset = json.loads(path.read_text(encoding="utf-8"))
    hits = [case for case in dataset["cases"] if case["expect"] == "hit"]

    assert len(hits) == 14
    assert dataset.get("synthetic_only") is True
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
        "synthetic_only": True,
        "weknora_title": "Q-DEMO-001-2026.md",
        "kbs": [{"standard_id": "std_demo", "weknora": {"knowledge_id": "synthetic-remote-kid"},
                 "chunks": [{"id": "c1", "standard_id": "std_demo"}]}],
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


def test_report_keeps_citation_identity_and_scope_but_not_quote_or_arbitrary_fields(monkeypatch):
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    answer = _answer("weknora", {
        "standard_id": "std_demo",
        "standard_no": "Q/DEMO 001-2026",
        "standard_name": "演示标准",
        "clause": "5.2",
        "kind": "requirement",
        "item_name": "外观检查",
        "page": 2,
        "weknora_knowledge_id": "synthetic-remote-kid",
        "weknora_chunk_id": "remote-chunk-1",
        "score": 0.81,
        "source": "weknora",
        "quote": "不应进入审计元数据",
        "api_key": "must-not-be-copied",
    })
    answer["retrieval"].update({
        "kb_id": "synthetic-kb",
        "knowledge_ids": ["synthetic-remote-kid"],
        "query_rewrite": {"applied": True, "cached": False, "model": "demo", "reason": "rewritten",
                           "raw_query": "must-not-be-copied"},
        "api_key": "must-not-be-copied",
    })
    monkeypatch.setattr(evaluator.standard_qa, "answer", lambda *args, **kwargs: answer)

    report = evaluator.evaluate(_dataset(), mode="weknora")
    result = report["results"][0]

    assert result["citation_ok"] is False
    assert result["citations"] == [{
        "standard_id": "std_demo",
        "standard_no": "Q/DEMO 001-2026",
        "standard_name": "演示标准",
        "clause": "5.2",
        "item_name": "外观检查",
        "page": 2,
        "kind": "requirement",
        "weknora_knowledge_id": "synthetic-remote-kid",
        "weknora_chunk_id": "remote-chunk-1",
        "score": 0.81,
        "source": "weknora",
    }]
    assert result["retrieval"] == {
        "mode": "weknora",
        "kb_id": "synthetic-kb",
        "top_score": 0.8,
        "knowledge_ids": ["synthetic-remote-kid"],
        "query_rewrite": {"applied": True, "cached": False, "model": "demo", "reason": "rewritten"},
    }
    assert "quote" not in result["citations"][0]
    assert "api_key" not in result["retrieval"]
    rendered = evaluator.markdown(report)
    assert "Q/DEMO 001-2026 5.2 外观检查 requirement 2" in rendered
    assert "knowledge_id=synthetic-remote-kid" in rendered
    assert "chunk_id=remote-chunk-1" in rendered
    assert "不应进入审计元数据" not in rendered


def test_report_ignores_malformed_citation_entries(monkeypatch):
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    answer = _answer("weknora")
    answer["citations"] = [None, "unexpected", {"clause": "5.1", "quote": "body"}]
    monkeypatch.setattr(evaluator.standard_qa, "answer", lambda *args, **kwargs: answer)

    result = evaluator.evaluate(_dataset(), mode="weknora")["results"][0]

    assert result["citations"] == [{"clause": "5.1"}]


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


def test_weknora_eval_without_explicit_knowledge_scope_fails_before_query(monkeypatch):
    # F4: no remote ID would broaden hybrid-search to the whole KB.
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    dataset = _dataset()
    dataset["kbs"][0].pop("weknora")
    monkeypatch.setattr(
        evaluator.standard_qa,
        "answer",
        lambda *args, **kwargs: pytest.fail("unscoped WeKnora request must not run"),
    )

    with pytest.raises(ValueError, match="requires an explicit knowledge_id scope"):
        evaluator.evaluate(dataset, mode="weknora")


def test_checked_in_demo_cannot_issue_unscoped_live_search(monkeypatch):
    # The published demo has citation chunks but intentionally no remote ID.
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    path = Path(__file__).resolve().parents[1] / "eval" / "weknora_qa.demo.json"
    dataset = json.loads(path.read_text(encoding="utf-8"))
    monkeypatch.setattr(
        evaluator.standard_qa,
        "answer",
        lambda *args, **kwargs: pytest.fail("checked-in demo must not search an entire live KB"),
    )

    with pytest.raises(ValueError, match="requires an explicit knowledge_id scope"):
        evaluator.evaluate(dataset, mode="weknora")


def test_auto_mode_with_configured_weknora_also_requires_scope(monkeypatch):
    # F4: auto selects the live backend when configured, so it needs the same guard.
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    dataset = _dataset()
    dataset["kbs"][0].pop("weknora")
    monkeypatch.setattr(
        evaluator.standard_qa,
        "answer",
        lambda *args, **kwargs: pytest.fail("auto mode must not broaden a live search"),
    )

    with pytest.raises(ValueError, match="requires an explicit knowledge_id scope"):
        evaluator.evaluate(dataset, mode="auto")


def test_weknora_eval_rejects_more_than_twenty_knowledge_ids(monkeypatch):
    # F5: the WeKnora client omits the filter above 20 IDs, so fail closed.
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    dataset = _dataset()
    dataset["kbs"] = [
        {"weknora": {"knowledge_id": "same-synthetic-kid"}, "chunks": [{"id": str(index)}]}
        for index in range(21)
    ]
    monkeypatch.setattr(
        evaluator.standard_qa,
        "answer",
        lambda *args, **kwargs: pytest.fail("oversized WeKnora scope must not run"),
    )

    with pytest.raises(ValueError, match="at most 20 scoped knowledge IDs"):
        evaluator.evaluate(dataset, mode="weknora")


def test_from_store_scope_gate_rejects_unmapped_published_kb(monkeypatch):
    from app import standard_store

    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    monkeypatch.setattr(standard_store, "published_kbs", lambda: [{"chunks": [{"id": "c1"}]}])
    monkeypatch.setattr(
        evaluator.standard_qa,
        "answer",
        lambda *args, **kwargs: pytest.fail("unmapped store record must not trigger search"),
    )

    with pytest.raises(ValueError, match="requires an explicit knowledge_id scope"):
        evaluator.evaluate(_dataset(), mode="weknora", from_store=True)


def test_from_store_rejects_synthetic_override(monkeypatch):
    from app import standard_store

    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    store_reads = []
    monkeypatch.setattr(standard_store, "published_kbs", lambda: store_reads.append(True) or [])
    monkeypatch.setattr(evaluator.standard_qa, "answer", lambda *_a, **_kw: pytest.fail("must reject before evaluation"))
    with pytest.raises(ValueError, match="not --from-store"):
        evaluator.evaluate(
            _dataset(), mode="weknora", from_store=True, knowledge_id="synthetic-only"
        )
    assert store_reads == []


def test_from_store_scope_gate_rejects_more_than_twenty_records(monkeypatch):
    from app import standard_store

    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    monkeypatch.setattr(
        standard_store,
        "published_kbs",
        lambda: [
            {"weknora": {"knowledge_id": f"synthetic-{index}"}, "chunks": []}
            for index in range(21)
        ],
    )
    monkeypatch.setattr(
        evaluator.standard_qa,
        "answer",
        lambda *args, **kwargs: pytest.fail("oversized store scope must not trigger search"),
    )

    with pytest.raises(ValueError, match="at most 20 scoped knowledge IDs"):
        evaluator.evaluate(_dataset(), mode="weknora", from_store=True)


def test_cli_knowledge_id_scopes_synthetic_dataset(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    dataset_path = tmp_path / "dataset.json"
    dataset_path.write_text(json.dumps(_dataset()), encoding="utf-8")
    captured = {}

    def answer_weknora(question, kbs, **kwargs):
        captured["ids"] = [kb["weknora"]["knowledge_id"] for kb in kbs]
        captured["trusted_binding"] = kwargs["trusted_eval_binding"]
        return _answer("weknora")

    monkeypatch.setattr(evaluator.standard_qa, "answer_weknora", answer_weknora)
    result = evaluator.main(
        ["--dataset", str(dataset_path), "--mode", "weknora", "--knowledge-id", "synthetic-only"]
    )

    assert result == 0
    assert captured["ids"] == ["synthetic-only"]
    assert captured["trusted_binding"] == ("std_demo", "synthetic-only", "Q-DEMO-001-2026.md")
    assert json.loads(dataset_path.read_text(encoding="utf-8"))["kbs"][0].get("weknora") == {
        "knowledge_id": "synthetic-remote-kid"
    }
    assert "实际模式：`weknora`" in capsys.readouterr().out


def test_full_marked_demo_eval_keeps_all_online_searches_on_one_synthetic_id(monkeypatch):
    from app import standard_store

    dataset_path = Path(__file__).resolve().parents[1] / "eval" / "weknora_qa.demo.json"
    dataset = json.loads(dataset_path.read_text(encoding="utf-8"))
    monkeypatch.setattr(evaluator.weknora, "configured", lambda: True)
    monkeypatch.setattr(evaluator.weknora, "config_from_env",
                        lambda: evaluator.weknora.WeKnoraConfig("http://x", "k", "kb"))
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict",
                        lambda: pytest.fail("synthetic eval must not read business publication snapshot"))
    monkeypatch.setattr(evaluator.weknora, "assert_knowledge_owner", lambda *_a, **_kw: True)
    scopes = []

    def fake_search(_question, chunks, *, knowledge_ids, **_kwargs):
        scopes.append(list(knowledge_ids))
        chunk = chunks[0]
        return {"citations": [{**chunk, "quote": chunk["text"],
                               "weknora_knowledge_id": "synthetic-wk-1", "score": 0.8}],
                "top_score": 0.8, "meta": {}, "kb_id": "kb"}

    monkeypatch.setattr(evaluator.weknora, "search", fake_search)
    report = evaluator.evaluate(dataset, mode="weknora", knowledge_id="synthetic-wk-1")

    assert report["total"] == 22
    assert len(scopes) == 14
    assert scopes == [["synthetic-wk-1"]] * 14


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
