"""F1: the login redirect must preserve only recognized workbench tabs."""
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

from app import main


@pytest.mark.parametrize("root", ["", "/p0"])
@pytest.mark.parametrize("tab", ["report", "quote", "knowledge", "admin", "standards", "unknown"])
def test_login_redirect_keeps_tab_only(monkeypatch, root, tab):
    monkeypatch.setattr(main, "AUTH_DISABLED", False)
    monkeypatch.setattr(main, "ROOT_PATH", root)
    client = TestClient(main.app, follow_redirects=False)
    res = client.get("/", params={"tab": tab, "other": "discard"})
    assert res.status_code == 303
    target = urlsplit(res.headers["location"])
    assert target.path == root + "/login"
    assert parse_qs(target.query) == {"next": ["/" if tab == "unknown" else f"/?tab={tab}"]}


# F1: a signed-out user loses the queue or rule section saved in a bookmark.
# F2: unfamiliar parameters, nested links and inappropriate sections must be discarded.
@pytest.mark.parametrize("root", ["", "/p0"])
@pytest.mark.parametrize(("tab", "view", "section", "suffix"), [
    ("admin", "orders", "quote", "&view=orders"),
    ("admin", "config", "quote", "&view=config&section=quote"),
    ("admin", "config", "unrecognized", "&view=config"),
    ("admin", "audit", "", "&view=audit"),
    ("admin", "bad&view=users", "quote", ""),
    ("report", "config", "report", ""),
])
def test_login_return_preserves_workspace_scope(monkeypatch, root, tab, view, section, suffix):
    monkeypatch.setattr(main, "AUTH_DISABLED", False)
    monkeypatch.setattr(main, "ROOT_PATH", root)
    client = TestClient(main.app, follow_redirects=False)
    res = client.get("/", params={"tab": tab, "view": view, "section": section, "extra": "discard"})
    assert res.status_code == 303
    target = urlsplit(res.headers["location"])
    assert target.path == root + "/login"
    assert parse_qs(target.query) == {"next": [f"/?tab={tab}{suffix}"]}


def test_workspace_destinations_match_shipped_navigation():
    import re

    page = (main.STATIC_DIR / "index.html").read_text(encoding="utf-8")
    assert set(re.findall(r'data-admin-view="([^"]+)"', page)) == main.LOGIN_WORKSPACE_VIEWS
