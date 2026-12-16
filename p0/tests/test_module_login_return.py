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
