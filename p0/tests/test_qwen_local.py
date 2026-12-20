"""Fixed local model responses, no provider or credentials required."""
import io
import json

import pytest

from app import model_endpoint, query_rewrite as qr, qwen_local, semantic_audit as sa


URL = "http://127.0.0.1:11434/v1"
MODEL = "qwen3:4b"
QUESTION = "第 5.2 条盐雾时长？"
ROW = dict(rule_id="S03", status="warn", severity="high", message="超限", evidence="超出限值", suggestion="复核")


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.setenv("P0_ENV", "production")
    monkeypatch.setenv("P0_LOCAL_QWEN3_STRUCTURED", "1")


def rewrite_cfg():
    return qr.RewriteConfig(enabled=True, api_key="placeholder", base_url=URL, model=MODEL)


def response(data, reason="stop"):
    return {"choices": [{"finish_reason": reason, "message": {"content": json.dumps(data)}}]}


def test_f1_scope(monkeypatch):
    assert qwen_local.enabled(URL, MODEL)
    assert not qwen_local.enabled("https://example.invalid", MODEL)
    assert not qwen_local.enabled(URL, "other")
    monkeypatch.setenv("P0_ENV", "test")
    monkeypatch.setenv("P0_LOCAL_MODEL_ONLY", "0")
    assert not qwen_local.enabled(URL, MODEL)
    monkeypatch.setenv("P0_ENV", "production")
    monkeypatch.delenv("P0_LOCAL_QWEN3_STRUCTURED")
    assert not qwen_local.enabled(URL, MODEL)


@pytest.mark.parametrize("answer", [
    response({"query": QUESTION}, "length"), response({"query": None}), response([]),
    response({"query":"第 5.3 条盐雾"}), response({"query":"盐雾"}),
    response({"query":"<think>分析</think>" + QUESTION}), response({"query":QUESTION+"\n分析"}),
    response({"query":QUESTION+"x"*501}), response({"query":QUESTION,"extra":1}),
    {"choices":[{"finish_reason":"stop","message":{"content":None}}]},
])
def test_f2_f3_invalid_rewrite_keeps_original(monkeypatch, answer):
    monkeypatch.setattr(model_endpoint, "open_model_request", lambda *_a, **_k: io.BytesIO(json.dumps(answer).encode()))
    result = qr.rewrite(QUESTION, config=rewrite_cfg())
    assert not result.applied and result.query == QUESTION


def test_f5_rewrite_protocol_and_cache(monkeypatch):
    seen, saved = [], {}
    class Cache:
        def key(self, model, question):
            return (model, question)
        def get(self, key):
            return saved.get(key, "第 9.1 条")
        def set(self, key, value):
            saved[key] = value

    def transport(req, timeout):
        seen.append(json.loads(req.data))
        return io.BytesIO(json.dumps(response({"query":"5.2 盐雾试验时间"})).encode())
    monkeypatch.setattr(model_endpoint, "open_model_request", transport)
    first, second = [qr.rewrite(QUESTION, config=rewrite_cfg(), cache=Cache()) for _ in range(2)]
    assert first.applied and not first.cached and second.cached and len(seen) == 1
    assert seen[0]["response_format"]["type"] == "json_schema" and seen[0]["reasoning_effort"] == "none"
    assert saved == {(MODEL+":structured-v1",QUESTION):"5.2 盐雾试验时间"}


@pytest.mark.parametrize("data,reason,expected", [
    ({"findings":[]}, "stop", "ok"), ({"findings":[ROW]}, "stop", "ok"),
    ({"findings":[]}, "length", "error"), ({"findings":[{}]}, "stop", "error"),
    ({"findings":[dict(ROW,evidence="虚构")]}, "stop", "error"),
    ({"findings":[dict(ROW,evidence="13800138000")]}, "stop", "error"),
    ({"findings":[dict(ROW,evidence="尾部")]}, "stop", "error"),
    ({"findings":[ROW,dict(ROW,status="bad")]}, "stop", "error"),
    ({"findings":[dict(ROW,rule_id="other")]}, "stop", "error"),
    ({"findings":[dict(ROW,severity="unknown")]}, "stop", "error"),
])
def test_f2_f4_only_submitted_evidence(data, reason, expected):
    cfg = sa.SemanticConfig(enabled=True, api_key="placeholder", base_url=URL, model=MODEL, max_chars=24)
    def post(url, payload, headers, timeout):
        assert payload["response_format"]["type"] == "json_schema"
        assert "13800138000" not in str(payload) and "尾部" not in str(payload)
        return response({"evidence_check": "临时核对字段", **data}, reason)
    result = sa.audit_semantics("超出限值 13800138000 " + "样品"*15 + "尾部", config=cfg, post=post)
    assert result["status"] == expected and "临时核对字段" not in str(result)


@pytest.mark.parametrize("original,invalid", [
    ("测试电压 ±.5 V", "测试电压5 V"), ("5.2 条", "改写：分析：第 5.2 条"),
    ("5.2 条", "“分析：5.2 条”"), ("温度 -40℃", "温度 40℃"), ("温度 −40℃", "温度 40℃"),
    ("盐雾时长４８小时", "盐雾时长"), ("温度50℃时长100h", "温度100℃时长50h"),
    ("第 5.2 条", "思考过程：我认为应该搜索条款5.2"),
])
def test_f3_invalid_live_and_cached_rewrites(original, invalid):
    class Cache:
        def key(self, *_):
            return "test"
        def get(self, key):
            return invalid
        def set(self, *_):
            pytest.fail("invalid query must not be cached")
    result = qr.rewrite(original, config=rewrite_cfg(), transport=lambda *_: invalid, cache=Cache())
    assert not result.applied and not result.cached and result.query == original


def test_f6_empty_trial_finding_never_passes_stage_two():
    from app import rules
    from app.docx_parser import ReportData
    cfg = sa.SemanticConfig(enabled=True, api_key="placeholder", base_url=URL, model=MODEL)
    report = ReportData(file_name="synthetic.docx", paragraphs=["超出限值"])
    rows, _ = rules._stage2_findings(report, None, cfg, lambda *_: response({"evidence_check":"无", "findings":[]}))
    assert [(r.status, r.severity) for r in rows if r.rule_id == "SEM"] == [("warn", "medium")]


def test_f7_missing_comparison_is_not_a_result():
    with pytest.raises(ValueError, match="measurement comparison"):
        qwen_local.audit_content(response({"findings":[]})["choices"][0], "示例")
