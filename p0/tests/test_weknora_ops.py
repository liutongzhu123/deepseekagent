import json
from pathlib import Path

import httpx
import pytest

from app import weknora
from app import standard_qa


def _record():
    return {
        "id": "std_20260101000000_abcdef",
        "revision": 3,
        "meta": {"standard_no": "Q/TEST 123-2024", "name": "测试标准", "project": "P1"},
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


def _install(monkeypatch, handler):
    cfg = weknora.WeKnoraConfig(base_url="http://weknora.test", api_key="sk-test", kb_id="kb-1")

    def factory(_cfg):
        return httpx.Client(
            base_url=cfg.base_url,
            transport=httpx.MockTransport(handler),
            headers={"X-API-Key": cfg.api_key},
        )

    monkeypatch.setattr(weknora, "config_from_env", lambda: cfg)
    monkeypatch.setattr(weknora, "_client", factory)
    monkeypatch.setattr(weknora, "INDEX_WAIT_SECONDS", 0.1)
    return cfg


def test_publish_reuses_existing_title_and_sets_metadata(monkeypatch):
    calls = {"post": 0, "manual_put": 0, "metadata_put": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/knowledge-bases/kb-1/knowledge":
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "data": [
                        {
                            "id": "kn-1",
                            "title": "P0 | Q/TEST 123-2024 | 测试标准",
                            "custom_metadata": {"p0_standard_id": "std_20260101000000_abcdef"},
                            "parse_status": "completed",
                            "updated_at": "2026-01-01T00:00:00Z",
                        }
                    ],
                    "total": 1,
                    "page": 1,
                    "page_size": 100,
                },
            )
        if path == "/api/v1/knowledge/manual/kn-1":
            calls["manual_put"] += 1
            assert json.loads(request.content)["status"] == "publish"
            return httpx.Response(200, json={"success": True, "data": {"id": "kn-1"}})
        if path == "/api/v1/knowledge/kn-1" and request.method == "GET":
            return httpx.Response(200, json={"success": True, "data": {
                "id": "kn-1", "title": "P0 | Q/TEST 123-2024 | 测试标准",
                "parse_status": "completed", "knowledge_base_id": "kb-1",
                "custom_metadata": {"p0_standard_id": "std_20260101000000_abcdef"},
            }})
        if path == "/api/v1/knowledge/kn-1" and request.method == "PUT":
            calls["metadata_put"] += 1
            payload = json.loads(request.content)
            assert payload["custom_metadata"]["p0_standard_id"] == "std_20260101000000_abcdef"
            assert payload["custom_metadata"]["p0_revision"] == 3
            return httpx.Response(200, json={"success": True, "data": {"id": "kn-1"}})
        if path.endswith("/knowledge/manual"):
            calls["post"] += 1
            return httpx.Response(200, json={"success": True, "data": {"id": "kn-new"}})
        raise AssertionError(request.method + " " + path)

    _install(monkeypatch, handler)
    record = _record()
    result = weknora.publish_standard(
        record, _chunks(record), validate_reuse=lambda _kid: None,
        validate_created=lambda _kid: None,
    )
    assert result["knowledge_id"] == "kn-1"
    assert result["updated"] is True
    assert result["deduped"] is True
    assert result["metadata_updated"] is True
    assert calls == {"post": 0, "manual_put": 1, "metadata_put": 1}


def test_publish_validates_the_final_remote_candidate_before_put(monkeypatch):
    record = _record()
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/v1/knowledge-bases/kb-1/knowledge":
            return httpx.Response(200, json={"success": True, "data": [{
                "id": "kn-shared", "title": "P0 | Q/TEST 123-2024 | 测试标准",
                "custom_metadata": {"p0_standard_id": record["id"]},
                "parse_status": "completed",
            }], "total": 1, "page": 1, "page_size": 100})
        if request.method == "PUT":
            calls.append(request.url.path)
            return httpx.Response(200, json={"success": True, "data": {"id": "kn-shared"}})
        raise AssertionError(request.method + " " + request.url.path)

    _install(monkeypatch, handler)

    def reject_reuse(knowledge_id):
        assert knowledge_id == "kn-shared"
        raise weknora.WeKnoraError("shared owner")

    with pytest.raises(weknora.WeKnoraError, match="shared owner"):
        weknora.publish_standard(
            record, _chunks(record), validate_reuse=reject_reuse,
            validate_created=lambda _kid: None,
        )
    assert calls == []


def test_publish_rejects_put_response_with_different_knowledge_id(monkeypatch):
    record = _record()
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/knowledge/manual/kn-owned":
            seen.append("document_put")
            return httpx.Response(200, json={"success": True, "data": {"id": "kn-foreign"}})
        if path == "/api/v1/knowledge/kn-owned" and request.method == "GET":
            return httpx.Response(200, json={"success": True, "data": {
                "id": "kn-owned", "title": "P0 | Q/TEST 123-2024 | 测试标准",
                "parse_status": "completed", "knowledge_base_id": "kb-1",
                "custom_metadata": {"p0_standard_id": record["id"]},
            }})
        if path == "/api/v1/knowledge/kn-foreign":
            pytest.fail("must not read or mutate the foreign response ID")
        if request.method == "PUT":
            seen.append("metadata_put")
        raise AssertionError(request.method + " " + path)

    cfg = _install(monkeypatch, handler)
    record["weknora"] = {"knowledge_id": "kn-owned"}
    with pytest.raises(weknora.WeKnoraError, match="响应 ID 与请求 ID 不一致"):
        weknora.publish_standard(
            record, _chunks(record), cfg,
            validate_reuse=lambda _kid: None,
            validate_created=lambda _kid: None,
        )
    assert seen == ["document_put"]


def test_publish_does_not_put_a_stale_id_after_owner_read_returns_404(monkeypatch):
    record = _record()
    record["weknora"] = {"knowledge_id": "kn-stale"}
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        calls.append((request.method, path))
        if path == "/api/v1/knowledge/kn-stale":
            return httpx.Response(404, json={"success": False, "error": "not found"})
        if path == "/api/v1/knowledge-bases/kb-1/knowledge/manual":
            return httpx.Response(200, json={"success": True, "data": {"id": "kn-new"}})
        if path == "/api/v1/knowledge/kn-new" and request.method == "GET":
            metadata = {"p0_standard_id": record["id"]} if any(
                method == "PUT" and route == path for method, route in calls
            ) else {}
            return httpx.Response(200, json={"success": True, "data": {
                "id": "kn-new", "title": "P0 | Q/TEST 123-2024 | 测试标准",
                "parse_status": "completed", "knowledge_base_id": "kb-1",
                "custom_metadata": metadata,
            }})
        if path == "/api/v1/knowledge/kn-new" and request.method == "PUT":
            return httpx.Response(200, json={"success": True, "data": {"id": "kn-new"}})
        if path == "/api/v1/knowledge/manual/kn-stale":
            pytest.fail("stale remote ID must not receive a PUT")
        raise AssertionError(request.method + " " + path)

    _install(monkeypatch, handler)
    result = weknora.publish_standard(
        record, _chunks(record),
        validate_reuse=lambda _kid: None,
        validate_created=lambda _kid: None,
    )
    assert result["knowledge_id"] == "kn-new"
    assert ("PUT", "/api/v1/knowledge/manual/kn-stale") not in calls


def test_publish_requires_owner_metadata_to_read_back_after_successful_put(monkeypatch):
    record = _record()
    record["weknora"] = {"knowledge_id": "kn-owned"}
    gets = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/knowledge/kn-owned" and request.method == "GET":
            gets["count"] += 1
            return httpx.Response(200, json={"success": True, "data": {
                "id": "kn-owned", "title": "P0 | Q/TEST 123-2024 | 测试标准",
                "parse_status": "completed", "knowledge_base_id": "kb-1",
                "custom_metadata": ({"p0_standard_id": record["id"]} if gets["count"] == 1 else {}),
            }})
        if path == "/api/v1/knowledge/manual/kn-owned":
            return httpx.Response(200, json={"success": True, "data": {"id": "kn-owned"}})
        if path == "/api/v1/knowledge/kn-owned" and request.method == "PUT":
            return httpx.Response(200, json={"success": True, "data": {"id": "kn-owned"}})
        raise AssertionError(request.method + " " + path)

    _install(monkeypatch, handler)
    with pytest.raises(weknora.WeKnoraError, match="未在 P0 登记发布") as error:
        weknora.publish_standard(
            record, _chunks(record),
            validate_reuse=lambda _kid: None,
            validate_created=lambda _kid: None,
        )
    assert isinstance(error.value.__cause__, weknora.WeKnoraError)
    assert "缺少 p0_standard_id" in str(error.value.__cause__)


def test_publish_creates_when_no_existing_title(monkeypatch):
    calls = {"post": 0}
    calls["metadata_put"] = False

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/v1/knowledge-bases/kb-1/knowledge":
            return httpx.Response(200, json={"success": True, "data": [], "total": 0, "page": 1, "page_size": 100})
        if path == "/api/v1/knowledge-bases/kb-1/knowledge/manual":
            calls["post"] += 1
            return httpx.Response(200, json={"success": True, "data": {"id": "kn-new"}})
        if path == "/api/v1/knowledge/kn-new" and request.method == "GET":
            return httpx.Response(200, json={"success": True, "data": {
                "id": "kn-new", "title": "P0 | Q/TEST 123-2024 | 测试标准",
                "parse_status": "completed", "knowledge_base_id": "kb-1",
                "custom_metadata": ({"p0_standard_id": record_id["id"]} if calls["metadata_put"] else {}),
            }})
        if path == "/api/v1/knowledge/kn-new" and request.method == "PUT":
            calls["metadata_put"] = True
            return httpx.Response(200, json={"success": True, "data": {"id": "kn-new"}})
        raise AssertionError(request.method + " " + path)

    _install(monkeypatch, handler)
    record = _record()
    record_id = record
    result = weknora.publish_standard(
        record, _chunks(record), validate_reuse=lambda _kid: None,
        validate_created=lambda _kid: None,
    )
    assert result["knowledge_id"] == "kn-new"
    assert result["deduped"] is False
    assert calls["post"] == 1
    assert calls["metadata_put"] is True


def test_ops_cleanup_plan_and_apply(monkeypatch):
    from scripts import weknora_ops

    status = {
        "kb": {"id": "kb-1", "name": "KB", "summary_model_id": "", "embedding_model_id": ""},
        "knowledge": {
            "total": 3,
            "by_parse_status": {"completed": 2, "failed": 1},
            "duplicates": {
                "P0 | Q/TEST | 测试标准": [
                    {"id": "kn-new", "parse_status": "completed", "updated_at": "2026-01-02"},
                    {"id": "kn-old", "parse_status": "completed", "updated_at": "2026-01-01"},
                ],
                "P0 | Q/TEST | 索引中标准": [
                    {"id": "active-completed", "parse_status": "completed", "updated_at": "2026-01-02"},
                    {"id": "active-processing", "parse_status": "processing", "updated_at": "2026-01-03"},
                    {"id": "active-finalizing", "parse_status": "finalizing", "updated_at": "2026-01-04"},
                    {"id": "active-deleting", "parse_status": "deleting", "updated_at": "2026-01-05"},
                    {"id": "unknown-status", "updated_at": "2026-01-06"},
                    {"id": "failed-in-invalid-group", "parse_status": "failed", "updated_at": "2026-01-07"},
                ],
                "P0 | Q/TEST | 全部失败且当前引用": [
                    {"id": "failed-old", "parse_status": "failed", "updated_at": "2026-01-02"},
                    {"id": "failed-current", "parse_status": "failed", "updated_at": "2026-01-03"},
                ],
                "其他资料": [
                    {"id": "unrelated-new", "parse_status": "completed", "updated_at": "2026-01-02"},
                    {"id": "unrelated-old", "parse_status": "completed", "updated_at": "2026-01-01"},
                ],
            },
            "failed": [
                {"id": "kn-failed", "title": "P0 | broken", "parse_status": "failed"},
                {"id": "failed-in-invalid-group", "title": "P0 | Q/TEST | 索引中标准", "parse_status": "failed"},
                {"id": "kn-unrelated", "title": "其他资料", "parse_status": "failed"},
            ],
            "pending": [],
        },
        "warnings": [],
    }
    cfg = weknora.WeKnoraConfig("http://weknora.test", "runtime-key", "kb-1")
    deleted = []
    monkeypatch.setattr(weknora_ops, "collect_status", lambda _cfg=None: status)
    protected_reads = iter([
        ["kn-old", "failed-current"],
        ["kn-old", "failed-current"],
        ["kn-old", "failed-current"],
        ["kn-old", "failed-current"],
        ["kn-old", "failed-current"],
    ])
    monkeypatch.setattr(
        weknora_ops.standard_store,
        "published_knowledge_ids_strict",
        lambda: next(protected_reads),
    )
    monkeypatch.setattr(
        weknora_ops.weknora,
        "delete_knowledge",
        lambda knowledge_id, actual_cfg=None: deleted.append((knowledge_id, actual_cfg)) or {"ok": True},
    )
    remote_records = {
        "kn-failed": {"id": "kn-failed", "title": "P0 | broken", "parse_status": "failed", "knowledge_base_id": "kb-1"},
        "failed-old": {"id": "failed-old", "title": "P0 | Q/TEST | 全部失败且当前引用", "parse_status": "failed", "knowledge_base_id": "kb-1"},
    }
    monkeypatch.setattr(weknora_ops.weknora, "get_knowledge", lambda knowledge_id, _cfg=None: remote_records[knowledge_id])
    plan = weknora_ops.cleanup(apply=False, delete_failed=True, cfg=cfg)
    assert {item["id"] for item in plan["plan"]} == {"kn-failed", "failed-old"}
    assert not {item["id"] for item in plan["plan"]} & {
        "kn-unrelated", "unrelated-new", "unrelated-old", "active-processing",
        "active-finalizing", "active-deleting", "unknown-status", "failed-current",
        "failed-in-invalid-group",
    }
    assert {item.get("title") for item in plan["skipped"]} == {"P0 | Q/TEST | 索引中标准"}
    assert plan["deleted"] == []
    applied = weknora_ops.cleanup(apply=True, delete_failed=True, cfg=cfg)
    assert {item["id"] for item in applied["deleted"]} == {"kn-failed", "failed-old"}
    assert {actual_cfg.api_key for _, actual_cfg in deleted} == {"runtime-key"}


def test_cleanup_rechecks_references_before_delete(monkeypatch):
    from scripts import weknora_ops

    cfg = weknora.WeKnoraConfig("http://weknora.test", "runtime-key", "kb-1")
    status = {
        "knowledge": {
            "duplicates": {},
            "failed": [{"id": "became-current", "title": "P0 | broken", "parse_status": "failed"}],
        }
    }
    protection_reads = iter([[], ["became-current"]])
    deleted = []
    monkeypatch.setattr(weknora_ops, "collect_status", lambda _cfg=None: status)
    monkeypatch.setattr(weknora_ops.standard_store, "published_knowledge_ids_strict", lambda: next(protection_reads))
    monkeypatch.setattr(weknora_ops.weknora, "get_knowledge", lambda knowledge_id, _cfg=None: {
        "id": knowledge_id, "title": "P0 | broken", "parse_status": "failed", "knowledge_base_id": "kb-1"
    })
    monkeypatch.setattr(weknora_ops.weknora, "delete_knowledge", lambda *a, **k: deleted.append(a))

    result = weknora_ops.cleanup(apply=True, delete_failed=True, cfg=cfg)
    assert result["deleted"] == []
    assert result["skipped"] == [{"id": "became-current", "reason": "currently referenced by a published P0 standard"}]
    assert deleted == []


def test_cleanup_stops_if_reference_reread_fails(monkeypatch):
    from scripts import weknora_ops

    cfg = weknora.WeKnoraConfig("http://weknora.test", "runtime-key", "kb-1")
    status = {
        "knowledge": {
            "duplicates": {},
            "failed": [{"id": "kn-1", "title": "P0 | broken", "parse_status": "failed"}],
        }
    }
    reads = iter([[], OSError("store unavailable")])
    deleted = []

    def read_refs():
        value = next(reads)
        if isinstance(value, Exception):
            raise value
        return value

    monkeypatch.setattr(weknora_ops, "collect_status", lambda _cfg=None: status)
    monkeypatch.setattr(weknora_ops.standard_store, "published_knowledge_ids_strict", read_refs)
    monkeypatch.setattr(weknora_ops.weknora, "get_knowledge", lambda *_args, **_kwargs: pytest.fail("must stop before remote read"))
    monkeypatch.setattr(weknora_ops.weknora, "delete_knowledge", lambda *a, **k: deleted.append(a))

    result = weknora_ops.cleanup(apply=True, delete_failed=True, cfg=cfg)
    assert result["deleted"] == []
    assert result["errors"] == [{"id": "kn-1", "error": "无法重新读取 P0 引用，已停止清理"}]
    assert deleted == []


@pytest.mark.parametrize(
    ("live_title", "live_status"),
    [
        ("P0 | broken", "processing"),
        ("P0 | broken", "completed"),
        ("renamed outside P0", "failed"),
    ],
)
def test_cleanup_skips_changed_remote_record(monkeypatch, live_title, live_status):
    from scripts import weknora_ops

    cfg = weknora.WeKnoraConfig("http://weknora.test", "runtime-key", "kb-1")
    status = {
        "knowledge": {
            "duplicates": {},
            "failed": [{"id": "kn-1", "title": "P0 | broken", "parse_status": "failed"}],
        }
    }
    deleted = []
    monkeypatch.setattr(weknora_ops, "collect_status", lambda _cfg=None: status)
    monkeypatch.setattr(weknora_ops.standard_store, "published_knowledge_ids_strict", lambda: [])
    monkeypatch.setattr(
        weknora_ops.weknora,
        "get_knowledge",
        lambda _knowledge_id, _cfg=None: {"id": "kn-1", "title": live_title, "parse_status": live_status, "knowledge_base_id": "kb-1"},
    )
    monkeypatch.setattr(weknora_ops.weknora, "delete_knowledge", lambda *a, **k: deleted.append(a))

    result = weknora_ops.cleanup(apply=True, delete_failed=True, cfg=cfg)
    assert result["deleted"] == []
    assert result["skipped"] == [{"id": "kn-1", "reason": "remote title or parse status changed after planning"}]
    assert deleted == []


def test_cleanup_stops_if_remote_state_cannot_be_read(monkeypatch):
    from scripts import weknora_ops

    cfg = weknora.WeKnoraConfig("http://weknora.test", "runtime-key", "kb-1")
    status = {
        "knowledge": {
            "duplicates": {},
            "failed": [{"id": "kn-1", "title": "P0 | broken", "parse_status": "failed"}],
        }
    }
    deleted = []
    monkeypatch.setattr(weknora_ops, "collect_status", lambda _cfg=None: status)
    monkeypatch.setattr(weknora_ops.standard_store, "published_knowledge_ids_strict", lambda: [])
    monkeypatch.setattr(
        weknora_ops.weknora,
        "get_knowledge",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(weknora.WeKnoraUnavailable("read failed")),
    )
    monkeypatch.setattr(weknora_ops.weknora, "delete_knowledge", lambda *a, **k: deleted.append(a))

    result = weknora_ops.cleanup(apply=True, delete_failed=True, cfg=cfg)
    assert result["deleted"] == []
    assert result["errors"][0]["id"] == "kn-1"
    assert "停止清理" in result["errors"][0]["error"]
    assert deleted == []


def test_cli_returns_nonzero_when_cleanup_reports_errors(monkeypatch, capsys):
    from scripts import weknora_ops

    cfg = weknora.WeKnoraConfig("http://weknora.test", "runtime-key", "kb-1")
    monkeypatch.setattr(weknora_ops.weknora, "config_from_env", lambda: cfg)
    monkeypatch.setattr(
        weknora_ops,
        "cleanup",
        lambda *_args, **_kwargs: {"errors": [{"id": "kn-1", "error": "delete failed"}]},
    )
    assert weknora_ops.main(["cleanup", "--apply"]) == 1
    assert "delete failed" in capsys.readouterr().out


def test_cleanup_fails_closed_when_published_reference_file_is_corrupt(monkeypatch, tmp_path):
    from scripts import weknora_ops

    cfg = weknora.WeKnoraConfig("http://weknora.test", "runtime-key", "kb-1")
    status = {
        "knowledge": {
            "duplicates": {"P0 | Q/TEST | 测试标准": [
                {"id": "kn-new", "parse_status": "completed", "updated_at": "2026-01-02"},
                {"id": "kn-old", "parse_status": "completed", "updated_at": "2026-01-01"},
            ]},
            "failed": [],
        }
    }
    deleted = []
    monkeypatch.setattr(weknora_ops, "collect_status", lambda _cfg=None: status)
    monkeypatch.setattr(weknora_ops.standard_store.store.config, "postgres_enabled", lambda: False)
    monkeypatch.setattr(weknora_ops.standard_store, "DATA_DIR", tmp_path)
    standard_dir = tmp_path / "std_20260101000000_abcdef"
    standard_dir.mkdir()
    (standard_dir / "kb.json").write_text("{ damaged", encoding="utf-8")
    monkeypatch.setattr(weknora_ops.weknora, "delete_knowledge", lambda *a, **k: deleted.append(a))

    with pytest.raises(weknora.WeKnoraError, match="拒绝规划清理"):
        weknora_ops.cleanup(apply=True, delete_failed=True, cfg=cfg)
    assert deleted == []


def test_status_does_not_use_model_management_routes(monkeypatch):
    from scripts import weknora_ops

    cfg = weknora.WeKnoraConfig("http://weknora.test", "runtime-key", "kb-1")
    monkeypatch.setattr(
        weknora_ops.weknora,
        "get_knowledge_base",
        lambda actual_cfg=None: {"id": "kb-1", "summary_model_id": "summary-1"},
    )
    monkeypatch.setattr(weknora_ops.weknora, "iter_knowledge", lambda **kwargs: [])
    monkeypatch.setattr(
        weknora_ops.weknora,
        "list_models",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("runtime must not call GET /models")),
        raising=False,
    )

    result = weknora_ops.collect_status(cfg)
    assert result["kb"]["summary_model_id"] == "summary-1"
    assert "models" not in result


def test_status_groups_all_active_parse_states(monkeypatch):
    from scripts import weknora_ops

    cfg = weknora.WeKnoraConfig("http://weknora.test", "runtime-key", "kb-1")
    monkeypatch.setattr(
        weknora_ops.weknora,
        "get_knowledge_base",
        lambda actual_cfg=None: {"id": "kb-1", "summary_model_id": "summary-1"},
    )
    monkeypatch.setattr(
        weknora_ops.weknora,
        "iter_knowledge",
        lambda **kwargs: [
            {"id": f"kn-{state}", "title": f"P0 | {state}", "parse_status": state}
            for state in ("pending", "processing", "finalizing", "deleting", "completed")
        ],
    )
    result = weknora_ops.collect_status(cfg)
    assert {item["id"] for item in result["knowledge"]["pending"]} == {
        "kn-pending", "kn-processing", "kn-finalizing", "kn-deleting"
    }


def test_status_fails_closed_without_runtime_key_before_http(monkeypatch, capsys):
    from scripts import weknora_ops

    monkeypatch.setattr(weknora_ops.weknora, "config_from_env", lambda: None)
    monkeypatch.setattr(
        weknora_ops.weknora,
        "_client",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("must fail before HTTP")),
    )

    assert weknora_ops.main(["status"]) == 1
    assert "P0_WEKNORA_API_KEY" in capsys.readouterr().err


def test_cli_rejects_removed_model_management_commands():
    from scripts import weknora_ops

    with pytest.raises(SystemExit) as exc:
        weknora_ops.main(["models"])
    assert exc.value.code == 2
    with pytest.raises(SystemExit) as exc:
        weknora_ops.main(["summary", "--model-id", "summary-1"])
    assert exc.value.code == 2


def test_demo_eval_reproduces_refusal_and_hit_metrics():
    from scripts.run_weknora_eval import evaluate, markdown

    dataset = json.loads(
        (Path(__file__).resolve().parents[1] / "eval" / "weknora_qa.demo.json").read_text(encoding="utf-8")
    )
    report = evaluate(dataset, mode="keyword")
    assert report["total"] == len(dataset["cases"])
    assert report["refusal"]["accuracy"] == 1.0
    assert report["hit"]["ok"] >= 1
    assert report["citation_accuracy"] >= 0.0
    assert "库内命中" in markdown(report)


def test_keyword_refuses_unknown_standard_with_known_clause():
    dataset = json.loads(
        (Path(__file__).resolve().parents[1] / "eval" / "weknora_qa.demo.json").read_text(encoding="utf-8")
    )
    answer = standard_qa.answer_keyword("Q/DEMO 999-2026 的 5.1 是什么？", dataset["kbs"])
    assert answer["found"] is False
