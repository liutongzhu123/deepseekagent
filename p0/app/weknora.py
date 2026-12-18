"""WeKnora client: the single knowledge base used by the P0 business system.

P0 owns parsing, review and business rules.  WeKnora owns publication,
retrieval and the citation index.  The integration deliberately uses only the
public REST API (v0.9):

* ``POST /api/v1/knowledge-bases/{kb}/knowledge/manual`` publishes one
  markdown document per standard;
* ``PUT  /api/v1/knowledge/manual/{id}`` refreshes an existing publication;
* ``POST /api/v1/knowledge-search`` is the retrieval primitive used for Q&A.

Each published paragraph starts with a machine-readable citation header so a
retrieved chunk can always be traced back to standard / clause / page:

    〔Q/JLY J7111074B-2021 | 条款 5.3.11 | 第 12 页 | 技术要求 | 驻车基本性能〕

If a chunk was split by WeKnora's chunker and lost its header, the caller can
fall back to matching the retrieved text against the local published chunks.
"""
from __future__ import annotations

import difflib
import math
import os
import re
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from . import model_endpoint

DEFAULT_TOP_K = int(os.getenv("P0_WEKNORA_TOP_K", "6"))
DEFAULT_MIN_SCORE = float(os.getenv("P0_WEKNORA_MIN_SCORE", "0.35"))
INDEX_WAIT_SECONDS = float(os.getenv("P0_WEKNORA_INDEX_WAIT", "30"))
# T401c: the rerank stage used to rerank 30 candidates; 15 halves that work
# while still giving the model a wider pool than the caller's final count.
DEFAULT_RERANK_TOP_K = 15
DEFAULT_RERANK_CANDIDATES = 30
KNOWLEDGE_PARSE_TERMINAL_STATUSES = frozenset({"completed", "failed", "cancelled"})
KNOWLEDGE_PARSE_STATUSES = KNOWLEDGE_PARSE_TERMINAL_STATUSES | frozenset(
    {"pending", "processing", "finalizing", "deleting"}
)


def _positive_int(value: str | None, default: int) -> int:
    try:
        parsed = int(value) if value is not None else default
    except (TypeError, ValueError):
        return default
    return parsed if parsed > 0 else default


def rerank_enabled(rerank: bool | None = None) -> bool:
    if rerank is not None:
        return bool(rerank)
    return os.getenv("P0_WEKNORA_RERANK", "0").lower() in {"1", "true", "on", "yes"}

_HEADER = re.compile(
    r"〔(?P<standard_no>[^|〕]+)\|\s*条款\s*(?P<clause>[^|〕]+)\|\s*第\s*(?P<page>\d+)\s*页"
    r"\s*\|\s*(?P<kind>[^|〕]+)\|\s*(?P<item_name>[^〕]+)〕"
)
_WS = re.compile(r"\s+")


class WeKnoraError(RuntimeError):
    """WeKnora returned an error or an unexpected response."""


class WeKnoraNotFound(WeKnoraError):
    """WeKnora returned HTTP 404 for a requested knowledge record."""


class WeKnoraUnavailable(WeKnoraError):
    """WeKnora could not be reached or is not configured."""


@dataclass(frozen=True)
class WeKnoraConfig:
    base_url: str
    api_key: str
    kb_id: str
    timeout: float = 60.0


def config_from_env() -> WeKnoraConfig | None:
    base_url = os.getenv("P0_WEKNORA_BASE_URL", "").strip().rstrip("/")
    api_key = os.getenv("P0_WEKNORA_API_KEY", "").strip()
    kb_id = os.getenv("P0_WEKNORA_KB_ID", "").strip()
    if not (base_url and api_key and kb_id):
        return None
    try:
        timeout = float(os.getenv("P0_WEKNORA_TIMEOUT", "60"))
        if not math.isfinite(timeout) or timeout <= 0:
            timeout = 60.0
    except ValueError:
        timeout = 60.0
    return WeKnoraConfig(
        base_url=base_url,
        api_key=api_key,
        kb_id=kb_id,
        timeout=timeout,
    )


def configured() -> bool:
    cfg = config_from_env()
    return cfg is not None and model_endpoint.endpoint_allowed(cfg.base_url)


def required() -> bool:
    return os.getenv("P0_WEKNORA_REQUIRED", "1" if config_from_env() else "0").lower() not in {
        "0",
        "false",
        "off",
        "no",
    }


def _client(cfg: WeKnoraConfig) -> httpx.Client:
    if not model_endpoint.endpoint_allowed(cfg.base_url):
        raise WeKnoraUnavailable("WeKnora 端点不在本地模型允许范围内")
    return httpx.Client(
        base_url=cfg.base_url,
        headers={"X-API-Key": cfg.api_key, "Accept": "application/json"},
        timeout=httpx.Timeout(cfg.timeout),
        trust_env=not model_endpoint.local_only(),
        follow_redirects=False,
    )


def _check(response: httpx.Response) -> dict:
    if response.status_code >= 400:
        if response.status_code == 404:
            raise WeKnoraNotFound("WeKnora knowledge not found")
        detail = ""
        try:
            payload = response.json()
            detail = payload.get("error") or payload.get("message") or payload.get("detail") or ""
        except ValueError:
            detail = response.text[:300]
        raise WeKnoraError(f"WeKnora HTTP {response.status_code}: {detail or response.reason_phrase}")
    try:
        payload = response.json()
    except ValueError as exc:
        raise WeKnoraError("WeKnora 返回了非 JSON 响应") from exc
    if isinstance(payload, dict) and payload.get("success") is False:
        raise WeKnoraError(str(payload.get("error") or payload.get("message") or "WeKnora 返回失败"))
    return payload


def ping(cfg: WeKnoraConfig | None = None) -> dict:
    cfg = cfg or config_from_env()
    if cfg is None:
        raise WeKnoraUnavailable("未配置 WeKnora（P0_WEKNORA_BASE_URL / API_KEY / KB_ID）")
    try:
        with _client(cfg) as client:
            response = client.get("/api/v1/knowledge-bases/" + cfg.kb_id)
            payload = _check(response)
            data = payload.get("data") or {}
            return {
                "ok": True,
                "kb_id": cfg.kb_id,
                "kb_name": data.get("name", ""),
                "vector": (data.get("capabilities") or {}).get("vector", False),
                "keyword": (data.get("capabilities") or {}).get("keyword", False),
            }
    except (httpx.HTTPError, WeKnoraError) as exc:
        if isinstance(exc, WeKnoraUnavailable):
            raise
        raise WeKnoraUnavailable(str(exc)) from exc


# ---------------------------------------------------------------------------
# Knowledge-base administration (read/write helpers for ops scripts)
# ---------------------------------------------------------------------------
def get_knowledge_base(cfg: WeKnoraConfig | None = None) -> dict:
    cfg = cfg or config_from_env()
    if cfg is None:
        raise WeKnoraUnavailable("未配置 WeKnora")
    try:
        with _client(cfg) as client:
            payload = _check(client.get(f"/api/v1/knowledge-bases/{cfg.kb_id}"))
    except httpx.HTTPError as exc:
        raise WeKnoraUnavailable(f"无法连接 WeKnora：{exc}") from exc
    return payload.get("data") or {}


def list_knowledge_page(
    *,
    page: int = 1,
    page_size: int = 100,
    parse_status: str = "",
    keyword: str = "",
    cfg: WeKnoraConfig | None = None,
) -> dict:
    cfg = cfg or config_from_env()
    if cfg is None:
        raise WeKnoraUnavailable("未配置 WeKnora")
    params: dict[str, Any] = {"page": max(1, int(page)), "page_size": max(1, min(int(page_size), 200))}
    if parse_status:
        params["parse_status"] = parse_status
    if keyword:
        params["keyword"] = keyword
    try:
        with _client(cfg) as client:
            payload = _check(
                client.get(f"/api/v1/knowledge-bases/{cfg.kb_id}/knowledge", params=params)
            )
    except httpx.HTTPError as exc:
        raise WeKnoraUnavailable(f"无法连接 WeKnora：{exc}") from exc
    return {
        "items": [item for item in (payload.get("data") or []) if isinstance(item, dict)],
        "total": int(payload.get("total") or 0),
        "page": int(payload.get("page") or page),
        "page_size": int(payload.get("page_size") or page_size),
    }


def iter_knowledge(
    *,
    max_pages: int = 50,
    page_size: int = 100,
    parse_status: str = "",
    cfg: WeKnoraConfig | None = None,
) -> list[dict]:
    """Read every knowledge document, bounded so an ops run cannot loop forever."""
    cfg = cfg or config_from_env()
    items: list[dict] = []
    page = 1
    while page <= max(1, int(max_pages)):
        result = list_knowledge_page(
            page=page, page_size=page_size, parse_status=parse_status, cfg=cfg
        )
        items.extend(result["items"])
        if len(result["items"]) < result["page_size"]:
            break
        if result["total"] and len(items) >= result["total"]:
            break
        page += 1
    return items


def get_knowledge(knowledge_id: str, cfg: WeKnoraConfig | None = None) -> dict:
    """Read one knowledge record so destructive maintenance can recheck live state."""
    cfg = cfg or config_from_env()
    if cfg is None:
        raise WeKnoraUnavailable("未配置 WeKnora")
    try:
        with _client(cfg) as client:
            payload = _check(client.get(f"/api/v1/knowledge/{knowledge_id}"))
    except httpx.HTTPError as exc:
        raise WeKnoraUnavailable(f"无法连接 WeKnora：{exc}") from exc
    if not isinstance(payload, dict):
        raise WeKnoraError("WeKnora 单条知识响应必须是 JSON 对象")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise WeKnoraError("WeKnora 单条知识响应缺少 data 对象")
    returned_id = str(data.get("id") or "").strip()
    title = str(data.get("title") or "").strip()
    status = str(data.get("parse_status") or "").strip()
    kb_id = str(data.get("knowledge_base_id") or "").strip()
    if returned_id != str(knowledge_id).strip():
        raise WeKnoraError("WeKnora 单条知识响应 ID 与请求不一致")
    if not title or not status or not kb_id:
        raise WeKnoraError("WeKnora 单条知识响应缺少标题、解析状态或知识库 ID")
    if status not in KNOWLEDGE_PARSE_STATUSES:
        raise WeKnoraError("WeKnora 单条知识响应解析状态未知")
    if kb_id != str(cfg.kb_id):
        raise WeKnoraError("WeKnora 知识不属于当前配置的知识库")
    return data


def assert_knowledge_owner(
    knowledge_id: str,
    standard_id: str,
    *,
    allow_unowned: bool = False,
    expected_title: str = "",
    cfg: WeKnoraConfig | None = None,
) -> bool:
    """Verify a live remote record's P0 owner; return False only on HTTP 404."""
    try:
        data = get_knowledge(knowledge_id, cfg)
    except WeKnoraNotFound:
        return False
    metadata = data.get("custom_metadata")
    metadata = metadata if isinstance(metadata, dict) else {}
    owner = str(metadata.get("p0_standard_id") or "").strip()
    if owner and owner != standard_id:
        raise WeKnoraError("WeKnora 知识的 p0_standard_id 与本地标准不一致")
    if not owner and not allow_unowned:
        raise WeKnoraError("WeKnora 知识缺少 p0_standard_id，归属未知")
    if expected_title and str(data.get("title") or "").strip() != expected_title:
        raise WeKnoraError("WeKnora 知识标题与当前标准不一致")
    return True


def delete_knowledge(knowledge_id: str, cfg: WeKnoraConfig | None = None) -> dict:
    cfg = cfg or config_from_env()
    if cfg is None:
        raise WeKnoraUnavailable("未配置 WeKnora")
    if not (knowledge_id or "").strip():
        raise WeKnoraError("缺少知识 ID")
    try:
        with _client(cfg) as client:
            return _check(client.delete(f"/api/v1/knowledge/{knowledge_id}"))
    except httpx.HTTPError as exc:
        raise WeKnoraUnavailable(f"无法连接 WeKnora：{exc}") from exc


def update_custom_metadata(
    knowledge_id: str, metadata: dict, cfg: WeKnoraConfig | None = None
) -> dict:
    cfg = cfg or config_from_env()
    if cfg is None:
        raise WeKnoraUnavailable("未配置 WeKnora")
    try:
        with _client(cfg) as client:
            payload = _check(
                client.put(
                    f"/api/v1/knowledge/{knowledge_id}",
                    json={"custom_metadata": metadata},
                )
            )
    except httpx.HTTPError as exc:
        raise WeKnoraUnavailable(f"无法连接 WeKnora：{exc}") from exc
    return payload.get("data") or {}


def find_publications(
    title: str, cfg: WeKnoraConfig | None = None, standard_id: str = ""
) -> list[dict]:
    """Match only an exact P0 standard identity; titles are not unique keys."""
    wanted_id = (standard_id or "").strip()
    if not wanted_id:
        return []
    matches: list[dict] = []
    for item in iter_knowledge(cfg=cfg):
        metadata = item.get("custom_metadata") or {}
        if not isinstance(metadata, dict):
            continue
        item_id = str(metadata.get("p0_standard_id") or "").strip()
        if item_id == wanted_id:
            matches.append(item)
    return matches


# ---------------------------------------------------------------------------
# Publication
# ---------------------------------------------------------------------------
def _record_header(record: dict) -> str:
    meta = record.get("meta", {})
    standard_no = meta.get("standard_no") or record.get("id", "")
    name = meta.get("name") or ""
    revision = record.get("revision", 0)
    return f"# {standard_no} {name}\n\n> P0 业务发布 · 标准 ID：{record.get('id', '')} · 复核修订：v{revision}\n"


def render_markdown(record: dict, chunks: list[dict]) -> str:
    """Render deterministic, citation-prefixed markdown for one standard."""
    meta = record.get("meta", {})
    standard_no = meta.get("standard_no") or record.get("id", "")
    items = {item.get("clause", ""): item for item in record.get("items", [])}
    lines: list[str] = [_record_header(record)]
    last_clause = ""
    for chunk in chunks:
        clause = str(chunk.get("clause", "") or "").strip()
        item_name = str(chunk.get("item_name", "") or "").strip()
        kind = chunk.get("kind", "requirement")
        kind_label = "试验方法" if kind == "method" else "技术要求"
        page = chunk.get("page")
        page_text = str(page) if page not in (None, "") else "-"
        text = str(chunk.get("text", "") or "").strip()
        if not text:
            continue
        if clause != last_clause:
            item = items.get(clause, {})
            lines.append(f"\n## 条款 {clause} {item.get('name', item_name)}\n")
            last_clause = clause
        prefix = (
            f"〔{standard_no} | 条款 {clause} | 第 {page_text} 页 | {kind_label} | {item_name}〕"
        )
        # Keep the header and the source text in one paragraph so a 512-char
        # chunk keeps its provenance even after WeKnora's splitter runs.
        lines.append(f"{prefix}\n{text}\n")
    return "\n".join(lines).strip() + "\n"


def _knowledge_title(record: dict) -> str:
    meta = record.get("meta", {})
    return f"P0 | {meta.get('standard_no') or record.get('id', '')} | {meta.get('name', '')}".strip()


def _wait_for_index(client: httpx.Client, knowledge_id: str) -> str:
    deadline = time.monotonic() + INDEX_WAIT_SECONDS
    status = "pending"
    while time.monotonic() < deadline:
        response = client.get(f"/api/v1/knowledge/{knowledge_id}")
        payload = _check(response)
        data = payload.get("data") or {}
        status = data.get("parse_status") or status
        if status in {"completed", "failed", "cancelled"}:
            return status
        time.sleep(1.0)
    return status


def publish_standard(
    record: dict,
    chunks: list[dict],
    cfg: WeKnoraConfig | None = None,
    *,
    validate_reuse: Callable[[str], None],
    validate_created: Callable[[str], None],
) -> dict:
    """Create or update the standard's WeKnora knowledge document."""
    cfg = cfg or config_from_env()
    if cfg is None:
        raise WeKnoraUnavailable("未配置 WeKnora，无法发布到唯一知识底座")
    if not chunks:
        raise WeKnoraError("没有可发布的知识片段")
    content = render_markdown(record, chunks)
    title = _knowledge_title(record)
    previous = (record.get("weknora") or {}).get("knowledge_id") or ""
    matches: list[dict] = []
    dedupe_error = ""
    if not previous:
        # Titles and standard numbers can collide across projects. Reuse only a
        # record carrying this exact P0 standard ID; an unbound title match is
        # safer to leave untouched than to overwrite as another standard.
        try:
            matches = find_publications(title, cfg, str(record.get('id', '')))
        except WeKnoraError as exc:
            dedupe_error = str(exc)
        previous = _canonical_knowledge_id(matches)
    try:
        with _client(cfg) as client:
            knowledge_id = ""
            updated = False
            created = False
            if previous:
                validate_reuse(previous)
                if not assert_knowledge_owner(previous, str(record.get("id", "")), cfg=cfg):
                    # F1: a fresh owner lookup returned 404; never PUT a stale ID.
                    # Create a new item rather than trusting a potentially stale list result.
                    previous = ""
                else:
                    response = client.put(
                        f"/api/v1/knowledge/manual/{previous}",
                        json={"title": title, "content": content, "status": "publish"},
                    )
                    if response.status_code == 404:
                        previous = ""
                    else:
                        payload = _check(response)
                        returned_id = str((payload.get("data") or {}).get("id") or "").strip()
                        if returned_id != previous:
                            raise WeKnoraError("WeKnora 更新响应 ID 与请求 ID 不一致")
                        knowledge_id = returned_id
                        updated = True
            if not knowledge_id and matches:
                existing = _canonical_knowledge_id(matches)
                if existing:
                    validate_reuse(existing)
                    if not assert_knowledge_owner(existing, str(record.get("id", "")), cfg=cfg):
                        raise WeKnoraError("按标准 ID 找到的 WeKnora 知识不存在")
                    response = client.put(
                        f"/api/v1/knowledge/manual/{existing}",
                        json={"title": title, "content": content, "status": "publish"},
                    )
                    payload = _check(response)
                    returned_id = str((payload.get("data") or {}).get("id") or "").strip()
                    if returned_id != existing:
                        raise WeKnoraError("WeKnora 更新响应 ID 与请求 ID 不一致")
                    knowledge_id = returned_id
                    updated = True
            if not knowledge_id:
                response = client.post(
                    f"/api/v1/knowledge-bases/{cfg.kb_id}/knowledge/manual",
                    json={"title": title, "content": content, "status": "publish"},
                )
                payload = _check(response)
                raw_knowledge_id = (payload.get("data") or {}).get("id")
                if not isinstance(raw_knowledge_id, str) or not raw_knowledge_id.strip():
                    raise WeKnoraError("WeKnora 未返回知识 ID")
                knowledge_id = raw_knowledge_id.strip()
                validate_created(knowledge_id)
                created = True
            parse_status = _wait_for_index(client, knowledge_id)
            if created and not assert_knowledge_owner(
                knowledge_id,
                str(record.get("id", "")),
                allow_unowned=True,
                expected_title=title,
                cfg=cfg,
            ):
                raise WeKnoraError("WeKnora 创建后无法读取新知识")
    except httpx.HTTPError as exc:
        raise WeKnoraUnavailable(f"无法连接 WeKnora：{exc}") from exc

    meta = record.get("meta") or {}
    metadata = {
        "p0_standard_id": str(record.get("id", "")),
        "p0_standard_no": str(meta.get("standard_no", "")),
        "p0_name": str(meta.get("name", ""))[:200],
        "p0_revision": int(record.get("revision", 0)),
        "p0_project": str(meta.get("project", "")),
    }
    metadata_updated = False
    metadata_error = ""
    try:
        updated_metadata = update_custom_metadata(knowledge_id, metadata, cfg)
        returned_id = str(updated_metadata.get("id") or "").strip()
        if returned_id != knowledge_id:
            raise WeKnoraError("WeKnora 元数据更新响应 ID 与知识 ID 不一致")
        if not assert_knowledge_owner(
            knowledge_id,
            str(record.get("id", "")),
            expected_title=title,
            cfg=cfg,
        ):
            raise WeKnoraError("WeKnora 元数据写入后知识不存在")
        metadata_updated = True
    except WeKnoraError as exc:
        metadata_error = str(exc)
        raise WeKnoraError(
            "WeKnora 标准归属元数据写入失败，未在 P0 登记发布；请先核对远端孤立知识"
        ) from exc
    return {
        "ok": True,
        "kb_id": cfg.kb_id,
        "knowledge_id": knowledge_id,
        "title": title,
        "chars": len(content),
        "chunks": len(chunks),
        "updated": updated,
        "parse_status": parse_status,
        "published_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "deduped": bool(matches),
        "duplicates": max(0, len(matches) - 1),
        "metadata_updated": metadata_updated,
        "metadata_error": metadata_error,
        "dedupe_error": dedupe_error,
    }


def _canonical_knowledge_id(matches: list[dict]) -> str:
    """Pick the best existing document when several share the same title."""
    if not matches:
        return ""
    def sort_key(item: dict) -> tuple:
        status = str(item.get("parse_status") or "")
        return (
            1 if status == "completed" else 0,
            str(item.get("updated_at") or item.get("created_at") or ""),
        )
    best = max(matches, key=sort_key)
    return str(best.get("id") or "")




# ---------------------------------------------------------------------------
# Retrieval
# ---------------------------------------------------------------------------
def _parse_header(content: str) -> dict | None:
    match = _HEADER.search(content or "")
    if not match:
        return None
    return {
        "standard_no": match.group("standard_no").strip(),
        "clause": match.group("clause").strip(),
        "page": int(match.group("page")),
        "kind_label": match.group("kind").strip(),
        "item_name": match.group("item_name").strip(),
    }


def _normalise(text: str) -> str:
    return _WS.sub("", text or "").lower()


def _exact_local_matches(content: str, local_chunks: list[dict]) -> tuple[list[dict], bool]:
    """Find every uniquely bound local paragraph contained in a remote chunk.

    F8a: a WeKnora chunk may concatenate several published paragraphs; map each
         exact paragraph instead of assigning the whole result to the first one.
    F8b: identical text bound to multiple local citations is ambiguous and must
         not be assigned arbitrarily.
    F8c: a shorter local text contained in another matched paragraph is not
         treated as a second citation because paragraph boundaries are unknown.
    F8d: partially overlapping matched text ranges are both ambiguous without
         evidence of a paragraph boundary.
    """
    needle = _normalise(content)
    if not needle:
        return [], False
    by_text: dict[str, list[dict]] = {}
    for chunk in local_chunks:
        haystack = _normalise(str(chunk.get("text", "")))
        if haystack and haystack in needle:
            by_text.setdefault(haystack, []).append(chunk)

    candidate_texts = list(by_text)
    spans = {}
    for text in candidate_texts:
        positions = []
        start = 0
        while (index := needle.find(text, start)) >= 0:
            positions.append((index, index + len(text)))
            start = index + 1
        spans[text] = positions

    ambiguous: set[str] = set()
    contained: set[str] = set()
    for index, left in enumerate(candidate_texts):
        for right in candidate_texts[index + 1:]:
            if left in right:
                contained.add(left)
                continue
            if right in left:
                contained.add(right)
                continue
            if any(
                left_start < right_end and right_start < left_end
                for left_start, left_end in spans[left]
                for right_start, right_end in spans[right]
            ):
                ambiguous.update((left, right))

    # If one matched text is contained in a longer matched paragraph, keep
    # only the longer one. Partial overlaps have no such safe winner, so omit
    # both. This may lose citations but cannot invent their boundaries.
    excluded = contained | ambiguous
    distinct_texts = [text for text in candidate_texts if text not in excluded]
    matches: list[dict] = []
    for text in distinct_texts:
        chunks = by_text[text]
        identities = {
            (
                str(chunk.get("standard_id") or "").strip(),
                str(chunk.get("standard_no") or "").strip(),
                str(chunk.get("clause") or "").strip(),
                str(chunk.get("kind") or "").strip(),
                str(chunk.get("item_name") or "").strip(),
                str(chunk.get("page") or "").strip(),
            )
            for chunk in chunks
        }
        if len(identities) == 1:
            matches.append(chunks[0])
    return matches, True


def match_local_chunk(content: str, local_chunks: list[dict]) -> dict | None:
    """Attach exact P0 metadata to a WeKnora chunk by text similarity."""
    needle = _normalise(content)
    if not needle:
        return None
    exact_matches, has_exact_text = _exact_local_matches(content, local_chunks)
    if has_exact_text:
        # A composite result or duplicate text cannot be represented by one
        # citation. The plural mapper below handles the former; the latter
        # stays unmapped and is rejected by the caller's standard-ID guard.
        return exact_matches[0] if len(exact_matches) == 1 else None
    best: tuple[float, dict] | None = None
    for chunk in local_chunks:
        haystack = _normalise(str(chunk.get("text", "")))
        if not haystack:
            continue
        ratio = difflib.SequenceMatcher(None, needle[:600], haystack[:600]).ratio()
        if best is None or ratio > best[0]:
            best = (ratio, chunk)
    return best[1] if best and best[0] >= 0.55 else None


def _citation_from_local_chunk(result: dict, matched: dict) -> dict:
    return {
        "standard_id": matched.get("standard_id", ""),
        "standard_no": matched.get("standard_no", ""),
        "standard_name": matched.get("standard_name", ""),
        "clause": matched.get("clause", ""),
        "item_name": matched.get("item_name", ""),
        "page": matched.get("page"),
        "kind": matched.get("kind", ""),
        "kind_label": matched.get("kind_label", ""),
        "quote": str(matched.get("text", "") or result.get("content", ""))[:300],
        "weknora_chunk_id": result.get("id", ""),
        "weknora_knowledge_id": result.get("knowledge_id", ""),
        "score": float(result.get("score") or 0.0),
        "source": "weknora",
    }


def _citation_from_result(result: dict, local_chunks: list[dict], cfg: WeKnoraConfig) -> dict:
    content = str(result.get("content") or "")
    header = _parse_header(content)
    matched = match_local_chunk(content, local_chunks)
    if matched is not None:
        return _citation_from_local_chunk(result, matched)
    if header:
        return {
            "standard_id": "",
            "standard_no": header["standard_no"],
            "standard_name": result.get("knowledge_title", ""),
            "clause": header["clause"],
            "item_name": header["item_name"],
            "page": header["page"],
            "kind": "method" if header["kind_label"] == "试验方法" else "requirement",
            "kind_label": header["kind_label"],
            "quote": content[:300],
            "weknora_chunk_id": result.get("id", ""),
            "weknora_knowledge_id": result.get("knowledge_id", ""),
            "score": float(result.get("score") or 0.0),
            "source": "weknora",
        }
    return {
        "standard_id": "",
        "standard_no": "",
        "standard_name": result.get("knowledge_title", ""),
        "clause": "",
        "item_name": "",
        "page": None,
        "kind": "",
        "kind_label": "",
        "quote": content[:300],
        "weknora_chunk_id": result.get("id", ""),
        "weknora_knowledge_id": result.get("knowledge_id", ""),
        "score": float(result.get("score") or 0.0),
        "source": "weknora",
        "kb_id": cfg.kb_id,
    }


def search(
    question: str,
    local_chunks: list[dict],
    *,
    knowledge_ids: list[str] | None = None,
    top_k: int | None = None,
    cfg: WeKnoraConfig | None = None,
    rerank: bool | None = None,
) -> dict:
    """Retrieve cited chunks from WeKnora for a question.

    Default path is the plain hybrid-search primitive.  Rerank is opt-in: the
    T405 candidate-budget evaluation measured 10/15 candidates well above the
    2 s gate, so the QA chain does not enable it by default.  Set
    ``P0_WEKNORA_RERANK=1`` (or ``rerank=True``) to opt into
    ``/knowledge-search``; ``rerank=False`` keeps the fast hybrid path.
    """
    cfg = cfg or config_from_env()
    if cfg is None:
        raise WeKnoraUnavailable("未配置 WeKnora")
    top_k = max(1, int(top_k or DEFAULT_TOP_K))
    use_rerank = rerank_enabled(rerank)
    # CNZ retrieval failure cases (P0 always passes an explicit scope):
    # F1: an explicitly empty scope must not be mistaken for None and widened to
    #     the entire KB; reject it before creating an HTTP client.
    # F2: /knowledge-search rejects knowledge_base_ids + knowledge_ids, so
    #     scoped P0 rerank fails locally before sending a request.
    # F3: lists over 20 IDs violate the CNZ request policy; never omit the list
    #     and silently widen the search.
    # F4: citations with missing or foreign knowledge IDs are discarded, and
    #     scoped top_score is derived only from retained citations.
    scoped = knowledge_ids is not None
    if scoped:
        if not isinstance(knowledge_ids, list) or any(
            not isinstance(item, str) or not item.strip() for item in knowledge_ids
        ):
            raise WeKnoraUnavailable("WeKnora 知识范围无效，未发送宽范围查询")
        knowledge_ids = list(dict.fromkeys(item.strip() for item in knowledge_ids))
        if not knowledge_ids:
            raise WeKnoraUnavailable("WeKnora 知识范围为空，未发送宽范围查询")
    if scoped and len(knowledge_ids) > 20:
        raise WeKnoraUnavailable(
            "WeKnora 单次检索最多限定 20 条知识；当前范围过大，未发送宽范围查询"
        )
    if use_rerank and scoped:
        raise WeKnoraUnavailable(
            "当前 WeKnora KB 限定密钥不支持 rerank 与 knowledge_ids 同时使用；"
            "请关闭 P0_WEKNORA_RERANK，改用 hybrid-search"
        )
    if use_rerank:
        path = "/api/v1/knowledge-search"
        rerank_top_k = max(
            top_k, _positive_int(os.getenv("P0_WEKNORA_RERANK_TOP_K"), DEFAULT_RERANK_TOP_K)
        )
        candidates = max(
            rerank_top_k,
            _positive_int(os.getenv("P0_WEKNORA_RERANK_CANDIDATES"), DEFAULT_RERANK_CANDIDATES),
        )
        body: dict[str, Any] = {
            "query": question,
            "knowledge_base_ids": [cfg.kb_id],
            "match_count": candidates,
            "rerank": {"enabled": True, "top_k": rerank_top_k},
        }
    else:
        path = f"/api/v1/knowledge-bases/{cfg.kb_id}/hybrid-search"
        body = {"query_text": question, "match_count": top_k}
    if scoped:
        body["knowledge_ids"] = knowledge_ids
    try:
        with _client(cfg) as client:
            response = client.post(path, json=body)
            payload = _check(response)
    except httpx.HTTPError as exc:
        raise WeKnoraUnavailable(f"无法连接 WeKnora：{exc}") from exc
    results = payload.get("data") or []
    if not isinstance(results, list):
        raise WeKnoraError("WeKnora 检索响应格式异常")
    citations = []
    for item in results:
        if not isinstance(item, dict):
            continue
        exact_matches, has_exact_text = _exact_local_matches(
            str(item.get("content") or ""), local_chunks
        )
        if has_exact_text:
            if exact_matches:
                citations.extend(
                    _citation_from_local_chunk(item, chunk) for chunk in exact_matches
                )
            else:
                # Exact text maps ambiguously; retain only an unmapped/header
                # record, which the standard-ID authorization guard will drop.
                citations.append(_citation_from_result(item, [], cfg))
            continue
        citations.append(_citation_from_result(item, local_chunks, cfg))
    if scoped:
        wanted = set(knowledge_ids)
        citations = [
            citation
            for citation in citations
            if citation.get("weknora_knowledge_id") in wanted
        ]
    meta = payload.get("meta") or {}
    rerank = meta.get("rerank") or {}
    top_score = rerank.get("top_score")
    if scoped:
        top_score = max((float(citation.get("score") or 0.0) for citation in citations), default=None)
    elif top_score is None and citations:
        top_score = max(float(citation.get("score") or 0.0) for citation in citations)
    return {
        "citations": citations,
        "top_score": float(top_score) if top_score is not None else None,
        "meta": meta,
        "kb_id": cfg.kb_id,
        "rerank": use_rerank,
    }
