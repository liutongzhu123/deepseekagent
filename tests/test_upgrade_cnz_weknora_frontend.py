"""Guardrails for the frontend-only CNZ WeKnora upgrade and rollback path."""
from __future__ import annotations

import importlib.util
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "upgrade_cnz_weknora_frontend", ROOT / "scripts/upgrade_cnz_weknora_frontend.py"
)
upgrade = importlib.util.module_from_spec(SPEC)
assert SPEC.loader is not None
SPEC.loader.exec_module(upgrade)


def completed(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess([], returncode, stdout.encode(), stderr.encode())


def test_preflight_requires_isolated_healthy_cnz_and_valid_backup():
    for required in (
        "sha256sum -c SHA256SUMS",
        "UPGRADE_PREFLIGHT_OK",
        "active-release",
        "DEPLOYED_FROM_CODE",
        "RELEASE_MODE=%s",
        "release_mode=refresh",
        "expected_containers",
        "cnz-weknora_postgres-data",
        "com.docker.compose.project",
        "yunan-persist",
        "10485760",
        "127.0.0.1:18082",
        "release_mode=reuse",
        "fingerprint_source \"$project\"",
        "CNZ_RELEASE_FILES_SHA256",
        "verify_release_manifest \"$release\" \"$release_manifest_sha256\"",
        'stat -c %a "$project/.env")" = 600',
        'cmp -s "$project/.env" "$active/.env"',
    ):
        assert required in upgrade.UPGRADE_PREFLIGHT


def test_frontend_update_rebuilds_only_ui_and_rolls_back_on_failure():
    script = upgrade.UPGRADE
    assert 'not v.get("driver_opts")' in script
    assert 'v.get("name") in (None,"cnz-weknora_"+k)' in script
    assert "compose_new build frontend" in script
    assert "compose_new up -d --no-deps --force-recreate frontend" in script
    assert "compose_old up -d --no-deps frontend" in script
    assert script.index("compose_new build frontend") < script.index("frontend_switch_started=1") < script.index("compose_new up -d --no-deps --force-recreate frontend")
    assert 'rollback_tag="cnz-weknora-ui:rollback-$old_sha-to-$sha"' in script
    assert "rollback-<old-sha>-to-<new-sha>" in (ROOT / "weknora/README.md").read_text(encoding="utf-8")
    assert 'test "$(docker image inspect -f \'{{.Id}}\' "$rollback_tag")" = "$old_image"' in script
    assert script.index('verify_release_manifest "$new_release" "$release_manifest_sha256"') < script.index("assert_compose true")
    assert script.index('verify_release_env "$new_project" "$old_project"') < script.index("assert_compose true")
    assert "FRONTEND_ROLLBACK_OK_APP_AND_VOLUMES_UNTOUCHED" in script
    assert "down -v" not in script and "--volumes" not in script
    assert "compose_new up -d --no-deps app" not in script
    assert script.index("wait_frontend \"$new_image\"") < script.index('mv -Tf "$root/active-release.new.$sha"')


def test_frontend_compose_contract_rejects_driver_opts_to_host_data(tmp_path):
    line = next(line for line in upgrade.UPGRADE.splitlines() if 'config --format json | python3 -c ' in line)
    validator = line.split("python3 -c '", 1)[1].rsplit("'", 1)[0]
    names = {"app":"cnz-weknora-app", "frontend":"cnz-weknora-frontend", "docreader":"cnz-weknora-docreader", "postgres":"cnz-weknora-postgres", "redis":"cnz-weknora-redis", "ollama":"cnz-weknora-ollama"}
    services = {name:{"container_name":container} for name,container in names.items()}
    services["ollama"].update({
        "image":"ollama/ollama@sha256:b2f0122c476bc9fe7ce679d8bb4bd555351e25e2554eefb156f61cb0a89cf429",
        "environment":{"OLLAMA_HOST":"0.0.0.0:11434"},
        "healthcheck":{"test":["CMD","ollama","list"]},
        "ports":[],
        "volumes":[{"type":"volume","source":"ollama-data","target":"/root/.ollama"}],
    })
    services["app"].update({"environment":{"DISABLE_REGISTRATION":"true","OIDC_AUTH_ENABLE":"false","OIDC_AUTH_PKCE_ENABLED":"true"},"ports":[{"host_ip":"127.0.0.1","target":8080,"published":"39301"}]})
    services["frontend"]["ports"]=[{"host_ip":"127.0.0.1","target":80,"published":"18082"}]
    volumes={key:{"driver":"local"} for key in ("data-files","docreader-tmp","postgres-data","redis-data","ollama-data")}
    config={"services":services,"volumes":volumes}
    def validate(value):
        return subprocess.run([sys.executable,"-c",validator,"true"],input=json.dumps(value).encode(),capture_output=True)
    assert validate(config).returncode == 0
    pkce_disabled=json.loads(json.dumps(config))
    pkce_disabled["services"]["app"]["environment"]["OIDC_AUTH_PKCE_ENABLED"]="false"
    assert validate(pkce_disabled).returncode != 0
    malicious=json.loads(json.dumps(config))
    malicious["volumes"]["data-files"]["driver_opts"]={"type":"none","o":"bind","device":"/srv/yunan-persist/data-files"}
    assert validate(malicious).returncode != 0


def test_remote_shell_scripts_parse(tmp_path):
    for name, script in (
        ("preflight", upgrade.UPGRADE_PREFLIGHT),
        ("configure", upgrade.CONFIGURE_UPGRADE),
        ("upgrade", upgrade.UPGRADE),
    ):
        path = tmp_path / f"{name}.sh"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("script_name", ["UPGRADE_PREFLIGHT", "UPGRADE"])
def test_remote_source_fingerprint_matches_local_fingerprint(tmp_path, script_name):
    script = getattr(upgrade, script_name)
    start = script.index("fingerprint_source() {")
    marker = '\nif [ -f "$old_release/DEPLOYED_FROM_CODE" ]' if script_name == "UPGRADE_PREFLIGHT" else "\ncompose_new()"
    function = script[start:script.index(marker, start)]
    (tmp_path / "file.txt").write_text("synthetic knowledge only\n", encoding="utf-8")
    (tmp_path / ".env").write_text("PRIVATE=omitted\n", encoding="utf-8")
    result = subprocess.run(
        ["bash", "-c", function + '\nfingerprint_source "$1"', "bash", str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == upgrade.base.source_fingerprint(tmp_path)


def test_release_manifest_verifier_rejects_sidecar_or_manifest_tampering(tmp_path):
    release_manifest = upgrade.base.release_files_manifest().decode("ascii")
    assert all(hashlib.sha256((ROOT / path).read_bytes()).hexdigest() in release_manifest for path in (
        "scripts/cnz_oidc_contract.py", "weknora/docker-compose.testkb.override.yml"
    ))
    preflight_start = upgrade.UPGRADE_PREFLIGHT.index("verify_release_manifest() {")
    preflight_end = upgrade.UPGRADE_PREFLIGHT.index('\nif [ -f "$old_release/DEPLOYED_FROM_CODE" ]', preflight_start)
    switch_start = upgrade.UPGRADE.index("verify_release_manifest() {")
    switch_end = upgrade.UPGRADE.index("\nverify_release_env()", switch_start)
    verifier = upgrade.UPGRADE[switch_start:switch_end]
    assert upgrade.UPGRADE_PREFLIGHT[preflight_start:preflight_end] == verifier
    release = tmp_path / "release"
    release.mkdir()
    (release / "cnz_oidc_contract.py").write_text("safe contract\n", encoding="utf-8")
    (release / "docker-compose.testkb.override.yml").write_text("safe compose\n", encoding="utf-8")
    manifest = (
        f"{hashlib.sha256((release / 'cnz_oidc_contract.py').read_bytes()).hexdigest()}  cnz_oidc_contract.py\n"
        f"{hashlib.sha256((release / 'docker-compose.testkb.override.yml').read_bytes()).hexdigest()}  docker-compose.testkb.override.yml\n"
    )
    manifest_path = release / "CNZ_RELEASE_FILES_SHA256"
    manifest_path.write_text(manifest, encoding="ascii")
    expected = hashlib.sha256(manifest.encode("ascii")).hexdigest()

    def verify():
        script = f'release_dir="$RELEASE_DIR"; expected_manifest_sha256="$EXPECTED";\n{verifier}\nverify_release_manifest "$release_dir" "$expected_manifest_sha256"'
        return subprocess.run(["bash", "-e", "-c", script], env={**os.environ, "RELEASE_DIR": str(release), "EXPECTED": expected}, capture_output=True, text=True)

    assert verify().returncode == 0
    (release / "docker-compose.testkb.override.yml").write_text("tampered compose\n", encoding="utf-8")
    assert verify().returncode != 0
    manifest_path.write_text(manifest + "# changed\n", encoding="ascii")
    assert verify().returncode != 0


def test_release_env_is_rechecked_under_lock_for_mode_type_and_active_match(tmp_path):
    script = upgrade.UPGRADE
    start = script.index("verify_release_env() {")
    end = script.index("\ncompose_new()", start)
    verifier = script[start:end]
    active = tmp_path / "active"
    candidate = tmp_path / "candidate"
    active.mkdir()
    candidate.mkdir()
    (active / ".env").write_text("PRIVATE=synthetic\n", encoding="utf-8")
    (candidate / ".env").write_text("PRIVATE=synthetic\n", encoding="utf-8")
    (active / ".env").chmod(0o600)
    (candidate / ".env").chmod(0o600)
    stat_stub = (
        "stat() { python3 - \"$3\" <<'PY'\n"
        "import os, stat, sys\n"
        "print(format(stat.S_IMODE(os.stat(sys.argv[1]).st_mode), 'o'))\n"
        "PY\n}\n"
    )

    def verify():
        script = f'{stat_stub}candidate_project="$CANDIDATE"; active_project="$ACTIVE";\n{verifier}\nverify_release_env "$candidate_project" "$active_project"'
        return subprocess.run(["bash", "-e", "-c", script], env={**os.environ, "CANDIDATE": str(candidate), "ACTIVE": str(active)}, capture_output=True, text=True)

    assert verify().returncode == 0
    (candidate / ".env").chmod(0o644)
    assert verify().returncode != 0
    (candidate / ".env").chmod(0o600)
    (candidate / ".env").write_text("PRIVATE=changed\n", encoding="utf-8")
    (candidate / ".env").chmod(0o600)
    assert verify().returncode != 0
    (candidate / ".env").unlink()
    (candidate / ".env").symlink_to(active / ".env")
    assert verify().returncode != 0


def test_rollback_tag_guard_preserves_existing_images_on_collision(tmp_path):
    start = upgrade.UPGRADE.index('if docker image inspect "$rollback_tag"')
    end = upgrade.UPGRADE.index("\nphase=frontend_build", start)
    guard = upgrade.UPGRADE[start:end]
    docker_bin = tmp_path / "bin"
    docker_bin.mkdir()
    docker = docker_bin / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        "if [ \"$2\" = inspect ]; then [ \"$3\" != -f ] || echo \"$TAG_IMAGE\"; exit 0; fi\n"
        "[ \"$2\" != tag ] || touch \"$CALL_LOG\"\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    old_image = "sha256:" + "c" * 64
    tag = "cnz-weknora-ui:rollback-" + "b" * 40 + "-to-" + "a" * 40

    log = tmp_path / "tag-called"
    collision = subprocess.run(
        ["bash", "-e", "-c", f'old_image="$OLD_IMAGE"; rollback_tag="$ROLLBACK_TAG";\n{guard}'],
        env={**os.environ, "PATH": f"{docker_bin}:{os.environ['PATH']}", "OLD_IMAGE": old_image,
             "ROLLBACK_TAG": tag, "TAG_IMAGE": "sha256:" + "d" * 64, "CALL_LOG": str(log)},
        capture_output=True,
        text=True,
        check=False,
    )
    assert collision.returncode != 0
    assert not log.exists()


def test_success_path_bundles_preflights_transfers_and_confirms_switch(monkeypatch, tmp_path):
    sha = "a" * 40
    old_sha = "b" * 40
    old_image = "sha256:" + "c" * 64
    fingerprint = "d" * 64
    manifest_sha256 = hashlib.sha256(upgrade.base.release_files_manifest()).hexdigest()
    bundle = tmp_path / "release.tar.gz"
    bundle.write_bytes(b"synthetic bundle")
    monkeypatch.setattr(upgrade.base, "main_sha", lambda: sha)
    monkeypatch.setattr(upgrade.base, "make_bundle", lambda *_: (bundle, fingerprint))
    calls = []
    upgrade_calls = []

    def fake_remote(target, script, got_sha, timeout=300, source_fingerprint_value=None, release_manifest_sha256=None):
        calls.append((target, script, got_sha, timeout, source_fingerprint_value, release_manifest_sha256))
        if script == upgrade.UPGRADE_PREFLIGHT:
            return completed(f"UPGRADE_PREFLIGHT_OK\nOLD_SHA={old_sha}\nOLD_IMAGE={old_image}\nRELEASE_MODE=new\n")
        if script == upgrade.CONFIGURE_UPGRADE:
            return completed("FRONTEND_RELEASE_READY\n")
        return completed()

    monkeypatch.setattr(upgrade.base, "remote", fake_remote)
    def fake_upgrade(target, got_sha, got_old_sha, got_old_image, got_fingerprint, got_manifest_sha256):
        upgrade_calls.append((target, got_sha, got_old_sha, got_old_image, got_fingerprint, got_manifest_sha256))
        return completed(f"FRONTEND_UPGRADE_OK_APP_AND_VOLUMES_UNTOUCHED\nACTIVE_RELEASE={sha}\n")
    monkeypatch.setattr(upgrade, "remote_upgrade", fake_upgrade)
    monkeypatch.setattr(upgrade.base, "stream_bundle", lambda *_: completed())
    monkeypatch.setattr(upgrade.base, "cleanup_incoming", lambda *_: None)
    upgrade.upgrade("testkb", tmp_path / "unused-upstream.tar.gz")

    assert calls[0][1] == upgrade.UPGRADE_PREFLIGHT
    assert "install -d -m 0755" in calls[1][1]
    assert calls[2][1] == upgrade.CONFIGURE_UPGRADE
    assert calls[0][4:] == (fingerprint, manifest_sha256)
    assert calls[2][5] == manifest_sha256
    assert upgrade_calls == [("testkb", sha, old_sha, old_image, fingerprint, manifest_sha256)]


def test_same_main_sha_refreshes_frontend_without_replacing_release(monkeypatch, tmp_path):
    sha = "a" * 40
    old_image = "sha256:" + "c" * 64
    fingerprint = "d" * 64
    manifest_sha256 = hashlib.sha256(upgrade.base.release_files_manifest()).hexdigest()
    bundle = tmp_path / "release.tar.gz"
    bundle.write_bytes(b"synthetic bundle")
    monkeypatch.setattr(upgrade.base, "main_sha", lambda: sha)
    monkeypatch.setattr(upgrade.base, "make_bundle", lambda *_: (bundle, fingerprint))
    calls = []
    upgrade_calls = []

    def fake_remote(target, script, got_sha, timeout=300, source_fingerprint_value=None, release_manifest_sha256=None):
        calls.append((target, script, got_sha, timeout, source_fingerprint_value, release_manifest_sha256))
        if script == upgrade.UPGRADE_PREFLIGHT:
            return completed(f"UPGRADE_PREFLIGHT_OK\nOLD_SHA={sha}\nOLD_IMAGE={old_image}\nRELEASE_MODE=refresh\n")
        pytest.fail("same-SHA refresh must not create or stage a second release")

    monkeypatch.setattr(upgrade.base, "remote", fake_remote)
    monkeypatch.setattr(upgrade, "remote_upgrade", lambda *args: upgrade_calls.append(args) or completed(
        f"FRONTEND_UPGRADE_OK_APP_AND_VOLUMES_UNTOUCHED\nACTIVE_RELEASE={sha}\n"
    ))
    monkeypatch.setattr(upgrade.base, "stream_bundle", lambda *_: pytest.fail("same-SHA refresh must not transfer source"))
    monkeypatch.setattr(upgrade.base, "cleanup_incoming", lambda *_: pytest.fail("same-SHA refresh must not clean incoming source"))
    upgrade.upgrade("testkb", tmp_path / "unused-upstream.tar.gz")

    assert len(calls) == 1
    assert upgrade_calls == [("testkb", sha, sha, old_image, fingerprint, manifest_sha256)]


def test_verified_staged_release_is_reused_without_retransfer(monkeypatch, tmp_path):
    sha = "a" * 40
    old_sha = "b" * 40
    old_image = "sha256:" + "c" * 64
    fingerprint = "d" * 64
    manifest_sha256 = hashlib.sha256(upgrade.base.release_files_manifest()).hexdigest()
    bundle = tmp_path / "release.tar.gz"
    bundle.write_bytes(b"synthetic bundle")
    monkeypatch.setattr(upgrade.base, "main_sha", lambda: sha)
    monkeypatch.setattr(upgrade.base, "make_bundle", lambda *_: (bundle, fingerprint))
    calls = []
    monkeypatch.setattr(
        upgrade.base,
        "remote",
        lambda target, script, *_a, **_k: calls.append((target, script))
        or completed(
            f"UPGRADE_PREFLIGHT_OK\nOLD_SHA={old_sha}\nOLD_IMAGE={old_image}\nRELEASE_MODE=reuse\n"
        ),
    )
    upgrade_calls = []
    monkeypatch.setattr(
        upgrade,
        "remote_upgrade",
        lambda *args: upgrade_calls.append(args)
        or completed(f"FRONTEND_UPGRADE_OK_APP_AND_VOLUMES_UNTOUCHED\nACTIVE_RELEASE={sha}\n"),
    )
    monkeypatch.setattr(upgrade.base, "stream_bundle", lambda *_: pytest.fail("reuse must not retransfer source"))
    monkeypatch.setattr(upgrade.base, "cleanup_incoming", lambda *_: pytest.fail("reuse has no incoming directory"))

    upgrade.upgrade("testkb", tmp_path / "unused-upstream.tar.gz")

    assert calls == [("testkb", upgrade.UPGRADE_PREFLIGHT)]
    assert upgrade_calls == [("testkb", sha, old_sha, old_image, fingerprint, manifest_sha256)]


@pytest.mark.parametrize(
    "old_sha,release_mode",
    [("a" * 40, "new"), ("b" * 40, "refresh")],
)
def test_preflight_rejects_release_mode_that_disagrees_with_active_sha(
    monkeypatch, tmp_path, old_sha, release_mode
):
    sha = "a" * 40
    old_image = "sha256:" + "c" * 64
    bundle = tmp_path / "release.tar.gz"
    bundle.write_bytes(b"synthetic bundle")
    monkeypatch.setattr(upgrade.base, "main_sha", lambda: sha)
    monkeypatch.setattr(upgrade.base, "make_bundle", lambda *_: (bundle, "d" * 64))
    monkeypatch.setattr(
        upgrade.base,
        "remote",
        lambda *_a, **_k: completed(
            f"UPGRADE_PREFLIGHT_OK\nOLD_SHA={old_sha}\nOLD_IMAGE={old_image}\nRELEASE_MODE={release_mode}\n"
        ),
    )
    monkeypatch.setattr(upgrade.base, "stream_bundle", lambda *_: pytest.fail("invalid mode must fail before transfer"))
    with pytest.raises(RuntimeError, match="release mode does not match"):
        upgrade.upgrade("testkb", tmp_path / "unused-upstream.tar.gz")


def test_remote_upgrade_passes_each_verified_value_as_a_separate_argument(monkeypatch):
    captured = {}
    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["input"] = kwargs["input"]
        return completed()
    monkeypatch.setattr(upgrade.subprocess, "run", fake_run)
    upgrade.remote_upgrade("testkb", "a" * 40, "b" * 40, "sha256:" + "c" * 64, "d" * 64, "e" * 64)
    assert captured["args"][-5:] == ["a" * 40, "b" * 40, "sha256:" + "c" * 64, "d" * 64, "e" * 64]
    assert captured["input"] == upgrade.UPGRADE.encode()


def test_preflight_rejection_stops_before_transfer(monkeypatch, tmp_path):
    sha = "a" * 40
    fingerprint = "d" * 64
    bundle = tmp_path / "release.tar.gz"
    bundle.write_bytes(b"synthetic bundle")
    monkeypatch.setattr(upgrade.base, "main_sha", lambda: sha)
    monkeypatch.setattr(upgrade.base, "make_bundle", lambda *_: (bundle, fingerprint))
    calls = []
    monkeypatch.setattr(upgrade.base, "remote", lambda *a, **k: calls.append(a) or completed("", 1))
    monkeypatch.setattr(upgrade.base, "stream_bundle", lambda *_: pytest.fail("must not transfer"))
    with pytest.raises(RuntimeError, match="preflight rejected"):
        upgrade.upgrade("testkb", tmp_path / "unused-upstream.tar.gz")
    assert len(calls) == 1


def test_failed_transfer_cleans_only_incoming_release(monkeypatch, tmp_path):
    sha = "a" * 40
    old_sha = "b" * 40
    old_image = "sha256:" + "c" * 64
    fingerprint = "d" * 64
    bundle = tmp_path / "release.tar.gz"
    bundle.write_bytes(b"synthetic bundle")
    monkeypatch.setattr(upgrade.base, "main_sha", lambda: sha)
    monkeypatch.setattr(upgrade.base, "make_bundle", lambda *_: (bundle, fingerprint))
    outputs = [
        completed(f"UPGRADE_PREFLIGHT_OK\nOLD_SHA={old_sha}\nOLD_IMAGE={old_image}\nRELEASE_MODE=new\n"),
        completed(),
    ]
    monkeypatch.setattr(upgrade.base, "remote", lambda *a, **k: outputs.pop(0))
    monkeypatch.setattr(upgrade.base, "stream_bundle", lambda *_: completed("", 1))
    cleaned = []
    monkeypatch.setattr(upgrade.base, "cleanup_incoming", lambda *a: cleaned.append(a))
    with pytest.raises(RuntimeError, match="source transfer failed"):
        upgrade.upgrade("testkb", tmp_path / "unused-upstream.tar.gz")
    assert cleaned == [("testkb", sha)]
