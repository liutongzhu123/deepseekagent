"""Release bundle build/verify and post-deploy HTTP checks."""
from __future__ import annotations

import io
import json
import subprocess
import tarfile
from pathlib import Path

import httpx
import pytest

from scripts import release_kit


def make_tree(tmp_path: Path, version: str = "9.9.9") -> Path:
    root = tmp_path / "p0"
    (root / "app").mkdir(parents=True)
    (root / "static").mkdir()
    (root / "scripts").mkdir()
    (root / "app" / "main.py").write_text(f'version="{version}"\n', encoding="utf-8")
    (root / "static" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    (root / "scripts" / "tool.py").write_text("print('ok')\n", encoding="utf-8")
    (root / "requirements.txt").write_text("fastapi\n", encoding="utf-8")
    (root / "README.md").write_text("# demo\n", encoding="utf-8")
    return root


def make_git_tree(tmp_path: Path, version: str = "9.9.9") -> tuple[Path, str]:
    root = make_tree(tmp_path, version)
    commands = [
        ["git", "init", "--quiet", "--initial-branch=main", str(root)],
        ["git", "-C", str(root), "config", "user.name", "P0 test"],
        ["git", "-C", str(root), "config", "user.email", "p0-test@example.invalid"],
        ["git", "-C", str(root), "add", "."],
        ["git", "-C", str(root), "commit", "--quiet", "-m", "fixture"],
    ]
    for command in commands:
        subprocess.run(command, check=True, capture_output=True, text=True)
    commit = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
    ).strip()
    return root, commit


def test_build_and_verify_roundtrip(tmp_path):
    root = make_tree(tmp_path)
    built = release_kit.build_bundle(root, tmp_path / "dist")
    assert built["version"] == "9.9.9"
    assert built["git_commit"] == ""
    assert Path(built["bundle"]).exists()
    result = release_kit.verify_bundle(Path(built["bundle"]))
    assert result["ok"] is True
    assert result["version"] == "9.9.9"
    assert result["files"] >= 5


def test_build_embeds_and_verifies_commit_identity(tmp_path):
    root, commit = make_git_tree(tmp_path)
    built = release_kit.build_bundle(root, tmp_path / "dist")
    with tarfile.open(built["bundle"], "r:gz") as archive:
        build_info = json.load(archive.extractfile("p0-9.9.9/app/build-info.json"))
        manifest = json.load(archive.extractfile("p0-9.9.9/manifest.json"))
    assert build_info == {"git_commit": commit, "version": "9.9.9"}
    entry = next(item for item in manifest["files"] if item["path"] == "app/build-info.json")
    assert entry["size"] > 0
    assert built["git_commit"] == commit
    assert release_kit.verify_bundle(Path(built["bundle"]))["ok"] is True


def test_build_replaces_stale_build_info_from_prior_bundle(tmp_path):
    root = make_tree(tmp_path)
    build_info_path = root / "app" / "build-info.json"
    build_info_path.write_text('{"git_commit":"' + "0" * 40 + '"}', encoding="utf-8")
    built = release_kit.build_bundle(root, tmp_path / "dist")
    with tarfile.open(built["bundle"], "r:gz") as archive:
        names = archive.getnames()
        build_info = json.load(archive.extractfile("p0-9.9.9/app/build-info.json"))
    assert names.count("p0-9.9.9/app/build-info.json") == 1
    assert build_info["git_commit"] == ""
    assert release_kit.verify_bundle(Path(built["bundle"]))["ok"] is True


def test_verify_rejects_wrong_sidecar(tmp_path):
    root = make_tree(tmp_path)
    built = release_kit.build_bundle(root, tmp_path / "dist")
    sidecar = Path(built["sidecar"])
    sidecar.write_text("0" * 64 + "  fake\n", encoding="utf-8")
    with pytest.raises(release_kit.ReleaseError):
        release_kit.verify_bundle(Path(built["bundle"]))


def test_verify_rejects_tampered_file(tmp_path):
    root = make_tree(tmp_path)
    built = release_kit.build_bundle(root, tmp_path / "dist")
    bundle = Path(built["bundle"])
    # Re-pack with modified static/index.html and a matching sidecar hash, so
    # the manifest hash check (not the sidecar check) must catch it.
    original = tmp_path / "original.tar.gz"
    original.write_bytes(bundle.read_bytes())
    target = "p0-9.9.9/static/index.html"
    with tarfile.open(original, "r:gz") as source, tarfile.open(bundle, "w:gz") as sink:
        for member in source.getmembers():
            data = source.extractfile(member).read() if member.isfile() else None
            if member.name == target:
                data = b"<html>tampered</html>\n"
                member.size = len(data)
            if data is None:
                sink.addfile(member)
            else:
                member.size = len(data)
                sink.addfile(member, io.BytesIO(data))
    import hashlib

    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    Path(built["sidecar"]).write_text(f"{digest}  {bundle.name}\n", encoding="utf-8")
    with pytest.raises(release_kit.ReleaseError):
        release_kit.verify_bundle(bundle)


def test_verify_rejects_tampered_build_info_even_with_new_sidecar(tmp_path):
    root, _ = make_git_tree(tmp_path)
    built = release_kit.build_bundle(root, tmp_path / "dist")
    bundle = Path(built["bundle"])
    original = tmp_path / "original-build-info.tar.gz"
    original.write_bytes(bundle.read_bytes())
    target = "p0-9.9.9/app/build-info.json"
    with tarfile.open(original, "r:gz") as source, tarfile.open(bundle, "w:gz") as sink:
        for member in source.getmembers():
            data = source.extractfile(member).read() if member.isfile() else None
            if member.name == target:
                data = b'{"git_commit":"' + b"f" * 40 + b'","version":"9.9.9"}'
            if data is None:
                sink.addfile(member)
            else:
                member.size = len(data)
                sink.addfile(member, io.BytesIO(data))
    import hashlib

    digest = hashlib.sha256(bundle.read_bytes()).hexdigest()
    Path(built["sidecar"]).write_text(f"{digest}  {bundle.name}\n", encoding="utf-8")
    with pytest.raises(release_kit.ReleaseError, match="manifest hash mismatch"):
        release_kit.verify_bundle(bundle)


@pytest.mark.parametrize("dirty_kind", ["modified", "staged", "untracked"])
def test_build_rejects_dirty_git_checkout(tmp_path, dirty_kind):
    root, _ = make_git_tree(tmp_path)
    if dirty_kind == "untracked":
        (root / "scripts" / "untracked.py").write_text("# not committed\n", encoding="utf-8")
    else:
        main_file = root / "app" / "main.py"
        main_file.write_text(main_file.read_text(encoding="utf-8") + "# dirty\n", encoding="utf-8")
        if dirty_kind == "staged":
            subprocess.run(["git", "-C", str(root), "add", "app/main.py"], check=True)
    with pytest.raises(release_kit.ReleaseError, match="worktree is dirty or its state"):
        release_kit.build_bundle(root, tmp_path / "dist")


def test_git_status_error_is_treated_as_dirty(monkeypatch, tmp_path):
    def fail_status(*_args, **_kwargs):
        raise subprocess.CalledProcessError(1, ["git", "status"])

    monkeypatch.setattr(release_kit.subprocess, "check_output", fail_status)
    assert release_kit._git_worktree_is_dirty(tmp_path) is True


def test_build_from_git_checkout_excludes_ignored_files(tmp_path):
    root, _ = make_git_tree(tmp_path)
    ignore = root / ".gitignore"
    ignore.write_text("app/local.env\n", encoding="utf-8")
    subprocess.run(["git", "-C", str(root), "add", ".gitignore"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "ignore local files"], check=True)
    commit = subprocess.check_output(
        ["git", "-C", str(root), "rev-parse", "HEAD"], text=True
    ).strip()
    (root / "app" / "local.env").write_text("private-local-config\n", encoding="utf-8")
    built = release_kit.build_bundle(root, tmp_path / "dist")
    with tarfile.open(built["bundle"], "r:gz") as archive:
        names = archive.getnames()
        build_info = json.load(archive.extractfile("p0-9.9.9/app/build-info.json"))
    assert "p0-9.9.9/app/local.env" not in names
    assert build_info["git_commit"] == commit


def test_build_rejects_tracked_symlink(tmp_path):
    root, _ = make_git_tree(tmp_path)
    target = tmp_path / "outside-release.txt"
    target.write_text("outside source tree\n", encoding="utf-8")
    (root / "app" / "linked.txt").symlink_to(target)
    subprocess.run(["git", "-C", str(root), "add", "app/linked.txt"], check=True)
    subprocess.run(["git", "-C", str(root), "commit", "--quiet", "-m", "add symlink"], check=True)
    with pytest.raises(release_kit.ReleaseError, match="contains symlink"):
        release_kit.build_bundle(root, tmp_path / "dist")


def _client(
    version: str, metrics_status: int = 200, auth: str = "enabled", commit: str = ""
) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/health"):
            return httpx.Response(
                200,
                json={"status": "ok", "version": version, "auth": auth, "git_commit": commit},
            )
        if request.url.path.endswith("/metrics"):
            if metrics_status != 200:
                return httpx.Response(metrics_status, text="denied")
            return httpx.Response(200, text="# HELP p0_up\np0_up 1\n")
        return httpx.Response(404)

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_check_http_passes_for_matching_release():
    result = release_kit.check_http(
        "http://p0.local/p0", "9.9.9", client=_client("9.9.9")
    )
    assert result["ok"] is True
    assert {item["name"] for item in result["checks"]} == {"health", "version", "auth", "metrics"}


def test_check_http_can_require_exact_git_commit():
    commit = "b" * 40
    result = release_kit.check_http(
        "http://p0.local/p0", "9.9.9", expect_commit=commit,
        client=_client("9.9.9", commit=commit),
    )
    assert result["ok"] is True
    assert "git_commit" in {item["name"] for item in result["checks"]}

    mismatch = release_kit.check_http(
        "http://p0.local/p0", "9.9.9", expect_commit=commit,
        client=_client("9.9.9", commit="c" * 40),
    )
    assert mismatch["ok"] is False
    assert {item["name"] for item in mismatch["checks"] if not item["ok"]} == {"git_commit"}


def test_check_http_fails_on_version_mismatch_and_auth_disabled():
    result = release_kit.check_http(
        "http://p0.local/p0", "9.9.9", client=_client("9.9.8", auth="disabled")
    )
    assert result["ok"] is False
    failed = {item["name"] for item in result["checks"] if not item["ok"]}
    assert failed == {"version", "auth"}


def test_check_http_allows_metrics_403():
    result = release_kit.check_http(
        "http://p0.local/p0", "9.9.9", client=_client("9.9.9", metrics_status=403)
    )
    assert result["ok"] is True
    metrics = next(item for item in result["checks"] if item["name"] == "metrics")
    assert "skipped" in metrics["detail"]
