"""F1: sanitize inherited service settings before collecting workspace tests."""
import os
from pathlib import Path
import runpy
import tempfile


def test_preimport_isolation_preserves_only_explicit_pg_test_url(monkeypatch, tmp_path):
    env = {
        "P0_STORE": "postgres", "P0_DATABASE_URL": "invalid-host", "P0_AUTH_USERS": "external",
        "P0_DATA_DIR": "external", "P0_SESSION_SECRET": "inherited", "P0_AUDIT_LOG": "external",
        "P0_WEKNORA_API_KEY": "inherited", "P0_TEST_DATABASE_URL": "test-only", "LANG": "keep",
    }
    monkeypatch.setattr(os, "environ", env)
    monkeypatch.setattr(tempfile, "mkdtemp", lambda **kwargs: str(tmp_path))
    runpy.run_path(str(Path(__file__).with_name("conftest.py")))
    assert env["P0_STORE"] == "json" and env["P0_DATA_DIR"] == str(tmp_path)
    assert env["P0_TEST_DATABASE_URL"] == "test-only" and env["LANG"] == "keep"
    assert not {"P0_DATABASE_URL", "P0_AUTH_USERS", "P0_SESSION_SECRET",
                "P0_AUDIT_LOG", "P0_WEKNORA_API_KEY"}.intersection(env)
