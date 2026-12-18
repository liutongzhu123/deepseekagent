import json
from pathlib import Path

import httpx
import pytest

from app import standard_qa, standard_store, weknora


# Scoped-retrieval failures: F1 empty knowledge_ids never means an unfiltered
# KB query; F2 missing/malformed/ambiguous standard bindings refuse before
# rewrite/search; F3 shared remote IDs across standards refuse, even across
# hidden projects; F4 citations without an exact allowed ID are discarded; F5
# scoped rerank and title-only publication reuse fail closed; F6 an authorized
# remote chunk that cannot map to a local standard must not expose raw content;
# F8 maps exact composite paragraphs, F9 rejects near-tie fuzzy citations, and
# clause-filtered requests never narrow the local mapping corpus.


def _record():
    return {
        "id": "std_20260101000000_abcdef",
        "revision": 2,
        "meta": {"standard_no": "Q/TEST 123-2024", "name": "测试标准"},
        "items": [
            {
                "clause": "5.1",
                "name": "外观检查",
                "requirement": "外观应无缺陷。",
                "method": "目测检查。",
                "method_clause": "6.1",
                "page": 2,
                "method_page": 3,
            }
        ],
    }


def _chunks(record):
    return [
        {
            "id": "std_20260101000000_abcdef:5.1:req",
            "standard_id": record["id"],
            "standard_no": "Q/TEST 123-2024",
            "standard_name": "测试标准",
            "item_name": "外观检查",
            "clause": "5.1",
            "kind": "requirement",
            "kind_label": "技术要求/判定要求",
            "page": 2,
            "text": "外观应无缺陷。",
        }
    ]


def _synthetic_eval_kb():
    dataset = json.loads(
        (Path(__file__).resolve().parents[1] / "eval/weknora_qa.demo.json").read_text()
    )
    kb = dataset["kbs"][0]
    kb["weknora"] = {"knowledge_id": "kn-synthetic"}
    return dataset, kb


def _setup_synthetic_weknora_answer(monkeypatch, kb, fake_search):
    knowledge_id = kb["weknora"]["knowledge_id"]
    cfg = weknora.WeKnoraConfig("http://weknora.test", "sk-test", "kb-synthetic")
    monkeypatch.setattr(weknora, "config_from_env", lambda: cfg)
    monkeypatch.setattr(
        standard_store,
        "published_knowledge_bindings_strict",
        lambda: [(kb["standard_id"], knowledge_id)],
    )
    monkeypatch.setattr(weknora, "assert_knowledge_owner", lambda *_a, **_kw: True)
    monkeypatch.setattr(weknora, "search", fake_search)


def test_render_markdown_keeps_citation_header():
    record = _record()
    markdown = weknora.render_markdown(record, _chunks(record))
    assert "〔Q/TEST 123-2024 | 条款 5.1 | 第 2 页 | 技术要求 | 外观检查〕" in markdown
    header = weknora._parse_header(markdown)
    assert header == {
        "standard_no": "Q/TEST 123-2024",
        "clause": "5.1",
        "page": 2,
        "kind_label": "技术要求",
        "item_name": "外观检查",
    }


def test_get_knowledge_reads_current_remote_title_and_parse_status(monkeypatch):
    cfg = weknora.WeKnoraConfig(base_url="http://weknora.test", api_key="sk-test", kb_id="kb-1")
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append((request.method, request.url.path))
        return httpx.Response(
            200,
            json={"success": True, "data": {
                "id": "kn-1",
                "title": "P0 | failed",
                "parse_status": "processing",
                "knowledge_base_id": "kb-1",
            }},
        )

    monkeypatch.setattr(
        weknora,
        "_client",
        lambda _cfg: httpx.Client(
            base_url=cfg.base_url,
            transport=httpx.MockTransport(handler),
            headers={"X-API-Key": cfg.api_key},
        ),
    )
    assert weknora.get_knowledge("kn-1", cfg) == {
        "id": "kn-1", "title": "P0 | failed", "parse_status": "processing", "knowledge_base_id": "kb-1"
    }
    assert calls == [("GET", "/api/v1/knowledge/kn-1")]


@pytest.mark.parametrize(
    "data",
    [
        None,
        {"id": "wrong-id", "title": "P0 | failed", "parse_status": "failed", "knowledge_base_id": "kb-1"},
        {"id": "kn-1", "title": "", "parse_status": "failed", "knowledge_base_id": "kb-1"},
        {"id": "kn-1", "title": "P0 | failed", "knowledge_base_id": "kb-1"},
        {"id": "kn-1", "title": "P0 | failed", "parse_status": "failed"},
        {"id": "kn-1", "title": "P0 | failed", "parse_status": "future-state", "knowledge_base_id": "kb-1"},
        {"id": "kn-1", "title": "P0 | failed", "parse_status": "failed", "knowledge_base_id": "kb-other"},
    ],
)
def test_get_knowledge_fails_closed_on_incomplete_or_mismatched_record(monkeypatch, data):
    cfg = weknora.WeKnoraConfig(base_url="http://weknora.test", api_key="sk-test", kb_id="kb-1")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": data})

    monkeypatch.setattr(
        weknora,
        "_client",
        lambda _cfg: httpx.Client(base_url=cfg.base_url, transport=httpx.MockTransport(handler)),
    )
    try:
        weknora.get_knowledge("kn-1", cfg)
    except weknora.WeKnoraError:
        pass
    else:
        raise AssertionError("malformed or cross-KB record must fail closed")


def test_get_knowledge_fails_closed_on_nonobject_json(monkeypatch):
    cfg = weknora.WeKnoraConfig(base_url="http://weknora.test", api_key="sk-test", kb_id="kb-1")
    monkeypatch.setattr(
        weknora,
        "_client",
        lambda _cfg: httpx.Client(
            base_url=cfg.base_url,
            transport=httpx.MockTransport(lambda _request: httpx.Response(200, json=[])),
        ),
    )
    with pytest.raises(weknora.WeKnoraError, match="必须是 JSON 对象"):
        weknora.get_knowledge("kn-1", cfg)


def test_weknora_search_maps_citations(monkeypatch):
    record = _record()
    chunks = _chunks(record)
    cfg = weknora.WeKnoraConfig(base_url="http://weknora.test", api_key="sk-test", kb_id="kb-1")
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/knowledge-bases/kb-1/hybrid-search"
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "success": True,
                "data": [
                    {
                        "id": "chunk-1",
                        "content": "〔Q/TEST 123-2024 | 条款 5.1 | 第 2 页 | 技术要求 | 外观检查〕\n外观应无缺陷。",
                        "knowledge_id": "kn-1",
                        "knowledge_title": "P0 | Q/TEST 123-2024 | 测试标准",
                        "score": 0.8,
                    },
                    {
                        "id": "chunk-foreign",
                        "content": "〔Q/TEST 123-2024 | 条款 5.1 | 第 2 页 | 技术要求 | 外观检查〕\n外观应无缺陷。",
                        "knowledge_id": "kn-other-project",
                        "knowledge_title": "Other project",
                        "score": 0.99,
                    },
                    {
                        "id": "chunk-unbound",
                        "content": "〔Q/TEST 123-2024 | 条款 5.1 | 第 2 页 | 技术要求 | 外观检查〕\n外观应无缺陷。",
                        "knowledge_title": "Unknown source",
                        "score": 0.95,
                    }
                ],
                "meta": {"rerank": {"top_score": 0.99, "applied": True}},
            },
        )

    def factory(_cfg):
        return httpx.Client(
            base_url=cfg.base_url,
            transport=httpx.MockTransport(handler),
            headers={"X-API-Key": cfg.api_key},
        )

    monkeypatch.setattr(weknora, "config_from_env", lambda: cfg)
    monkeypatch.setattr(weknora, "_client", factory)
    result = weknora.search(
        "外观要求是什么", chunks, knowledge_ids=["kn-1"], rerank=False
    )
    assert captured["body"]["knowledge_ids"] == ["kn-1"]
    assert result["top_score"] == 0.8
    assert [citation["weknora_knowledge_id"] for citation in result["citations"]] == ["kn-1"]
    citation = result["citations"][0]
    assert citation["clause"] == "5.1"
    assert citation["page"] == 2
    assert citation["standard_no"] == "Q/TEST 123-2024"
    assert citation["quote"] == "外观应无缺陷。"


def test_F9_near_tie_without_exact_text_stays_unmapped():
    chunks = [{"text": text} for text in (
        "外观应无裂纹、气泡、划痕等缺陷。", "外观应无裂纹、气泡、变形等缺陷。"
    )]
    remote = "外观不得存在裂纹、气泡、划痕、变形等缺陷。"
    assert weknora._exact_local_matches(remote, chunks) == ([], True)
    assert weknora.match_local_chunk(remote, chunks) is None


def test_weknora_search_splits_composite_remote_chunk_into_exact_local_citations(monkeypatch):
    _, kb = _synthetic_eval_kb()
    chunks = kb["chunks"]
    cfg = weknora.WeKnoraConfig(base_url="http://weknora.test", api_key="sk-test", kb_id="kb-synthetic")
    by_identity = {(chunk["clause"], chunk["kind"]): chunk for chunk in chunks}
    source_chunks = [by_identity[key] for key in (
        ("5.2", "requirement"), ("5.3", "requirement"), ("5.3", "method")
    )]
    composite = "\n".join(chunk["text"] for chunk in source_chunks)

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"success": True, "data": [{
            "id": "remote-composite",
            "content": composite,
            "knowledge_id": "kn-synthetic",
            "score": 0.8,
        }]})

    monkeypatch.setattr(
        weknora,
        "_client",
        lambda _cfg: httpx.Client(
            base_url=cfg.base_url,
            transport=httpx.MockTransport(handler),
            headers={"X-API-Key": cfg.api_key},
        ),
    )
    result = weknora.search(
        "Q/DEMO 001-2026 的 5.3 阻燃性能要求是什么？",
        chunks,
        knowledge_ids=["kn-synthetic"],
        cfg=cfg,
        rerank=False,
    )

    assert [(item["clause"], item["kind"]) for item in result["citations"]] == [
        ("5.2", "requirement"), ("5.3", "requirement"), ("5.3", "method")
    ]
    assert [item["quote"] for item in result["citations"]] == [chunk["text"] for chunk in source_chunks]
    assert {item["weknora_chunk_id"] for item in result["citations"]} == {"remote-composite"}


def test_F8_identical_text_with_distinct_citations_is_not_mapped_arbitrarily():
    _, kb = _synthetic_eval_kb()
    original = next(chunk for chunk in kb["chunks"] if chunk["clause"] == "5.3" and chunk["kind"] == "requirement")
    duplicate = {**original, "clause": "5.7", "page": 9}

    matches, exact_text_found = weknora._exact_local_matches(original["text"], [original, duplicate])

    assert exact_text_found is True
    assert matches == []
    assert weknora.match_local_chunk(original["text"], [original, duplicate]) is None


def test_F8_overlapping_short_text_is_not_split_into_a_separate_citation():
    longer = {"standard_id": "std-1", "clause": "5.1", "text": "样品存在裂纹时应判定不合格。"}
    shorter = {"standard_id": "std-1", "clause": "5.2", "text": "存在裂纹"}

    matches, exact_text_found = weknora._exact_local_matches(
        longer["text"], [longer, shorter]
    )

    assert exact_text_found is True
    assert matches == [longer]


def test_F8_partial_overlap_does_not_create_two_citations_without_a_boundary():
    left = {"standard_id": "std-1", "clause": "5.1", "text": "abcdef"}
    right = {"standard_id": "std-1", "clause": "5.2", "text": "defghi"}

    matches, exact_text_found = weknora._exact_local_matches(
        "abcdefghi", [left, right]
    )

    assert exact_text_found is True
    assert matches == []


def test_weknora_search_rejects_explicit_empty_scope_before_http(monkeypatch):
    cfg = weknora.WeKnoraConfig(base_url="http://weknora.test", api_key="sk-test", kb_id="kb-1")
    calls = []
    monkeypatch.setattr(weknora, "_client", lambda _cfg: calls.append("client") or pytest.fail("must fail before HTTP"))
    with pytest.raises(weknora.WeKnoraUnavailable, match="知识范围为空"):
        weknora.search("问题", [], knowledge_ids=[], cfg=cfg, rerank=False)
    assert calls == []


def test_answer_weknora_discards_unbound_and_foreign_citations(monkeypatch):
    record = _record()
    chunks = _chunks(record)
    kb = {"standard_id": record["id"], "standard_no": "Q/TEST 123-2024", "standard_name": "测试标准",
          "weknora": {"knowledge_id": "kn-1"}, "chunks": chunks}
    monkeypatch.setattr(weknora, "config_from_env", lambda: weknora.WeKnoraConfig("http://x", "k", "kb"))
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict", lambda: [(record["id"], "kn-1")])
    monkeypatch.setattr(weknora, "assert_knowledge_owner", lambda *_a, **_kw: True)
    monkeypatch.setattr(
        weknora,
        "search",
        lambda *_a, **_kw: {
            "citations": [
                {"standard_no": "Q/TEST 123-2024", "clause": "5.1", "quote": "bad", "score": 0.99},
                {"standard_no": "Q/TEST 123-2024", "clause": "5.1", "quote": "bad", "score": 0.99,
                 "weknora_knowledge_id": "kn-other-project"},
            ],
            "top_score": 0.99,
            "meta": {},
            "kb_id": "kb",
        },
    )
    result = standard_qa.answer_weknora("5.1 的外观要求是什么", [kb])
    assert result["found"] is False
    assert result["citations"] == []


@pytest.mark.parametrize("unmapped_standard_id", ["", "std_not_in_candidate_set"])
def test_answer_weknora_discards_authorized_but_unmapped_remote_content(
    monkeypatch, unmapped_standard_id
):
    record = _record()
    kb = {"standard_id": record["id"], "standard_no": "Q/TEST 123-2024", "standard_name": "测试标准",
          "weknora": {"knowledge_id": "kn-synthetic"}, "chunks": _chunks(record)}
    monkeypatch.setattr(weknora, "config_from_env", lambda: weknora.WeKnoraConfig("http://x", "k", "kb"))
    monkeypatch.setattr(weknora, "assert_knowledge_owner", lambda *_a, **_kw: True)
    monkeypatch.setattr(
        weknora,
        "search",
        lambda *_a, **_kw: {
            "citations": [{
                "standard_id": unmapped_standard_id,
                "standard_no": "",
                "clause": "",
                "quote": "# Summary\\nUnmapped remote summary must not be shown.",
                "weknora_knowledge_id": "kn-synthetic",
                "score": 0.9,
            }],
            "top_score": 0.9,
            "meta": {},
            "kb_id": "kb",
        },
    )
    result = standard_qa.answer_weknora(
        "外观要求是什么", [kb],
        trusted_eval_binding=(record["id"], "kn-synthetic", "Q-DEMO-001-2026.md"),
    )
    assert result["found"] is False
    assert result["citations"] == []
    assert "Unmapped remote summary" not in result["answer"]


@pytest.mark.parametrize("all_bindings", [
    [("std_20260101000000_abcdef", "kn-1"), ("std_other", "kn-1")],
    [("std_20260101000000_abcdef", "kn-1"), ("std_20260101000000_abcdef", "kn-other")],
])
def test_answer_weknora_refuses_non_unique_knowledge_binding_before_rewrite(monkeypatch, all_bindings):
    record = _record()
    chunks = _chunks(record)
    kb = {"standard_id": record["id"], "standard_no": "Q/TEST 123-2024",
          "standard_name": "测试标准", "weknora": {"knowledge_id": "kn-1"}, "chunks": chunks}
    monkeypatch.setattr(weknora, "config_from_env", lambda: weknora.WeKnoraConfig("http://x", "k", "kb"))
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict", lambda: all_bindings)
    monkeypatch.setattr(standard_qa.query_rewrite, "rewrite", lambda *_a, **_kw: pytest.fail("must refuse before rewrite"))
    monkeypatch.setattr(weknora, "search", lambda *_a, **_kw: pytest.fail("must refuse before search"))
    result = standard_qa.answer_weknora("5.1 的外观要求是什么", [kb])
    assert result["found"] is False
    assert "绑定" in result["answer"]


def test_answer_weknora_fails_closed_when_complete_binding_snapshot_is_unavailable(monkeypatch):
    record = _record()
    kb = {"standard_id": record["id"], "standard_no": "Q/TEST 123-2024", "standard_name": "测试标准",
          "weknora": {"knowledge_id": "kn-1"}, "chunks": _chunks(record)}
    monkeypatch.setattr(weknora, "config_from_env", lambda: weknora.WeKnoraConfig("http://x", "k", "kb"))

    def unavailable():
        raise OSError("snapshot unreadable")

    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict", unavailable)
    monkeypatch.setattr(standard_qa.query_rewrite, "rewrite", lambda *_a, **_kw: pytest.fail("must stop before rewrite"))
    monkeypatch.setattr(weknora, "search", lambda *_a, **_kw: pytest.fail("must stop before search"))
    with pytest.raises(weknora.WeKnoraUnavailable, match="无法完整核验"):
        standard_qa.answer_weknora("5.1 的外观要求是什么", [kb])


def test_synthetic_eval_scope_is_explicit_and_does_not_touch_business_snapshot(monkeypatch):
    record = _record()
    kb = {"standard_id": record["id"], "standard_no": "Q/TEST 123-2024", "standard_name": "测试标准",
          "weknora": {"knowledge_id": "kn-synthetic"}, "chunks": _chunks(record)}
    monkeypatch.setattr(weknora, "config_from_env", lambda: weknora.WeKnoraConfig("http://x", "k", "kb"))
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict",
                        lambda: pytest.fail("trusted synthetic evaluation must not inspect business snapshot"))
    captured = {}

    def assert_synthetic_owner(_kid, _sid, **kwargs):
        captured["allow_unowned"] = kwargs["allow_unowned"]
        captured["expected_title"] = kwargs["expected_title"]
        return True

    monkeypatch.setattr(weknora, "assert_knowledge_owner", assert_synthetic_owner)

    def fake_search(_question, _chunks, **kwargs):
        captured["ids"] = kwargs["knowledge_ids"]
        return {"citations": [{"standard_id": record["id"], "standard_no": "Q/TEST 123-2024",
                               "clause": "5.1", "quote": "外观应无缺陷。", "weknora_knowledge_id": "kn-synthetic",
                               "score": 0.8}], "top_score": 0.8, "meta": {}, "kb_id": "kb"}

    monkeypatch.setattr(weknora, "search", fake_search)
    result = standard_qa.answer_weknora(
        "5.1 的外观要求是什么", [kb],
        trusted_eval_binding=(record["id"], "kn-synthetic", "Q-DEMO-001-2026.md"),
    )
    assert captured["ids"] == ["kn-synthetic"]
    assert captured["allow_unowned"] is True
    assert captured["expected_title"] == "Q-DEMO-001-2026.md"
    assert result["found"] is True


def test_unpublish_refuses_to_delete_shared_knowledge_id(monkeypatch):
    deleted = []
    monkeypatch.setattr(weknora, "configured", lambda: True)
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict",
                        lambda: [("std_current", "kn-shared"), ("std_other", "kn-shared")])
    monkeypatch.setattr(weknora, "delete_knowledge", lambda kid: deleted.append(kid))
    with pytest.raises(weknora.WeKnoraError, match="所有权不唯一"):
        standard_store._detach_knowledge("std_current")
    assert deleted == []


def test_unpublish_refuses_when_owner_disappears_between_snapshots(monkeypatch):
    snapshots = iter([
        [("std_current", "kn-1")],
        [],
    ])
    deleted = []
    monkeypatch.setattr(weknora, "configured", lambda: True)
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict", lambda: next(snapshots))
    monkeypatch.setattr(weknora, "assert_knowledge_owner", lambda *_a, **_kw: True)
    monkeypatch.setattr(weknora, "delete_knowledge", lambda kid: deleted.append(kid))
    with pytest.raises(weknora.WeKnoraError, match="所有权不唯一"):
        standard_store._detach_knowledge("std_current")
    assert deleted == []


def test_unpublish_refuses_when_remote_owner_is_unknown(monkeypatch):
    deleted = []
    monkeypatch.setattr(weknora, "configured", lambda: True)
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict",
                        lambda: [("std_current", "kn-1")])
    monkeypatch.setattr(weknora, "assert_knowledge_owner", lambda *_a, **_kw: False)
    monkeypatch.setattr(weknora, "delete_knowledge", lambda kid: deleted.append(kid))
    with pytest.raises(weknora.WeKnoraError, match="远端归属未知"):
        standard_store._detach_knowledge("std_current")
    assert deleted == []


def test_assert_knowledge_owner_requires_exact_remote_metadata(monkeypatch):
    monkeypatch.setattr(weknora, "get_knowledge", lambda *_a, **_kw: {
        "id": "kn-1", "title": "P0 | Q/TEST | demo", "custom_metadata": {"p0_standard_id": "std-1"}
    })
    assert weknora.assert_knowledge_owner("kn-1", "std-1") is True
    with pytest.raises(weknora.WeKnoraError, match="不一致"):
        weknora.assert_knowledge_owner("kn-1", "std-2")
    with pytest.raises(weknora.WeKnoraError, match="标题与当前标准不一致"):
        weknora.assert_knowledge_owner("kn-1", "std-1", expected_title="not the title")


def test_answer_weknora_refuses_remote_owner_mismatch_before_rewrite(monkeypatch):
    record = _record()
    kb = {"standard_id": record["id"], "standard_no": "Q/TEST 123-2024", "standard_name": "测试标准",
          "weknora": {"knowledge_id": "kn-1"}, "chunks": _chunks(record)}
    monkeypatch.setattr(weknora, "config_from_env", lambda: weknora.WeKnoraConfig("http://x", "k", "kb"))
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict", lambda: [(record["id"], "kn-1")])
    monkeypatch.setattr(weknora, "assert_knowledge_owner",
                        lambda *_a, **_kw: (_ for _ in ()).throw(weknora.WeKnoraError("wrong owner")))
    monkeypatch.setattr(standard_qa.query_rewrite, "rewrite", lambda *_a, **_kw: pytest.fail("must stop before rewrite"))
    monkeypatch.setattr(weknora, "search", lambda *_a, **_kw: pytest.fail("must stop before search"))
    result = standard_qa.answer_weknora("5.1 的外观要求是什么", [kb])
    assert result["found"] is False
    assert result["retrieval"]["knowledge_scope"] == "remote_owner_mismatch"


def test_find_publications_uses_exact_standard_id_not_title(monkeypatch):
    items = [
        {"id": "kn-other", "title": "same title", "custom_metadata": {"p0_standard_id": "std_other"}},
        {"id": "kn-current", "title": "different title", "custom_metadata": {"p0_standard_id": "std_current"}},
    ]
    monkeypatch.setattr(weknora, "iter_knowledge", lambda **_kwargs: items)
    assert [item["id"] for item in weknora.find_publications("same title", standard_id="std_current")] == ["kn-current"]


def test_republish_scope_guard_refuses_shared_id_but_allows_own_binding(monkeypatch):
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict",
                        lambda: [("std_current", "kn-1"), ("std_other", "kn-1")])
    with pytest.raises(weknora.WeKnoraError, match="所有权不唯一"):
        standard_store._assert_knowledge_id_unique("std_current", "kn-1")
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict",
                        lambda: [("std_current", "kn-1"), ("std_other", "kn-other")])
    standard_store._assert_knowledge_id_unique("std_current", "kn-1")

    def unreadable():
        raise OSError("bindings unavailable")

    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict", unreadable)
    with pytest.raises(weknora.WeKnoraUnavailable, match="无法完整核验"):
        standard_store._assert_knowledge_id_unique("std_current", "kn-1")


def test_answer_weknora_uses_stable_standard_id_when_standard_numbers_collide(monkeypatch):
    record = _record()
    chunks = _chunks(record)
    other = {**chunks[0], "id": "other:6.2:req", "standard_id": "std_other", "clause": "6.2",
             "text": "另一项目的不同内容。"}
    candidates = [
        {"standard_id": record["id"], "standard_no": "Q/TEST 123-2024", "standard_name": "测试标准",
         "weknora": {"knowledge_id": "kn-1"}, "chunks": chunks},
        {"standard_id": "std_other", "standard_no": "Q/TEST 123-2024", "standard_name": "测试标准",
         "weknora": {"knowledge_id": "kn-other"}, "chunks": [other]},
    ]
    monkeypatch.setattr(weknora, "config_from_env", lambda: weknora.WeKnoraConfig("http://x", "k", "kb"))
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict",
                        lambda: [(record["id"], "kn-1"), ("std_other", "kn-other")])
    monkeypatch.setattr(weknora, "assert_knowledge_owner", lambda *_a, **_kw: True)
    captured = {}

    def fake_search(_question, _pool, **kwargs):
        captured["knowledge_ids"] = kwargs["knowledge_ids"]
        return {"citations": [
                    {"standard_id": record["id"], "standard_no": "Q/TEST 123-2024",
                     "clause": "5.1", "quote": "跨标准错绑文本。",
                     "weknora_knowledge_id": "kn-other", "score": 0.99},
                    {"standard_id": record["id"], "standard_no": "Q/TEST 123-2024",
                     "clause": "5.1", "quote": "外观应无缺陷。",
                     "weknora_knowledge_id": "kn-1", "score": 0.8}],
                "top_score": 0.8, "meta": {}, "kb_id": "kb"}

    monkeypatch.setattr(weknora, "search", fake_search)
    result = standard_qa.answer_weknora("外观要求是什么", candidates)
    assert captured["knowledge_ids"] == ["kn-1", "kn-other"]
    assert result["found"] is True
    assert [citation["quote"] for citation in result["citations"]] == ["外观应无缺陷。"]


def test_weknora_search_fails_closed_when_rerank_has_document_scope(monkeypatch):
    cfg = weknora.WeKnoraConfig(base_url="http://weknora.test", api_key="sk-test", kb_id="kb-1")
    calls = []

    def factory(_cfg):
        return httpx.Client(
            base_url=cfg.base_url,
            transport=httpx.MockTransport(lambda request: calls.append(request)),
            headers={"X-API-Key": cfg.api_key},
        )

    monkeypatch.setattr(weknora, "_client", factory)
    with pytest.raises(weknora.WeKnoraUnavailable, match="rerank 与 knowledge_ids 同时使用"):
        weknora.search("问题", [], knowledge_ids=["kn-1"], cfg=cfg, rerank=True)
    assert calls == []


def test_weknora_search_rejects_more_than_20_knowledge_ids(monkeypatch):
    cfg = weknora.WeKnoraConfig(base_url="http://weknora.test", api_key="sk-test", kb_id="kb-1")
    calls = []

    def factory(_cfg):
        return httpx.Client(
            base_url=cfg.base_url,
            transport=httpx.MockTransport(lambda request: calls.append(request)),
            headers={"X-API-Key": cfg.api_key},
        )

    monkeypatch.setattr(weknora, "_client", factory)
    ids = [f"kn-{index}" for index in range(21)]
    with pytest.raises(weknora.WeKnoraUnavailable, match="最多限定 20 条知识"):
        weknora.search("问题", [], knowledge_ids=ids, cfg=cfg, rerank=False)
    assert calls == []


def test_answer_weknora_refuses_unknown_clause(monkeypatch):
    record = _record()
    chunks = _chunks(record)
    kbs = [{"standard_no": "Q/TEST 123-2024", "standard_name": "测试标准", "chunks": chunks}]
    monkeypatch.setattr(weknora, "config_from_env", lambda: weknora.WeKnoraConfig("http://x", "k", "kb"))
    result = standard_qa.answer_weknora("5.9 是什么要求", kbs)
    assert result["found"] is False
    assert "5.9" in result["answer"]


def test_domain_guard_rejects_unrelated_questions(monkeypatch):
    record = _record()
    chunks = _chunks(record)
    kbs = [{"standard_no": "Q/TEST 123-2024", "standard_name": "测试标准", "chunks": chunks}]
    monkeypatch.setattr(weknora, "config_from_env", lambda: weknora.WeKnoraConfig("http://x", "k", "kb"))
    assert standard_qa.answer_weknora("今天天气怎么样", kbs)["found"] is False
    assert standard_qa.answer_weknora("ISO 9001 的采购要求是什么", kbs)["found"] is False
    assert standard_qa._domain_match("外观要求是什么", chunks) is True
    assert standard_qa._domain_match("今天天气怎么样", chunks) is False


def test_clause_only_question_skips_domain_guard(monkeypatch):
    record = _record()
    chunks = _chunks(record)
    kbs = [{"standard_id": record["id"], "standard_no": "Q/TEST 123-2024", "standard_name": "测试标准",
            "weknora": {"knowledge_id": "k1"}, "chunks": chunks}]
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict", lambda: [(record["id"], "k1")])
    monkeypatch.setattr(weknora, "assert_knowledge_owner", lambda *_a, **_kw: True)
    monkeypatch.setattr(weknora, "config_from_env", lambda: weknora.WeKnoraConfig("http://x", "k", "kb"))
    monkeypatch.setattr(
        weknora,
        "search",
        lambda *args, **kwargs: {
            "citations": [
                {
                    "standard_id": record["id"],
                    "standard_no": "Q/TEST 123-2024",
                    "standard_name": "测试标准",
                    "clause": "5.1",
                    "item_name": "外观检查",
                    "page": 2,
                    "kind": "requirement",
                    "kind_label": "技术要求/判定要求",
                    "quote": "外观应无缺陷。",
                    "weknora_chunk_id": "c1",
                    "weknora_knowledge_id": "k1",
                    "score": 0.8,
                    "source": "weknora",
                }
            ],
            "top_score": 0.8,
            "meta": {},
            "kb_id": "kb",
        },
    )
    result = standard_qa.answer_weknora("5.1", kbs)
    assert result["found"] is True
    assert result["citations"][0]["clause"] == "5.1"


@pytest.mark.parametrize("binding", [None, {}, {"knowledge_id": " "}, {"knowledge_id": 42}])
@pytest.mark.parametrize("rerank", [False, True])
def test_answer_weknora_refuses_missing_or_malformed_binding_before_rewrite_or_search(
    monkeypatch, binding, rerank
):
    record = _record()
    chunks = _chunks(record)
    kb = {"standard_id": record["id"], "standard_no": "Q/TEST 123-2024", "standard_name": "测试标准", "chunks": chunks}
    if binding is not None:
        kb["weknora"] = binding
    monkeypatch.setattr(weknora, "config_from_env", lambda: weknora.WeKnoraConfig("http://x", "k", "kb"))
    monkeypatch.setattr(standard_qa.query_rewrite, "rewrite", lambda *_a, **_kw: pytest.fail("must refuse before rewrite"))
    monkeypatch.setattr(weknora, "search", lambda *_a, **_kw: pytest.fail("must refuse before search"))
    result = standard_qa.answer_weknora("5.1 的外观要求是什么", [kb], rerank=rerank)
    assert result["found"] is False
    assert "绑定" in result["answer"]


def test_ask_chain_fails_closed_when_rerank_has_required_document_scope(monkeypatch):
    record = _record()
    chunks = _chunks(record)
    kbs = [{"standard_id": record["id"], "standard_no": "Q/TEST 123-2024", "standard_name": "测试标准",
            "weknora": {"knowledge_id": "kn-1"}, "chunks": chunks}]
    cfg = weknora.WeKnoraConfig(base_url="http://weknora.test", api_key="sk-test", kb_id="kb-1")
    captured = {}

    monkeypatch.setattr(weknora, "config_from_env", lambda: cfg)
    monkeypatch.setattr(standard_store, "published_knowledge_bindings_strict", lambda: [(record["id"], "kn-1")])
    monkeypatch.setattr(weknora, "assert_knowledge_owner", lambda *_a, **_kw: True)
    monkeypatch.setattr(standard_qa.query_rewrite, "rewrite", lambda *_a, **_kw: pytest.fail("must fail before rewrite"))
    monkeypatch.setattr(weknora, "search", lambda *_a, **_kw: pytest.fail("must fail before HTTP"))
    with pytest.raises(weknora.WeKnoraUnavailable, match="rerank 与 knowledge_ids 同时使用"):
        standard_qa.answer_weknora("5.1 外观要求", kbs, rerank=True)


@pytest.mark.parametrize(
    ("case_id", "expected"),
    [
        ("q09", ("5.3", "requirement", "阻燃性能", 2)),
        ("q11", ("5.5", "requirement", "雾化性能", 2)),
        ("q14", ("5.3", "method", "阻燃性能", 3)),
    ],
)
def test_F2_confident_local_hint_tracks_synthetic_paraphrase_kind_and_page(case_id, expected):
    dataset, kb = _synthetic_eval_kb()
    question = next(case["question"] for case in dataset["cases"] if case["id"] == case_id)
    hint = standard_qa._confident_local_hint(question, kb["chunks"])
    assert hint is not None
    assert (hint["clause"], hint["kind"], hint["item_name"], hint["page"]) == expected


def test_F2_weak_or_ambiguous_local_evidence_does_not_hint():
    dataset, kb = _synthetic_eval_kb()
    cases = {case["id"]: case["question"] for case in dataset["cases"]}
    assert standard_qa._confident_local_hint(cases["q08"], kb["chunks"]) is None
    question = cases["q09"]
    duplicate = dict(next(chunk for chunk in kb["chunks"] if chunk["clause"] == "5.3" and chunk["kind"] == "requirement"))
    duplicate.update(clause="5.7", standard_no="Q/DEMO 002-2026", standard_id="std_demo02")
    assert standard_qa._confident_local_hint(question, kb["chunks"] + [duplicate]) is None


def test_F1_explicit_clause_is_never_replaced_by_local_hint():
    _, kb = _synthetic_eval_kb()
    assert standard_qa._confident_local_hint("5.3 水平燃烧速度限值是多少？", kb["chunks"]) is None


def test_F3_multiple_standard_scope_does_not_choose_arbitrary_local_hint():
    _, kb = _synthetic_eval_kb()
    other = dict(kb["chunks"][0])
    other.update(standard_id="std_other", standard_no="Q/OTHER 001-2026")
    assert standard_qa._confident_local_hint("水平燃烧速度限值是多少？", kb["chunks"] + [other]) is None


@pytest.mark.parametrize("missing_field", ["item_name", "page"])
def test_F4_incomplete_local_citation_metadata_does_not_hint(missing_field):
    dataset, kb = _synthetic_eval_kb()
    question = next(case["question"] for case in dataset["cases"] if case["id"] == "q09")
    incomplete = [
        {key: value for key, value in chunk.items() if key != missing_field}
        for chunk in kb["chunks"]
    ]
    assert standard_qa._confident_local_hint(question, incomplete) is None


def test_F5_high_confidence_hint_expands_query_and_keeps_only_exact_local_citation(monkeypatch):
    dataset, kb = _synthetic_eval_kb()
    question = next(case["question"] for case in dataset["cases"] if case["id"] == "q09")
    target = next(chunk for chunk in kb["chunks"] if chunk["clause"] == "5.3" and chunk["kind"] == "requirement")
    wrong = next(chunk for chunk in kb["chunks"] if chunk["clause"] == "5.2" and chunk["kind"] == "requirement")
    captured = {}

    def fake_search(query, _pool, *, knowledge_ids, top_k, **_kwargs):
        captured.update(query=query, knowledge_ids=knowledge_ids, top_k=top_k)
        return {
            "citations": [
                {**wrong, "weknora_knowledge_id": "kn-synthetic", "score": 0.95},
                {**target, "weknora_knowledge_id": "kn-synthetic", "score": 0.52},
            ],
            "top_score": 0.95,
            "meta": {},
            "kb_id": "kb-synthetic",
        }

    _setup_synthetic_weknora_answer(monkeypatch, kb, fake_search)
    result = standard_qa.answer_weknora(question, [kb])
    assert captured["knowledge_ids"] == ["kn-synthetic"]
    assert "5.3 阻燃性能 技术要求" in captured["query"]
    assert target["text"] not in captured["query"]
    assert captured["top_k"] == 12
    assert result["found"] is True
    assert [(c["clause"], c["kind"], c["page"]) for c in result["citations"]] == [("5.3", "requirement", 2)]
    assert result["retrieval"]["top_score"] == 0.52


def test_F5_missing_confident_local_citation_refuses_wrong_remote_result(monkeypatch):
    dataset, kb = _synthetic_eval_kb()
    question = next(case["question"] for case in dataset["cases"] if case["id"] == "q14")
    wrong = next(chunk for chunk in kb["chunks"] if chunk["clause"] == "5.3" and chunk["kind"] == "requirement")

    def fake_search(*_args, **_kwargs):
        return {
            "citations": [{**wrong, "weknora_knowledge_id": "kn-synthetic", "score": 0.99}],
            "top_score": 0.99,
            "meta": {},
            "kb_id": "kb-synthetic",
        }

    _setup_synthetic_weknora_answer(monkeypatch, kb, fake_search)
    result = standard_qa.answer_weknora(question, [kb])
    assert result["found"] is False
    assert result["citations"] == []
    assert result["retrieval"]["local_citation_hint"] == {
        "clause": "5.3", "kind": "method", "item_name": "阻燃性能"
    }


@pytest.mark.parametrize(
    ("case_id", "expected_clause", "expected_kind"),
    [
        ("q03", "5.3", "requirement"),
        ("q09", "5.3", "requirement"),
        ("q14", "5.3", "method"),
    ],
)
def test_F8_composite_remote_chunk_maps_against_full_candidate_standard_before_filtering(
    monkeypatch, case_id, expected_clause, expected_kind
):
    dataset, kb = _synthetic_eval_kb()
    chunks = kb["chunks"]
    by_identity = {(chunk["clause"], chunk["kind"]): chunk for chunk in chunks}
    source_chunks = [by_identity[key] for key in (
        ("5.2", "requirement"), ("5.3", "requirement"), ("5.3", "method")
    )]
    composite = "\n".join(chunk["text"] for chunk in source_chunks)
    question = next(case["question"] for case in dataset["cases"] if case["id"] == case_id)
    captured = {}

    def fake_search(query, local_chunks, *, knowledge_ids, **_kwargs):
        captured.update(
            query=query,
            mapping_chunk_count=len(local_chunks),
            mapping_clauses={chunk["clause"] for chunk in local_chunks},
            knowledge_ids=knowledge_ids,
        )
        matches, _exact = weknora._exact_local_matches(composite, local_chunks)
        citations = [
            weknora._citation_from_local_chunk(
                {"id": "remote-composite", "knowledge_id": "kn-synthetic", "score": 0.8},
                chunk,
            )
            for chunk in matches
        ]
        return {"citations": citations, "top_score": 0.8, "meta": {}, "kb_id": "kb-synthetic"}

    _setup_synthetic_weknora_answer(monkeypatch, kb, fake_search)
    result = standard_qa.answer_weknora(question, [kb])

    assert captured["mapping_chunk_count"] == len(chunks)
    assert captured["mapping_clauses"] == {chunk["clause"] for chunk in chunks}
    assert captured["knowledge_ids"] == ["kn-synthetic"]
    assert result["found"] is True
    assert all(item["clause"] == expected_clause for item in result["citations"])
    assert any(item["kind"] == expected_kind for item in result["citations"])


# F10: a composite hit can contain an entire standard. When multiple
# independent question terms point to only one paragraph, don't quote neighbours.
@pytest.mark.parametrize("case_id,clause", [("q08", "5.2"), ("q10", "5.4")])
@pytest.mark.parametrize("scenario", ["complete", "missing", "low", "foreign"])
def test_F10_only_supported_paragraph_answers_without_changing_query(monkeypatch, case_id, clause, scenario):
    dataset, kb = _synthetic_eval_kb()
    question = next(c["question"] for c in dataset["cases"] if c["id"] == case_id)
    assert standard_qa._confident_local_hint(question, kb["chunks"]) is None
    seen = []

    def search(query, chunks, *, knowledge_ids, **kwargs):
        seen.append((query, knowledge_ids))
        citations = []
        for chunk in reversed(chunks):
            target = chunk["clause"] == clause and chunk["kind"] == "requirement"
            if target and scenario == "missing":
                continue
            remote = {
                "id": "composite",
                "knowledge_id": "wrong" if target and scenario == "foreign" else "kn-synthetic",
                "score": (0.1 if scenario == "low" else 0.78) if target else 0.99,
            }
            citations.append(weknora._citation_from_local_chunk(remote, chunk))
        return {"citations": citations, "kb_id": "kb-synthetic", "top_score": 0.99}

    _setup_synthetic_weknora_answer(monkeypatch, kb, search)
    result = standard_qa.answer_weknora(question, [kb], min_score=0.35)
    assert seen == [(question, ["kn-synthetic"])]
    if scenario == "complete":
        assert [(c["clause"], c["kind"]) for c in result["citations"]] == [(clause, "requirement")]
        assert result["retrieval"]["top_score"] == 0.78
    else:
        assert not result["found"] and not result["citations"]


# F11: a weak overlap, method/requirement conflict, incomplete metadata,
# explicit clause or competing item must not guess the intended paragraph.
def test_F11_paragraph_filter_avoids_ambiguous_evidence():
    _, kb = _synthetic_eval_kb()
    pool = kb["chunks"]
    select = standard_qa._unique_paragraph_target
    question = "汽油浸泡后不能出现什么？"
    t = next(c for c in pool if c["clause"] == "5.4" and c["kind"] == "requirement")
    assert select(question, pool) == t
    assert select("5.2 " + question, pool) is None
    assert select("汽油浸泡试验方法", pool) is None
    assert select("浸泡多久？", pool) is None
    assert select("汽油浸泡和密封性能", pool) is None
    assert select(question, [dict(t, page=None)]) is None
    assert select(question, [t, dict(t, clause="5.7")]) is None
    assert select(question, [t, dict(t, standard_id="another", text="别的内容")]) is None
    assert select("汽油中", [t]) is None


# F12: competing Latin or numeric projects must survive narrowing, even if
# the second project name appears only in metadata.
@pytest.mark.parametrize("name", ["ABS", "1200"])
def test_F12_mixed_project_question_retains_both_citations(monkeypatch, name):
    _, kb = _synthetic_eval_kb()
    target = next(c for c in kb["chunks"] if c["clause"] == "5.4" and c["kind"] == "requirement")
    other = dict(target, clause="5.7", id="other", item_name=name, text="部件应当满足耐久性测试")
    kb["chunks"].append(other)
    question = f"汽油浸泡和 {name} 分别有什么要求？"
    assert standard_qa._confident_local_hint(question, kb["chunks"]) is None

    def search(query, chunks, **kwargs):
        remote = {"id": "composite", "knowledge_id": "kn-synthetic", "score": 0.88}
        citations = [weknora._citation_from_local_chunk(remote, c) for c in (target, other)]
        return {"citations": citations, "kb_id": "kb-synthetic", "top_score": 0.88}

    _setup_synthetic_weknora_answer(monkeypatch, kb, search)
    result = standard_qa.answer_weknora(question, [kb])
    assert {c["clause"] for c in result["citations"]} == {"5.4", "5.7"}
