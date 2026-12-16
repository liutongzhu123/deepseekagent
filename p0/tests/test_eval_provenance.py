"""Evaluation evidence tests use synthetic inputs and mocked Git only."""
import hashlib
import json
import subprocess

import pytest

from scripts import run_weknora_eval as ev


@pytest.fixture(autouse=True)
def _checkout_dir(tmp_path, monkeypatch):
    root = tmp_path / "source"
    root.mkdir()
    (root / ".git").mkdir()
    monkeypatch.setattr(ev, "_ROOT", root)


def _git(monkeypatch, *, commits=("a" * 40,) * 2, status=b"", problem=None):
    heads = iter(commits)

    def fake_run(cmd, **kwargs):
        assert kwargs["cwd"] == ev._ROOT
        if problem == "timeout":
            raise subprocess.TimeoutExpired(cmd, 5)
        if problem == "no-git":
            raise FileNotFoundError()
        output = next(heads).encode() if "rev-parse" in cmd else status
        code = int((problem == "no-status" and "status" in cmd)
                   or (problem == "untracked" and "ls-files" in cmd))
        return subprocess.CompletedProcess(cmd, code, stdout=output, stderr=b"private error")

    monkeypatch.setattr(subprocess, "run", fake_run)


def _run(tmp_path, monkeypatch):
    raw = (ev.Path(ev.__file__).resolve().parents[1] / "eval/weknora_qa.demo.json").read_bytes() + b" \n"
    path = tmp_path / "cases.json"
    path.write_bytes(raw)
    output = tmp_path / "result.json"
    md = tmp_path / "result.md"
    monkeypatch.setenv("P0_WEKNORA_API_KEY", "private-test-value")
    monkeypatch.chdir(tmp_path)
    assert ev.main(["--dataset", str(path), "--mode", "keyword",
                    "--report", str(output), "--markdown", str(md)]) == 0
    doc = json.loads(output.read_text())
    text = md.read_text()
    assert doc["total"] == 22 and doc["mode"] == "keyword"
    assert "private" not in text + output.read_text()
    info = doc["provenance"]
    assert info["dataset_sha256"] == hashlib.sha256(raw).hexdigest()
    assert info["dataset_sha256"] in text and info["worktree"] in text
    assert info["started_at_utc"].endswith("+00:00")
    return info, text


@pytest.mark.parametrize("status,expected", [(b"", "clean"), (b"?? private.txt", "dirty")])
def test_report_records_checkout_and_exact_dataset(tmp_path, monkeypatch, status, expected):
    _git(monkeypatch, status=status)
    info, text = _run(tmp_path, monkeypatch)
    assert info["commit"] == "a" * 40 and info["commit"] in text
    assert info["worktree"] == expected


@pytest.mark.parametrize("problem", ["timeout", "no-git", "no-status", "bad-sha", "untracked"])
def test_missing_evidence_is_unknown(tmp_path, monkeypatch, problem):
    _git(monkeypatch, problem=problem, commits=(("bad" if problem == "bad-sha" else "b" * 40),) * 2)
    info, _ = _run(tmp_path, monkeypatch)
    assert info["commit"] is None and info["worktree"] == "unknown"


def test_checkout_changes_do_not_claim_a_single_revision(tmp_path, monkeypatch):
    _git(monkeypatch, commits=("a" * 40, "b" * 40))
    info, _ = _run(tmp_path, monkeypatch)
    assert info["commit"] is None and info["worktree"] == "changed"


def test_source_archive_does_not_pick_up_parent_repository(tmp_path, monkeypatch):
    (ev._ROOT / ".git").rmdir()
    monkeypatch.setattr(subprocess, "run", lambda *a, **kw: pytest.fail("Git outside checkout"))
    info, _ = _run(tmp_path, monkeypatch)
    assert info["commit"] is None and info["worktree"] == "unknown"
