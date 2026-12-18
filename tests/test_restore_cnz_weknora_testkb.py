from __future__ import annotations

import fcntl
import io
import json
import os
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest

from scripts import restore_cnz_weknora_testkb as restore
from scripts import backup_cnz_weknora_testkb as backup
from scripts.cnz_restore_compose_contract import PROJECT_RE
from scripts import cnz_volume_archive


BACKUP = "/var/backups/cnz-weknora/snapshot"
REQUEST = {"kb_id": "kb-synthetic", "knowledge_id": "kn-synthetic", "query": "合成知识检索"}


def completed(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess([], returncode, stdout.encode(), stderr.encode())


@pytest.mark.parametrize(
    ("target", "backup", "kb_id", "knowledge_id", "query", "message"),
    [
        ("other-host", BACKUP, "kb-synthetic", "kn-synthetic", "q", "authorized CNZ host alias"),
        ("yunan-101", "/var/backups/cnz-weknora/../other", "kb-synthetic", "kn-synthetic", "q", "direct child"),
        ("yunan-101", BACKUP, "bad/id", "kn-synthetic", "q", "unsupported characters"),
        ("yunan-101", BACKUP, "kb-synthetic", "kn-synthetic", "  ", "empty or too long"),
    ],
)
def test_F1_invalid_inputs_refuse_before_main_or_ssh(monkeypatch, target, backup, kb_id, knowledge_id, query, message):
    calls = []
    monkeypatch.setattr(restore.base, "main_sha", lambda: calls.append("main"))
    monkeypatch.setattr(restore.base, "remote", lambda *a, **k: calls.append("remote"))
    monkeypatch.setenv("P0_WEKNORA_API_KEY", "a-valid-synthetic-test-key")
    with pytest.raises(ValueError, match=message):
        restore.restore(target, backup, kb_id, knowledge_id, query)
    assert calls == []


def test_F1_non_main_checkout_refuses_before_remote(monkeypatch):
    calls = []
    monkeypatch.setattr(restore.base, "main_sha", lambda: (_ for _ in ()).throw(RuntimeError("F1 main only")))
    monkeypatch.setattr(restore.base, "remote", lambda *a, **k: calls.append("remote"))
    monkeypatch.setenv("P0_WEKNORA_API_KEY", "a-valid-synthetic-test-key")
    with pytest.raises(RuntimeError, match="main only"):
        restore.restore("yunan-101", BACKUP, **REQUEST)
    assert calls == []


@pytest.mark.parametrize(("date_value", "random_suffix", "valid"), [
    ("20261208t090000z", "a1b2c3d4", True),
    ("20261208T090000Z", "a1b2c3d4", False),
    ("20261208t090000z", "not-hex!", False),
])
def test_F13_generated_compose_project_name_uses_lowercase_utc_suffix(date_value, random_suffix, valid):
    script = restore.REMOTE_RESTORE
    marker = "new_restore_project_name() {"
    assert marker in script
    start = script.index(marker)
    end = script.index("\n}", start) + 2
    function = script[start:end]
    wrapper = f'''date() {{
  [[ "$1" == -u && "$2" == +%Y%m%dt%H%M%Sz ]] || {{ echo F13_BAD_DATE_FORMAT; return 92; }}
  printf '%s\\n' {date_value!r}
}}
od() {{ printf ' %s\\n' {random_suffix!r}; }}
{function}
new_restore_project_name
'''
    result = subprocess.run(["bash", "-c", wrapper], capture_output=True, text=True)
    project = result.stdout.strip()
    if valid:
        assert result.returncode == 0
        assert project == "cnz-restore-20261208t090000z-a1b2c3d4"
        assert PROJECT_RE.fullmatch(project)
        assert project == project.lower()
    else:
        assert result.returncode != 0
        assert "F13_PROJECT_NAME" in result.stdout


def test_F2_missing_api_key_refuses_before_remote(monkeypatch):
    calls = []
    monkeypatch.delenv("P0_WEKNORA_API_KEY", raising=False)
    monkeypatch.setattr(restore.base, "main_sha", lambda: calls.append("main"))
    monkeypatch.setattr(restore.base, "remote", lambda *a, **k: calls.append("remote"))
    with pytest.raises(ValueError, match="P0_WEKNORA_API_KEY"):
        restore.restore("yunan-101", BACKUP, **REQUEST)
    assert calls == []


def test_F3_backup_and_restore_source_fingerprints_match_on_files_modes_and_symlinks(tmp_path):
    from scripts import backup_cnz_weknora_testkb as backup

    tree = tmp_path / "release"
    (tree / "config").mkdir(parents=True)
    (tree / "config").chmod(0o750)
    (tree / "config" / "settings.yaml").write_text("mode: fixture\n", encoding="utf-8")
    (tree / "config" / "settings.yaml").chmod(0o640)
    (tree / ".env").write_text("secret=excluded\n", encoding="utf-8")
    (tree / "link-to-config").symlink_to("config/settings.yaml")
    scripts = []
    for source in (backup.REMOTE_BACKUP, restore.REMOTE_RESTORE):
        start = source.index("fingerprint_source() {")
        end = source.index("\n}", start) + 2
        scripts.append(source[start:end])
    fingerprints = []
    for function in scripts:
        result = subprocess.run(
            ["bash", "-c", f"{function}\nfingerprint_source \"$1\"", "fingerprint", str(tree)],
            capture_output=True, text=True,
        )
        assert result.returncode == 0, result.stderr
        fingerprints.append(result.stdout.strip())
    assert fingerprints[0] == fingerprints[1]


@pytest.mark.parametrize("failure", ["error", "cleanup", "persist", "marker", "pg_not_ready"])
def test_F8_F9_F12_remote_failures_are_sanitized(monkeypatch, failure):
    monkeypatch.setenv("P0_WEKNORA_API_KEY", "do-not-leak-this-api-key")
    monkeypatch.setattr(restore.base, "main_sha", lambda: "a" * 40)
    output, code = {
        "error": (
            "CNZ_RESTORE_DB_STEP=dump_restore\npg_restore: error: private SQL details\n"
            "CNZ_RESTORE_FAILED_PHASE=restore_database\nP0_WEKNORA_API_KEY=do-not-leak-this-api-key",
            1,
        ),
        "cleanup": ("F8_CLEANUP_INCOMPLETE\nCNZ_RESTORE_REMAINS container=private", 91),
        "persist": ("F9_PERSISTENCE_DRIFT", 91),
        "marker": ("F12_RELEASE_SOURCE_MARKER", 46),
        "pg_not_ready": ("F17_POSTGRES_SQL_NOT_READY\nFATAL: private SQL details", 71),
    }[failure]
    monkeypatch.setattr(restore.base, "remote", lambda *a, **k: completed(output, code))
    with pytest.raises(RuntimeError) as error:
        restore.restore("yunan-101", BACKUP, **REQUEST)
    assert "do-not-leak-this-api-key" not in str(error.value)
    if failure == "cleanup":
        assert "may remain" in str(error.value)
    if failure == "persist":
        assert "yunan-persist" in str(error.value)
    if failure == "marker":
        assert "source marker" in str(error.value)
    if failure == "pg_not_ready":
        assert "F17" in str(error.value)
        assert "private SQL details" not in str(error.value)
    if failure == "error":
        assert "stage restore_database" in str(error.value)
        assert "CNZ_RESTORE_DB_STEP=dump_restore" in str(error.value)
        assert "private SQL details" not in str(error.value)


def test_F15_database_failure_reports_only_allowlisted_step_markers(monkeypatch):
    monkeypatch.setenv("P0_WEKNORA_API_KEY", "do-not-leak-this-api-key")
    monkeypatch.setattr(restore.base, "main_sha", lambda: "a" * 40)
    output = (
        "CNZ_RESTORE_DB_STEP=row_count_validation\n"
        "ERROR: private row details\n"
        "CNZ_RESTORE_DB_STEP=do-not-leak-this-api-key\n"
        "F15_DO_NOT_LEAK_THIS_API_KEY\nCNZ_RESTORE_FAILED_PHASE=restore_database"
    )
    monkeypatch.setattr(restore.base, "remote", lambda *a, **k: completed(output, 1))
    with pytest.raises(RuntimeError) as error:
        restore.restore("yunan-101", BACKUP, **REQUEST)
    assert "CNZ_RESTORE_DB_STEP=row_count_validation" in str(error.value)
    assert "private row details" not in str(error.value)
    assert "do-not-leak-this-api-key" not in str(error.value)


def test_F15_api_key_that_matches_a_valid_step_name_is_not_echoed(monkeypatch):
    monkeypatch.setenv("P0_WEKNORA_API_KEY", "dump_restore")
    monkeypatch.setattr(restore.base, "main_sha", lambda: "a" * 40)
    output = (
        "CNZ_RESTORE_DB_STEP=dump_restore\n"
        "CNZ_RESTORE_FAILED_PHASE=restore_database"
    )
    monkeypatch.setattr(restore.base, "remote", lambda *a, **k: completed(output, 1))
    with pytest.raises(RuntimeError) as error:
        restore.restore("yunan-101", BACKUP, **REQUEST)
    assert "stage restore_database" in str(error.value)
    assert "dump_restore" not in str(error.value)


def test_F15_api_key_that_matches_a_valid_phase_name_is_not_echoed(monkeypatch):
    monkeypatch.setenv("P0_WEKNORA_API_KEY", "restore_database")
    monkeypatch.setattr(restore.base, "main_sha", lambda: "a" * 40)
    output = "CNZ_RESTORE_FAILED_PHASE=restore_database"
    monkeypatch.setattr(restore.base, "remote", lambda *a, **k: completed(output, 1))
    with pytest.raises(RuntimeError) as error:
        restore.restore("yunan-101", BACKUP, **REQUEST)
    assert "stage unknown" in str(error.value)
    assert "restore_database" not in str(error.value)


@pytest.mark.parametrize(
    ("marker_files", "expected", "valid"),
    [
        ((("DEPLOYED_FROM_MAIN", "a" * 40 + "\n"),), "a" * 40, True),
        ((("DEPLOYED_FROM_CODE", "a" * 40 + "\n"),), "a" * 40, True),
        ((("DEPLOYED_FROM_CODE", "b" * 40 + "\n"),), "a" * 40, False),
        ((("DEPLOYED_FROM_MAIN", "a" * 40 + "\n"), ("DEPLOYED_FROM_CODE", "a" * 40 + "\n")), "a" * 40, False),
        ((("DEPLOYED_FROM_CODE", "a" * 40 + "\nconflict\n"),), "a" * 40, False),
        ((("DEPLOYED_FROM_CODE", "a" * 40 + " conflict\n"),), "a" * 40, False),
        ((), "a" * 40, False),
    ],
)
def test_F12_release_marker_accepts_one_exact_main_or_code_marker(tmp_path, marker_files, expected, valid):
    release = tmp_path / "release"
    release.mkdir()
    for marker, content in marker_files:
        (release / marker).write_text(content, encoding="ascii")
    start = restore.REMOTE_RESTORE.index("verify_release_marker() {")
    end = restore.REMOTE_RESTORE.index("\n}", start) + 2
    function = restore.REMOTE_RESTORE[start:end]
    result = subprocess.run(
        ["bash", "-c", f'{function}\nverify_release_marker "$1" "$2"', "marker", "a" * 40, str(release)],
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is valid


def test_F12_release_marker_rejects_symlink(tmp_path):
    release = tmp_path / "release"
    release.mkdir()
    marker = tmp_path / "marker"
    marker.write_text("a" * 40 + "\n", encoding="ascii")
    (release / "DEPLOYED_FROM_CODE").symlink_to(marker)
    start = restore.REMOTE_RESTORE.index("verify_release_marker() {")
    end = restore.REMOTE_RESTORE.index("\n}", start) + 2
    function = restore.REMOTE_RESTORE[start:end]
    result = subprocess.run(
        ["bash", "-c", f'{function}\nverify_release_marker "$1" "$2"', "marker", "a" * 40, str(release)],
        capture_output=True,
        text=True,
    )
    assert result.returncode != 0


def test_success_requires_verified_and_cleaned_terminal_markers(monkeypatch, capsys):
    monkeypatch.setenv("P0_WEKNORA_API_KEY", "a-valid-synthetic-test-key")
    monkeypatch.setattr(restore.base, "main_sha", lambda: "a" * 40)
    calls = []

    def remote(target, script, backup, timeout):
        calls.append((target, backup, timeout, script))
        return completed("DATABASE_TABLE_COUNTS_OK=3\nCNZ_RESTORE_VOLUME_OK volume=data-files entries=5\nCNZ_RESTORE_VOLUME_OK volume=docreader-tmp entries=2\nCNZ_RESTORE_VOLUME_OK volume=redis-data entries=1\nCNZ_RESTORE_VOLUME_ARCHIVES_OK=3\nCNZ_RESTORE_RETRIEVAL_OK=1\nCNZ_RESTORE_VERIFIED project=cnz-restore-20261218t120000z-aabbccdd\nCNZ_RESTORE_CLEANED_OK\n")

    monkeypatch.setattr(restore.base, "remote", remote)
    assert restore.restore("yunan-101", BACKUP, **REQUEST) == 0
    assert calls[0][:3] == ("yunan-101", BACKUP, 7200)
    assert "a-valid-synthetic-test-key" not in calls[0][3]
    output = capsys.readouterr().out
    assert "CNZ_RESTORE_STAGE=verify_github_main" in output
    assert "CNZ_RESTORE_STAGE=remote_restore_started" in output
    assert "CNZ_RESTORE_CLEANED_OK services=6 database_tables=3 volume_archives=3 volume_entries=data-files:5,docreader-tmp:2,redis-data:1 synthetic_retrieval=1" in output


def test_F10_restore_summary_requires_volume_content_marker(monkeypatch):
    monkeypatch.setenv("P0_WEKNORA_API_KEY", "a-valid-synthetic-test-key")
    monkeypatch.setattr(restore.base, "main_sha", lambda: "a" * 40)
    monkeypatch.setattr(
        restore.base,
        "remote",
        lambda *a, **k: completed("DATABASE_TABLE_COUNTS_OK=3\nCNZ_RESTORE_RETRIEVAL_OK=1\nCNZ_RESTORE_VERIFIED project=cnz-restore-20261218t120000z-aabbccdd\nCNZ_RESTORE_CLEANED_OK\n"),
    )
    with pytest.raises(RuntimeError, match="F10.*volume content checks"):
        restore.restore("yunan-101", BACKUP, **REQUEST)


def test_F10_restore_summary_requires_each_volume_manifest(monkeypatch):
    monkeypatch.setenv("P0_WEKNORA_API_KEY", "a-valid-synthetic-test-key")
    monkeypatch.setattr(restore.base, "main_sha", lambda: "a" * 40)
    monkeypatch.setattr(
        restore.base,
        "remote",
        lambda *a, **k: completed(
            "DATABASE_TABLE_COUNTS_OK=3\nCNZ_RESTORE_VOLUME_OK volume=data-files entries=5\n"
            "CNZ_RESTORE_VOLUME_OK volume=redis-data entries=1\nCNZ_RESTORE_VOLUME_ARCHIVES_OK=3\n"
            "CNZ_RESTORE_RETRIEVAL_OK=1\nCNZ_RESTORE_VERIFIED project=cnz-restore-20261218t120000z-aabbccdd\nCNZ_RESTORE_CLEANED_OK\n"
        ),
    )
    with pytest.raises(RuntimeError, match="F10.*per-volume content evidence"):
        restore.restore("yunan-101", BACKUP, **REQUEST)


def test_F10_restore_summary_rejects_duplicate_volume_evidence(monkeypatch):
    monkeypatch.setenv("P0_WEKNORA_API_KEY", "a-valid-synthetic-test-key")
    monkeypatch.setattr(restore.base, "main_sha", lambda: "a" * 40)
    monkeypatch.setattr(
        restore.base,
        "remote",
        lambda *a, **k: completed(
            "DATABASE_TABLE_COUNTS_OK=3\nCNZ_RESTORE_VOLUME_OK volume=data-files entries=5\n"
            "CNZ_RESTORE_VOLUME_OK volume=data-files entries=5\n"
            "CNZ_RESTORE_VOLUME_OK volume=redis-data entries=1\nCNZ_RESTORE_VOLUME_ARCHIVES_OK=3\n"
            "CNZ_RESTORE_RETRIEVAL_OK=1\nCNZ_RESTORE_VERIFIED project=cnz-restore-20261218t120000z-aabbccdd\nCNZ_RESTORE_CLEANED_OK\n"
        ),
    )
    with pytest.raises(RuntimeError, match="F10.*per-volume content evidence"):
        restore.restore("yunan-101", BACKUP, **REQUEST)


def test_F2_F3_preflight_lock_snapshot_and_persistence_gates_precede_creation():
    script = restore.REMOTE_RESTORE
    assert script.index('flock -n 9') < script.index('sha256sum -c SHA256SUMS') < script.index('create --no-build')
    assert script.index('verify_release_marker "$source_sha" "$release"') < script.index('create --no-build --pull never')
    assert 'database-table-counts.txt' in script
    assert 'database_size_bytes' in script
    assert 'runtime_env_sha256' in script
    assert 'runtime_source_fingerprint' in script
    assert 'find "$backup" -type f ! -perm 0600' in script
    assert 'verify_release_marker "$source_sha" "$release"' in script
    assert 'project_fingerprint yunan-persist 5 3' in script
    assert 'project_fingerprint cnz-weknora 6 5' in script
    assert 'yunan-persist-app-1 yunan-persist-frontend-1 yunan-persist-docreader-1 yunan-persist-postgres-1 yunan-persist-redis-1' in script
    assert 'labeled="$(docker ps -q --no-trunc --filter \'label=com.docker.compose.project=yunan-persist\' | sort)"' in script
    assert 'test "$containers" = "$labeled"' in script
    assert 'persist_fingerprint' not in script
    assert "{{range .Mounts}}{{if eq .Type \"volume\"}}{{.Name}}" in script
    assert 'docker volume ls -q --filter "label=com.docker.compose.project=yunan-persist"' not in script


def test_F7_backup_and_restore_use_identical_machine_readable_table_counts():
    marker = "CREATE TEMP TABLE cnz_table_counts"
    backup_sql = backup.REMOTE_BACKUP.split(marker, 1)[1].split("\nSQL", 1)[0]
    restore_sql = restore.REMOTE_RESTORE.split(marker, 1)[1].split("\nSQL", 1)[0]
    assert backup_sql == restore_sql
    assert "\\gexec" not in backup.REMOTE_BACKUP
    assert "\\gexec" not in restore.REMOTE_RESTORE


@pytest.mark.parametrize(("hold_lock", "expected_code"), [(False, 0), (True, 40)])
def test_F2_deploy_lock_gate_refuses_concurrent_restore(tmp_path, hold_lock, expected_code):
    lockfile = tmp_path / ".deploy.lock"
    script = restore.REMOTE_RESTORE
    start = script.index('exec 9>>"$root/.deploy.lock"')
    end = script.index("\nphase=preflight", start)
    snippet = script[start:end]
    flock_shim = '''flock() {
  python3 -c "import fcntl; fcntl.flock(9, fcntl.LOCK_EX | fcntl.LOCK_NB)" 2>/dev/null
}
'''
    snippet = flock_shim + snippet
    command = ["bash", "-c", snippet]
    if hold_lock:
        with lockfile.open("w") as held:
            fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = subprocess.run(command, env={**os.environ, "root": str(tmp_path)}, capture_output=True, text=True)
    else:
        result = subprocess.run(command, env={**os.environ, "root": str(tmp_path)}, capture_output=True, text=True)
    assert result.returncode == expected_code
    if hold_lock:
        assert "F2_DEPLOY_LOCKED" in result.stdout


@pytest.mark.parametrize(("project_label", "running", "health", "expected"), [
    ("yunan-persist", "true", "healthy", 0),
    ("wrong-project", "true", "healthy", 1),
    ("yunan-persist", "false", "healthy", 1),
    ("yunan-persist", "true", "unhealthy", 1),
])
def test_F9_fingerprint_requires_named_persistence_containers_to_match_project_and_health(
    tmp_path, project_label, running, health, expected
):
    script = restore.REMOTE_RESTORE
    start = script.index("project_fingerprint() {")
    end = script.index("\nrestore_resources_absent() {", start)
    function = script[start:end]
    wrapper = f'''set -e
temp_dir={str(tmp_path)!r}
docker() {{
  case "$*" in
    *"ps -q --no-trunc --filter label=com.docker.compose.project=yunan-persist"*)
      for name in yunan-persist-app-1 yunan-persist-frontend-1 yunan-persist-docreader-1 yunan-persist-postgres-1 yunan-persist-redis-1; do printf 'id-%s\\n' "$name"; done ;;
    *"ps -q --filter label=com.docker.compose.project=yunan-persist"*)
      for name in yunan-persist-app-1 yunan-persist-frontend-1 yunan-persist-docreader-1 yunan-persist-postgres-1 yunan-persist-redis-1; do printf 'id-%s\\n' "$name" | cut -c1-12; done ;;
    *"com.docker.compose.project"*) printf '%s\\n' "{project_label}" ;;
    *"{{.State.Running}}"*) printf '%s\\n' "{running}" ;;
    *"{{.State.Health.Status}}"*) printf '%s\\n' "{health}" ;;
    *"{{.Name}}|{{.Id}}"*) name="${{@: -1}}"; printf '/%s|id-%s|running|healthy|\\n' "$name" "$name" ;;
    *"{{.Id}}"*) printf 'id-%s\\n' "${{@: -1}}" ;;
    *"{{range .Mounts}}"*) printf '\\n' ;;
    *) return 2 ;;
  esac
}}
{function}
set +e
fingerprint="$(project_fingerprint yunan-persist 5 0)"
exit $?
'''
    result = subprocess.run(["bash", "-c", wrapper], capture_output=True, text=True)
    assert (result.returncode != 0) is bool(expected)


@pytest.mark.parametrize("fail_at", [
    "none", "ps", "health", "health-partial", "label-partial", "running-partial",
    "replace-container", "replace-volume", "wrong-volume-project", "container-row", "mounts", "volume-inspect",
])
def test_F14_cnz_fingerprint_keeps_frontend_without_health_state_and_fails_closed(tmp_path, fail_at):
    script = restore.REMOTE_RESTORE
    start = script.index("project_fingerprint() {")
    end = script.index("\nrestore_resources_absent() {", start)
    function = script[start:end]
    wrapper = f'''set -Eeuo pipefail
temp_dir={str(tmp_path)!r}
FAIL_AT={fail_at!r}
docker() {{
  case "$*" in
    *"ps -q --filter label=com.docker.compose.project=cnz-weknora"*)
      [ "$FAIL_AT" != ps ] || return 2
      for service in app frontend docreader postgres redis ollama; do
        [ "$FAIL_AT" != replace-container ] || [ "$service" != frontend ] || service=intruder
        printf 'id-%s\\n' "$service"
      done ;;
    *"ps -q --no-trunc --filter label=com.docker.compose.project=cnz-weknora"*)
      [ "$FAIL_AT" != ps ] || return 2
      for service in app frontend docreader postgres redis ollama; do
        [ "$FAIL_AT" != replace-container ] || [ "$service" != frontend ] || service=intruder
        printf 'id-%s\\n' "$service"
      done ;;
    *"{{.State.Health.Status}}"*)
      name="${{@: -1}}"; [ "$FAIL_AT" != health ] || return 2; [ "$name" != cnz-weknora-frontend ] || return 2
      if [ "$FAIL_AT" = health-partial ]; then printf 'healthy\\n'; return 2; fi
      printf 'healthy\\n' ;;
    *"{{.State.Running}}"*)
      if [ "$FAIL_AT" = running-partial ]; then printf 'true\\n'; return 2; fi
      printf 'true\\n' ;;
    *"com.docker.compose.volume"*)
      [ "$FAIL_AT" != volume-inspect ] || return 2
      name="${{@: -1}}"
      if [ "$FAIL_AT" = wrong-volume-project ]; then printf 'wrong-project|%s\\n' "$name"; else printf 'cnz-weknora|%s\\n' "$name"; fi ;;
    *"volume inspect"*) [ "$FAIL_AT" != volume-inspect ] || return 2; name="${{@: -1}}"; printf '%s|local|/mnt/%s|cnz-weknora|%s\\n' "$name" "$name" "$name" ;;
    *"com.docker.compose.project"*)
      if [ "$FAIL_AT" = label-partial ]; then printf 'cnz-weknora\\n'; return 2; fi
      printf 'cnz-weknora\\n' ;;
    *"Name"*".Id"*".State.Status"*)
      [ "$FAIL_AT" != container-row ] || return 2
      id="${{@: -1}}"
      [[ "$*" != *".State.Health"* || "$id" != id-frontend ]] || {{ echo missing-health-field >&2; return 2; }}
      printf '/cnz-weknora-%s|%s|running|volume\\n' "${{id#id-}}" "$id" ;;
    *"{{range .Mounts}}"*)
      [ "$FAIL_AT" != mounts ] || return 2
      id="${{@: -1}}"
      case "$id" in
        id-app) [ "$FAIL_AT" != replace-volume ] || printf 'replacement-volume\\n'; [ "$FAIL_AT" = replace-volume ] || printf 'data-files\\n' ;;
        id-docreader) printf 'docreader-tmp\\n' ;;
        id-frontend) : ;;
        id-postgres) printf 'postgres-data\\n' ;;
        id-redis) printf 'redis-data\\n' ;;
        id-ollama) printf 'ollama-data\\n' ;;
      esac ;;
    *"{{.Id}}"*) name="${{@: -1}}"; printf 'id-%s\\n' "${{name#cnz-weknora-}}" ;;
    *) return 2 ;;
  esac
}}
{function}
fingerprint="$(project_fingerprint cnz-weknora 6 5)" || status=$?
if [ "$FAIL_AT" = none ]; then
  test -n "$fingerprint"
  grep -q '/cnz-weknora-frontend|id-frontend|running|' "$temp_dir/cnz-weknora-containers.txt"
else
  test "${{status:-0}}" -ne 0
  test -z "$fingerprint"
fi
'''
    result = subprocess.run(["bash", "-c", wrapper], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "missing-health-field" not in result.stderr


def test_F4_F5_compose_and_archive_contract_run_before_any_resource_creation():
    script = restore.REMOTE_RESTORE
    assert script.index('python3 "$contract_source"') < script.index('create --no-build')
    assert script.index('module.validate_archive(str(path))') < script.index('create --no-build')
    assert script.index('phase=archive_preflight') < script.index('create --no-build')
    assert script.index('required = expanded + database + dump + 4294967296') < script.index('create --no-build')
    assert 'docker info --format' in script
    assert 'df -Pk "$docker_root"' in script
    assert 'df -Pk "$backup"' in script
    assert 'df -Pk "$temp_dir"' in script
    assert 'F5_DISK_SPACE' in script
    assert '__VOLUME_VERIFIER_B64__' in script
    assert 'module.validate_archive' in script
    assert 'network none' in script


def _archive_bytes(entries):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        root = tarfile.TarInfo("./")
        root.type = tarfile.DIRTYPE
        archive.addfile(root)
        for kind, name, value in entries:
            member = tarfile.TarInfo(name)
            if kind == "file":
                content = value
                member.size = len(content)
                archive.addfile(member, io.BytesIO(content))
            elif kind == "symlink":
                member.type = tarfile.SYMTYPE
                member.linkname = value
                archive.addfile(member)
            elif kind == "hardlink":
                member.type = tarfile.LNKTYPE
                member.linkname = value
                archive.addfile(member)
            elif kind == "directory":
                member.type = tarfile.DIRTYPE
                archive.addfile(member)
            else:
                member.type = tarfile.FIFOTYPE
                archive.addfile(member)
    return stream.getvalue()


def test_F5_accepts_only_internal_direct_symlinks_and_counts_regular_data(tmp_path):
    source = tmp_path / "safe.tar.gz"
    source.write_bytes(_archive_bytes([
        ("directory", "cache", ""),
        ("directory", "cache/models", ""),
        ("file", "model.bin", b"1234"),
        ("symlink", "cache/models/current", "../../model.bin"),
    ]))
    assert cnz_volume_archive.validate_archive(str(source)) == 4


@pytest.mark.parametrize("case", [
    "member_traversal", "member_absolute", "duplicate_normalized", "absolute_link", "escaping_link",
    "dangling_link", "link_chain", "member_under_link", "member_under_link_after_child",
    "non_directory_ancestor", "hardlink", "special",
])
def test_F5_rejects_unsafe_archive_members_and_symlink_relationships(tmp_path, case):
    if case == "member_traversal":
        entries = [("file", "../../outside", b"x")]
    elif case == "member_absolute":
        entries = [("file", "/absolute/path", b"x")]
    elif case == "duplicate_normalized":
        entries = [("file", "same.txt", b"x"), ("file", "./same.txt", b"y")]
    elif case == "absolute_link":
        entries = [("file", "target", b"x"), ("symlink", "link", "/target")]
    elif case == "escaping_link":
        entries = [("symlink", "dir/link", "../../../outside")]
    elif case == "dangling_link":
        entries = [("symlink", "link", "missing")]
    elif case == "link_chain":
        entries = [
            ("file", "target", b"x"),
            ("symlink", "first", "second"),
            ("symlink", "second", "target"),
        ]
    elif case == "member_under_link":
        entries = [
            ("file", "target", b"x"),
            ("symlink", "link", "target"),
            ("file", "link/child", b"y"),
        ]
    elif case == "member_under_link_after_child":
        entries = [
            ("file", "target", b"x"),
            ("file", "link/child", b"y"),
            ("symlink", "link", "target"),
        ]
    elif case == "non_directory_ancestor":
        entries = [("file", "ancestor", b"x"), ("file", "ancestor/child", b"y")]
    elif case == "hardlink":
        entries = [("file", "target", b"x"), ("hardlink", "alias", "target")]
    else:
        entries = [("special", "pipe", "")]
    source = tmp_path / f"{case}.tar.gz"
    source.write_bytes(_archive_bytes(entries))
    with pytest.raises((ValueError, tarfile.TarError)):
        cnz_volume_archive.validate_archive(str(source))


@pytest.mark.parametrize(("expanded", "docker_kib", "backup_kib", "temp_kib", "expected_code"), [
    (2**63, 2**53, 2**20, 2**20, 51),
    (100, 2**32, 2**20, 2**20, 0),
    (100, 2**32, 1, 2**20, 51),
    (100, 2**32, 2**20, 1, 51),
])
def test_F5_disk_gate_uses_arbitrary_precision_and_checks_all_filesystems(expanded, docker_kib, backup_kib, temp_kib, expected_code):
    script = restore.REMOTE_RESTORE
    marker = 'python3 - "$expanded_bytes" "$database_size_bytes" "$dump_bytes" "$docker_root_available_kib" "$backup_available_kib" "$temp_available_kib" <<\'PY\'\n'
    start = script.index(marker) + len(marker)
    end = script.index("\nPY\n\nphase=render_compose", start)
    gate = script[start:end]
    result = subprocess.run(
        ["python3", "-c", gate, str(expanded), "0", "0", str(docker_kib), str(backup_kib), str(temp_kib)],
        capture_output=True, text=True,
    )
    assert result.returncode == expected_code
    if expected_code:
        assert "F5_DISK_SPACE" in result.stdout


def test_F5_uses_configured_docker_root_and_refuses_discovery_failure(tmp_path):
    script = restore.REMOTE_RESTORE
    start = script.index('if ! docker_root="$(docker info --format')
    end = script.index('\nphase=render_compose', start)
    preflight = script[start:end]
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker_root = tmp_path / "custom-docker"
    docker_root.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        '#!/bin/sh\n[ "$1" = info ] || exit 9\n[ "${DOCKER_FAIL:-0}" = 0 ] || exit 8\n'
        'if [ "${DOCKER_EMPTY:-0}" = 1 ]; then printf "\\n"; else printf "%s\\n" "${DOCKER_ROOT:-/mnt/custom-docker}"; fi\n',
        encoding="utf-8",
    )
    docker.chmod(0o755)
    df = bin_dir / "df"
    df.write_text(
        '#!/bin/sh\n[ "${DF_FAIL:-0}" = 0 ] || exit 8\n'
        '[ "${DF_BAD:-0}" = 0 ] || { printf "bad output\\n"; exit 0; }\n'
        'printf "%s\\n" "$*" >> "$DF_CALLS"\n'
        'printf "Filesystem 1024-blocks Used Available Capacity Mounted on\\nmock 99999999 1 99999998 1%% /mock\\n"\n',
        encoding="utf-8",
    )
    df.chmod(0o755)
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "DF_CALLS": str(tmp_path / "df-calls"),
        "DOCKER_ROOT": str(docker_root),
    }
    wrapper = 'set -Eeuo pipefail\nbackup="$1"; temp_dir="$2"; expanded_bytes=1; database_size_bytes=1; dump_bytes=1\n' + preflight
    result = subprocess.run(["bash", "-c", wrapper, "disk", str(tmp_path), str(tmp_path)], env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert str(docker_root) in (tmp_path / "df-calls").read_text(encoding="utf-8")
    failed = subprocess.run(
        ["bash", "-c", wrapper, "disk", str(tmp_path), str(tmp_path)],
        env={**env, "DOCKER_FAIL": "1"}, capture_output=True, text=True,
    )
    assert failed.returncode == 50
    assert "F5_DOCKER_ROOT_INVALID" in failed.stdout
    for invalid_root in ("", "relative-root", str(tmp_path / "missing-root")):
        invalid = subprocess.run(
            ["bash", "-c", wrapper, "disk", str(tmp_path), str(tmp_path)],
            env={**env, "DOCKER_ROOT": invalid_root, "DOCKER_EMPTY": "1" if invalid_root == "" else "0"},
            capture_output=True, text=True,
        )
        assert invalid.returncode == 50
        assert "F5_DOCKER_ROOT_INVALID" in invalid.stdout
    for df_env, expected_error in (({"DF_FAIL": "1"}, ""), ({"DF_BAD": "1"}, "F5_DISK_SPACE_INVALID")):
        invalid_df = subprocess.run(
            ["bash", "-c", wrapper, "disk", str(tmp_path), str(tmp_path)],
            env={**env, **df_env}, capture_output=True, text=True,
        )
        assert invalid_df.returncode != 0
        if expected_error:
            assert expected_error in invalid_df.stderr


def test_F6_created_image_identity_is_checked_before_starting_any_service():
    script = restore.REMOTE_RESTORE
    created = script.index('create --no-build --pull never')
    image_check = script.index('actual="$(docker inspect -f \'{{.Image}}\' "$container")"')
    start = script.index('docker start "$restore_project-postgres"')
    assert created < image_check < start
    assert '--no-build --pull never' in script


def test_F6_created_image_mismatch_stops_before_any_restore_archive_step():
    script = restore.REMOTE_RESTORE
    created = script.index("created=1")
    start = script.index("for service in app frontend docreader postgres redis ollama; do", created)
    end = script.index("\nphase=restore_archives", start)
    gate = script[start:end]
    wrapper = f'''set -e
docker() {{
  case "$*" in
    *"cnz.restore.expected_image_id"*) printf 'sha256:%064d\\n' 1 ;;
    *"{{.Image}}"*) printf 'sha256:%064d\\n' 2 ;;
    *) return 2 ;;
  esac
}}
{gate}
'''
    result = subprocess.run(["bash", "-c", wrapper], capture_output=True, text=True)
    assert result.returncode == 61
    assert "F6_IMAGE_ID" in result.stdout


def test_F6_restore_uses_immutable_snapshot_digests_without_mutable_tags():
    script = restore.REMOTE_RESTORE
    contract = (Path(restore.__file__).parent / "cnz_restore_compose_contract.py").read_text(encoding="utf-8")
    assert '--image-ids "$temp_dir/image-ids.json"' in script
    assert "docker image inspect -f '{{.Id}}' \"$expected_image_id\"" in script
    assert "RepoDigests" in contract
    assert 'service["image"] = verified_image_refs[name]' in contract
    assert 'pull_policy"] = "never"' in contract
    assert "docker image tag" not in script
    assert "docker image rm" not in script


def test_F7_api_key_tmpfs_lifecycle_and_non_tmpfs_rejection(tmp_path):
    script = restore.REMOTE_RESTORE
    start = script.index('test "$(findmnt -n -o FSTYPE -T /dev/shm)" = tmpfs')
    setup_end = script.index("\nprintf '%s' '__RETRIEVAL_REQUEST_B64__'", start)
    setup = script[start:setup_end]
    rejected = subprocess.run(["bash", "-c", 'set -e; findmnt() { echo ext4; }; mktemp() { echo unexpected >&2; return 91; }; ' + setup], capture_output=True, text=True)
    assert rejected.returncode == 62 and "F7_API_KEY_TMPFS" in rejected.stdout
    setup = setup.replace("/dev/shm", str(tmp_path)).replace("__API_KEY_B64__", "c3ludGhldGljLWtleQ==")
    created = subprocess.run(["bash", "-c", 'set -e; findmnt() { echo tmpfs; }; ' + setup + '; printf "%s\n" "$api_key_file"'], capture_output=True, text=True)
    assert created.returncode == 0
    key_file = Path(created.stdout.splitlines()[-1])
    assert stat.S_IMODE(key_file.stat().st_mode) == 0o600 and key_file.read_text() == "synthetic-key"
    cleanup_start = script.index('if [ -n "$api_key_file" ]; then\n')
    cleanup_end = script.index('  if [ "$clean" -ne 0 ]; then', cleanup_start)
    cleanup = script[cleanup_start:cleanup_end]
    removed = subprocess.run(["bash", "-c", f'api_key_file={str(key_file)!r}; clean=0\n{cleanup}\ntest "$clean" -eq 0'], capture_output=True, text=True)
    assert removed.returncode == 0 and not key_file.exists()
    assert '--mount "type=bind,source=$api_key_file,target=/run/api-key,readonly"' in script


def test_F7_database_and_single_knowledge_retrieval_gates_are_required():
    script = restore.REMOTE_RESTORE
    assert 'verify_database_table_counts' in script
    assert '"knowledge_ids": [request["knowledge_id"]]' in script
    assert 'request["knowledge_id"]' in script
    assert 'CNZ_RESTORE_RETRIEVAL_OK=1' in script
    assert 'localhost:8080/health' in script
    assert 'http://127.0.0.1/' in script
    assert 'http://app:8080/health' not in script


def _volume_tar(
    members: dict[str, bytes], *, unsafe: bool = False, links: dict[str, str] | None = None
) -> bytes:
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w:gz") as archive:
        root = tarfile.TarInfo("./")
        root.type = tarfile.DIRTYPE
        archive.addfile(root)
        for name, content in members.items():
            member = tarfile.TarInfo("../outside" if unsafe else name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
        for name, linkname in (links or {}).items():
            member = tarfile.TarInfo(name)
            member.type = tarfile.SYMTYPE
            member.linkname = linkname
            archive.addfile(member)
    return stream.getvalue()


@pytest.mark.parametrize(("expected", "restored", "result", "marker"), [
    ({"a.txt": b"synthetic"}, {"a.txt": b"synthetic"}, 0, "CNZ_VOLUME_CONTENTS_OK entries=2"),
    ({"a.txt": b"synthetic"}, {"a.txt": b"changed"}, 1, "changed=1"),
    ({"a.txt": b"synthetic"}, {"extra.txt": b"synthetic"}, 1, "missing=1 extra=1"),
    ({"a.txt": b"synthetic"}, {}, 1, "missing=1 extra=0"),
    ({}, {"extra.txt": b"synthetic"}, 1, "missing=0 extra=1"),
])
def test_F10_volume_archive_manifest_detects_changed_missing_and_extra_files(
    tmp_path, capsys, expected, restored, result, marker
):
    source = tmp_path / "source.tar.gz"
    source.write_bytes(_volume_tar(expected))
    actual = io.BytesIO(_volume_tar(restored))
    assert cnz_volume_archive.verify(str(source), actual) == result
    output = capsys.readouterr()
    assert marker in (output.out if result == 0 else output.err)


@pytest.mark.parametrize(("actual_links", "result", "marker"), [
    ({"links/current": "../data/file"}, 0, "CNZ_VOLUME_CONTENTS_OK"),
    ({"links/current": "../data/other"}, 1, "changed=1"),
    ({}, 1, "missing=1 extra=0"),
    ({"links/current": "../data/file", "links/extra": "../data/other"}, 1, "missing=0 extra=1"),
])
def test_F10_volume_manifest_compares_symlink_targets_and_presence(
    tmp_path, capsys, actual_links, result, marker
):
    files = {"data/file": b"one", "data/other": b"two"}
    expected = _volume_tar(files, links={"links/current": "../data/file"})
    actual = _volume_tar(files, links=actual_links)
    source = tmp_path / "source-links.tar.gz"
    source.write_bytes(expected)
    assert cnz_volume_archive.verify(str(source), io.BytesIO(actual)) == result
    output = capsys.readouterr()
    assert marker in (output.out if result == 0 else output.err)


@pytest.mark.parametrize("archive", [b"not-a-tar", _volume_tar({"x": b"bad"}, unsafe=True), _volume_tar({"x": b"truncated"})[:-24]])
def test_F10_invalid_or_unsafe_volume_archive_fails_closed(tmp_path, capsys, archive):
    source = tmp_path / "source.tar.gz"
    source.write_bytes(archive)
    assert cnz_volume_archive.verify(str(source), io.BytesIO(archive)) == 1
    assert "CNZ_VOLUME_CONTENTS_INVALID" in capsys.readouterr().err


def test_F10_duplicate_volume_archive_paths_fail_closed(tmp_path, capsys):
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        for payload in (b"one", b"two"):
            member = tarfile.TarInfo("same.txt")
            member.size = len(payload)
            tar.addfile(member, io.BytesIO(payload))
    source = tmp_path / "duplicate.tar.gz"
    source.write_bytes(archive.getvalue())
    assert cnz_volume_archive.verify(str(source), io.BytesIO(archive.getvalue())) == 1
    assert "duplicate path" in capsys.readouterr().err


@pytest.mark.parametrize(("member_type", "name", "linkname"), [
    (tarfile.LNKTYPE, "hardlink", "target"),
    (tarfile.FIFOTYPE, "pipe", ""),
    (tarfile.REGTYPE, "/absolute/path", ""),
])
def test_F10_special_or_absolute_volume_members_fail_closed(tmp_path, capsys, member_type, name, linkname):
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode="w:gz") as tar:
        member = tarfile.TarInfo(name)
        member.type = member_type
        member.linkname = linkname
        tar.addfile(member)
    source = tmp_path / "unsafe.tar.gz"
    source.write_bytes(archive.getvalue())
    assert cnz_volume_archive.verify(str(source), io.BytesIO(archive.getvalue())) == 1
    assert "CNZ_VOLUME_CONTENTS_INVALID" in capsys.readouterr().err


def test_F10_volume_verification_precedes_database_and_service_start():
    script = restore.REMOTE_RESTORE
    assert "F10 restored file/Redis/Ollama volume content or symlink target differs" in restore.__doc__
    assert "__VOLUME_VERIFIER_B64__" in script
    assert script.count("verify_restored_volume ") == 4
    assert script.index("verify_restored_volume app data-files") < script.index("docker start \"$restore_project-postgres\"")
    assert script.index("verify_restored_volume redis redis-data") < script.index("docker start \"$restore_project-postgres\"")


@pytest.mark.parametrize(("restored", "docker_exit", "expected_code", "expected_marker"), [
    ({"file.txt": b"same"}, 0, 0, "CNZ_RESTORE_VOLUME_OK volume=data-files entries=2"),
    ({"file.txt": b"changed"}, 0, 1, "CNZ_VOLUME_CONTENTS_MISMATCH"),
    # A successful tar stream is insufficient if docker reports a helper failure.
    ({"file.txt": b"same"}, 73, 73, None),
])
def test_F10_remote_volume_function_propagates_stream_verifier_result(
    tmp_path, restored, docker_exit, expected_code, expected_marker
):
    script = restore.REMOTE_RESTORE
    shell_setup = script.splitlines()[0]
    start = script.index("verify_restored_volume() {")
    end = script.index("\n}\nrestore_archive app data-files", start) + 2
    function = script[start:end]
    source_archive = tmp_path / "files.tar.gz"
    source_archive.write_bytes(_volume_tar({"file.txt": b"same"}))
    restored_archive = tmp_path / "restored.tar.gz"
    restored_archive.write_bytes(_volume_tar(restored))
    wrapper = f'''{shell_setup}
volume_verifier={str(Path(cnz_volume_archive.__file__))!r}
backup={str(tmp_path)!r}
restore_project=restore-test
RESTORED_ARCHIVE={str(restored_archive)!r}
DOCKER_EXIT={docker_exit}
docker() {{
  case "$*" in
    *"inspect -f"*) printf 'synthetic-image\\n' ;;
    *"run --rm"*) cat "$RESTORED_ARCHIVE"; return "$DOCKER_EXIT" ;;
    *) return 2 ;;
  esac
}}
{function}
verify_restored_volume app data-files files.tar.gz
'''
    result = subprocess.run(["bash", "-c", wrapper], capture_output=True, text=True)
    assert result.returncode == expected_code
    if expected_marker is not None:
        assert expected_marker in (result.stdout if expected_code == 0 else result.stderr)
    if docker_exit:
        assert "CNZ_RESTORE_VOLUME_OK" not in result.stdout


@pytest.mark.parametrize(("response", "expected_code"), [
    ({"data": [{"knowledge_id": "kn-synthetic", "content": "合成内容"}]}, 0),
    ({"data": [{"knowledge_id": "other", "content": "错误知识"}]}, 1),
    ({"data": [{"knowledge_id": "kn-synthetic", "content": ""}]}, 1),
])
def test_F7_retrieval_assertion_requires_matching_nonempty_synthetic_knowledge(tmp_path, response, expected_code):
    script = restore.REMOTE_RESTORE
    marker = 'python3 - "$temp_dir/search-response.json" "$temp_dir/retrieval-request.json" <<\'PY\'\n'
    start = script.index(marker) + len(marker)
    end = script.index("\nPY\npersist_after=", start)
    verifier = script[start:end]
    response_path = tmp_path / "response.json"
    request_path = tmp_path / "request.json"
    response_path.write_text(json.dumps(response), encoding="utf-8")
    request_path.write_text(json.dumps(REQUEST), encoding="utf-8")
    result = subprocess.run(
        ["python3", "-c", verifier, str(response_path), str(request_path)],
        capture_output=True, text=True,
    )
    assert result.returncode == expected_code
    if expected_code == 0:
        assert "CNZ_RESTORE_RETRIEVAL_OK=1" in result.stdout


def test_F8_F9_cleanup_is_label_scoped_and_checks_both_stacks_afterward():
    script = restore.REMOTE_RESTORE
    assert 'label=cnz.restore.project=$restore_project' in script
    assert 'restore_resources_absent' in script
    assert 'F8_CLEANUP_INCOMPLETE' in script
    assert 'F9_PERSISTENCE_DRIFT' in script
    assert 'F9_SOURCE_STACK_DRIFT' in script
    assert "trap 'exit 129' HUP" in script
    assert 'docker compose down' not in script
    assert 'down -v' not in script


@pytest.mark.parametrize(("kind", "resource_label", "fail_query", "partial", "expected_code", "expected_removal"), [
    (kind, "restore-x", "", "no", 0, {"container": "container1", "volume": "volume1", "network": "network1"}[kind])
    for kind in ("container", "volume", "network")
] + [(kind, "other-project", "", "no", 1, "") for kind in ("container", "volume", "network")]
  + [("none", "restore-x", query, "no", 1, "") for query in ("ps", "volume", "network")]
  + [("volume", "restore-x", "ps", "no", 1, "volume1")]
  + [("container", "restore-x", "ps", "yes", 1, "container1")])
def test_F8_cleanup_removes_only_resources_with_this_restore_label(
    tmp_path, kind, resource_label, fail_query, partial, expected_code, expected_removal
):
    script = restore.REMOTE_RESTORE
    start = script.index("cleanup_restore_resources() {")
    end = script.index("\non_exit() {", start)
    function = script[start:end]
    removed = tmp_path / "removed.txt"
    wrapper = f'''set -e
restore_project=restore-x
REMOVED={str(removed)!r}
KIND={kind!r}
FAIL_QUERY={fail_query!r}
PARTIAL={partial!r}
docker() {{
  case "$*" in
    *"ps -aq --filter label=cnz.restore.project=restore-x"*)
      if [ "$FAIL_QUERY" = ps ]; then
        if [ "$PARTIAL" = yes ] && [ "$KIND" = container ]; then printf 'container1\\n'; fi
        return 2
      fi
      [ "$KIND" != container ] || printf 'container1\\n'
      return 0 ;;
    *"volume ls -q --filter label=cnz.restore.project=restore-x"*)
      if [ "$FAIL_QUERY" = volume ]; then
        if [ "$PARTIAL" = yes ] && [ "$KIND" = volume ]; then printf 'volume1\\n'; fi
        return 2
      fi
      [ "$KIND" != volume ] || printf 'volume1\\n'
      return 0 ;;
    *"network ls -q --filter label=cnz.restore.project=restore-x"*)
      if [ "$FAIL_QUERY" = network ]; then
        if [ "$PARTIAL" = yes ] && [ "$KIND" = network ]; then printf 'network1\\n'; fi
        return 2
      fi
      [ "$KIND" != network ] || printf 'network1\\n'
      return 0 ;;
    *"volume inspect"*"volume1"*) printf '%s\\n' "{resource_label}" ;;
    *"network inspect"*"network1"*) printf '%s\\n' "{resource_label}" ;;
    *"inspect"*"cnz.restore.project"*"container1"*) printf '%s\\n' "{resource_label}" ;;
    *"rm -f container1"*) printf 'container1\\n' >> "$REMOVED" ;;
    *"volume rm volume1"*) printf 'volume1\\n' >> "$REMOVED" ;;
    *"network rm network1"*) printf 'network1\\n' >> "$REMOVED" ;;
    *) return 2 ;;
  esac
}}
{function}
cleanup_restore_resources
'''
    result = subprocess.run(["bash", "-c", wrapper], capture_output=True, text=True)
    assert result.returncode == expected_code
    if expected_removal:
        assert removed.exists()
        assert removed.read_text() == expected_removal + "\n"
    else:
        assert not removed.exists()


@pytest.mark.parametrize("failed_query", ["ps", "volume", "network"])
def test_F8_cleanup_readback_query_failure_does_not_claim_resources_absent(tmp_path, failed_query):
    script = restore.REMOTE_RESTORE
    start = script.index("restore_resources_absent() {")
    end = script.index("\ncleanup_restore_resources() {", start)
    function = script[start:end]
    wrapper = f'''restore_project=restore-x
FAILED_QUERY={failed_query!r}
docker() {{
  case "$*" in
    *"ps -aq"*) [ "$FAILED_QUERY" != ps ] ;;
    *"volume ls -q"*) [ "$FAILED_QUERY" != volume ] ;;
    *"network ls -q"*) [ "$FAILED_QUERY" != network ] ;;
    *) return 2 ;;
  esac
}}
{function}
restore_resources_absent || exit 17
'''
    result = subprocess.run(["bash", "-c", wrapper], capture_output=True, text=True)
    assert result.returncode == 17


def test_F8_exit_trap_reports_cleanup_query_failure_without_success_marker():
    script = restore.REMOTE_RESTORE
    start = script.index("on_exit() {")
    end = script.index("\ntrap on_exit EXIT", start)
    function = script[start:end]
    wrapper = f'''phase=verified
restore_project=restore-x
temp_dir=""
persist_before=""
cleanup_restore_resources() {{ return 1; }}
restore_resources_absent() {{ return 1; }}
docker() {{ return 0; }}
{function}
on_exit
'''
    result = subprocess.run(["bash", "-c", wrapper], capture_output=True, text=True)
    assert result.returncode == 91
    assert "F8_CLEANUP_INCOMPLETE" in result.stdout
    assert "CNZ_RESTORE_CLEANED_OK" not in result.stdout


def test_remote_script_parses_and_contains_no_literal_secret(tmp_path):
    script = restore.build_remote_script("fake-secret-123456", REQUEST, b"# contract stub\n")
    path = tmp_path / "restore.sh"
    path.write_text(script, encoding="utf-8")
    result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert "fake-secret-123456" not in script
    assert "__CONTRACT_SOURCE_B64__" not in script
    assert "__VOLUME_VERIFIER_B64__" not in script
    assert "__API_KEY_B64__" not in script
    assert "__RETRIEVAL_REQUEST_B64__" not in script


def test_F16_pg_restore_consumes_archive_from_stdin_without_dash_filename():
    script = restore.REMOTE_RESTORE
    command = 'pg_restore --exit-on-error --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"'
    assert command in script
    assert command + " -' < \"$backup/database.dump\"" not in script


def _run_postgres_readiness_function(tmp_path, *, successes_before_ready, include_restore_gate=False):
    script = restore.REMOTE_RESTORE
    start = script.index("wait_for_postgres_sql() {")
    end = script.index("\n}", start) + 2
    function = script[start:end]
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    attempts_file = tmp_path / "attempts"
    commands_file = tmp_path / "commands"
    docker = fake_bin / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        f"printf '%s\\n' \"$*\" >> '{commands_file}'\n"
        f"count=$(cat '{attempts_file}' 2>/dev/null || printf 0)\n"
        "count=$((count + 1))\n"
        f"printf '%s' \"$count\" > '{attempts_file}'\n"
        f"if [ \"$count\" -gt {successes_before_ready} ]; then printf 1; exit 0; fi\n"
        "exit 1\n",
        encoding="ascii",
    )
    docker.chmod(0o700)
    sleep = fake_bin / "sleep"
    sleep.write_text("#!/bin/sh\nexit 0\n", encoding="ascii")
    sleep.chmod(0o700)
    invocation = "wait_for_postgres_sql 5 0"
    if include_restore_gate:
        gate_start = script.index("if wait_for_postgres_sql 90 2; then")
        restore_start = script.index(
            'docker exec -i "$restore_project-postgres" sh -c '
            "'PGPASSWORD=\"$POSTGRES_PASSWORD\" pg_restore",
            gate_start,
        )
        restore_end = script.index("\n", restore_start)
        invocation = script[gate_start:restore_end]
    result = subprocess.run(
        ["bash", "-c", f'{function}\nrestore_project=cnz-restore-test\n{invocation}'],
        env={"PATH": f"{fake_bin}:{os.environ.get('PATH', os.defpath)}",
             "ATTEMPTS_FILE": str(attempts_file)},
        capture_output=True,
        text=True,
    )
    commands = commands_file.read_text(encoding="ascii")
    return result, int(attempts_file.read_text(encoding="ascii")), commands


def test_F17_postgres_readiness_retries_until_authenticated_tcp_query_succeeds(tmp_path):
    result, attempts, _ = _run_postgres_readiness_function(tmp_path, successes_before_ready=2)
    assert result.returncode == 0
    assert attempts == 3
    assert '-h 127.0.0.1' in restore.REMOTE_RESTORE
    assert '"SELECT 1"' in restore.REMOTE_RESTORE
    assert restore.REMOTE_RESTORE.index("CNZ_RESTORE_DB_STEP=postgres_ready") < restore.REMOTE_RESTORE.index(
        "CNZ_RESTORE_DB_STEP=dump_restore"
    )


def test_F17_postgres_readiness_fails_closed_after_bounded_retries(tmp_path):
    result, attempts, _ = _run_postgres_readiness_function(tmp_path, successes_before_ready=99)
    assert result.returncode != 0
    assert attempts == 5


def test_F17_readiness_timeout_exits_before_database_import(tmp_path):
    result, attempts, commands = _run_postgres_readiness_function(
        tmp_path,
        successes_before_ready=999,
        include_restore_gate=True,
    )
    assert result.returncode == 71
    assert attempts == 90
    assert "F17_POSTGRES_SQL_NOT_READY" in result.stdout
    assert "CNZ_RESTORE_DB_STEP=dump_restore" not in result.stdout
    assert "pg_restore" not in commands


def test_F7_remote_script_rejects_multiline_or_incomplete_secrets():
    with pytest.raises(ValueError, match="invalid shape"):
        restore.build_remote_script("line1\nline2", REQUEST, b"source")
    with pytest.raises(ValueError, match="incomplete"):
        restore.build_remote_script("valid-key-123456", {"kb_id": "x"}, b"source")


# F18: validate counts with the same temporary contract name and inline Python
# as on the remote host. A random extension is not importable by importlib.
@pytest.mark.parametrize('changed', [True, False])
def test_F18_remote_table_validation_loads_contract(tmp_path, changed):
    script = restore.REMOTE_RESTORE
    extract = script[script.index('contract_source='):script.index('test "$(findmnt')]
    validate = script[script.index('python3 - "$contract_source"'):script.index('phase=health_and_smoke')]
    import base64
    source = (restore.ROOT / 'scripts/cnz_restore_compose_contract.py').read_bytes()
    # Exercise both the source materialization and the actual remote here-doc.
    wrapper = 'set -eu; temp_dir="$1"; backup="$1"\n' + extract.replace(
        '__CONTRACT_SOURCE_B64__', base64.b64encode(source).decode()
    ) + validate
    (tmp_path / 'database-table-counts.txt').write_bytes(b'public.docs|2\n')
    (tmp_path / 'restored-counts.txt').write_bytes(b'public.docs|1\n' if changed else b'public.docs|2\n')
    result = subprocess.run(['bash', '-c', wrapper, 'bash', str(tmp_path)], capture_output=True)
    if changed:
        assert result.returncode and b'baseline differs' in result.stderr
    else:
        assert result.returncode == 0 and b'DATABASE_TABLE_COUNTS_OK=1' in result.stdout


# F19: an explicit infrastructure run must not use a key, attempt a search,
# or substitute for a complete restore. All cleanup and drift checks still apply.
INFRA_OUTPUT = """DATABASE_TABLE_COUNTS_OK=86
CNZ_RESTORE_VOLUME_OK volume=data-files entries=5
CNZ_RESTORE_VOLUME_OK volume=docreader-tmp entries=0
CNZ_RESTORE_VOLUME_OK volume=redis-data entries=3
CNZ_RESTORE_VOLUME_OK volume=ollama-data entries=8
CNZ_RESTORE_VOLUME_ARCHIVES_OK=4
CNZ_INFRA_VERIFIED project=cnz-restore-20261218t120000z-aabbccdd
CNZ_INFRA_CLEANED_OK
"""


def test_F19_explicit_infrastructure_only(monkeypatch, capsys):
    import sys
    monkeypatch.setenv('P0_WEKNORA_API_KEY', 'should-not-be-read')
    monkeypatch.setattr(restore.base, 'main_sha', lambda: 'a'*40)
    def remote(target, script, backup, timeout):
        assert 'P0_WEKNORA_API_KEY' not in os.environ
        assert target == 'yunan-101' and backup == BACKUP
        assert 'should-not-be-read' not in script and 'hybrid-search' not in script
        assert 'mktemp /dev/shm/cnz-restore-api-key' not in script
        assert 'CNZ_RESTORE_VERIFIED' not in script and 'CNZ_RESTORE_CLEANED_OK' not in script
        for marker in ('restore_resources_absent', 'F9_SOURCE_STACK_DRIFT', 'F9_PERSISTENCE_DRIFT',
                       'DATABASE_TABLE_COUNTS_OK', 'F7_APP_HEALTH', 'http://127.0.0.1/', 'CNZ_INFRA_VERIFIED',
                       'CNZ_INFRA_CLEANED_OK', 'F8_CLEANUP_INCOMPLETE'):
            assert marker in script
        assert subprocess.run(['bash','-n'], input=script, text=True).returncode == 0
        return completed(INFRA_OUTPUT)
    monkeypatch.setattr(restore.base, 'remote', remote)
    monkeypatch.setattr(sys, 'argv', ['restore','--target','yunan-101','--backup-path',BACKUP,'--infrastructure-only'])
    assert restore.main() == 0
    output = capsys.readouterr().out
    assert 'CNZ_INFRA_CLEANED_OK services=6 database_tables=86' in output
    assert 'synthetic_retrieval=not_run' in output and 'CNZ_RESTORE_CLEANED_OK' not in output


@pytest.mark.parametrize('missing', ['CNZ_INFRA_VERIFIED','CNZ_INFRA_CLEANED_OK','DATABASE_TABLE_COUNTS_OK',
                                     'volume=data-files','CNZ_RESTORE_VOLUME_ARCHIVES_OK'])
def test_F19_infrastructure_missing_evidence(monkeypatch, missing):
    monkeypatch.setattr(restore.base, 'main_sha', lambda: 'a'*40)
    monkeypatch.setattr(restore.base, 'remote', lambda *a,**k: completed(INFRA_OUTPUT.replace(missing,'missing')))
    with pytest.raises(RuntimeError):
        restore.restore('yunan-101', BACKUP, '', '', '', infrastructure_only=True)


def test_F19_full_restore_rejects_infrastructure_result(monkeypatch):
    monkeypatch.setenv('P0_WEKNORA_API_KEY', 'synthetic-test-only')
    monkeypatch.setattr(restore.base, 'main_sha', lambda: 'a'*40)
    monkeypatch.setattr(restore.base, 'remote', lambda *a,**k: completed(INFRA_OUTPUT))
    with pytest.raises(RuntimeError):
        restore.restore('yunan-101',BACKUP,**REQUEST)
    with pytest.raises(ValueError):
        restore.restore('yunan-101',BACKUP,**REQUEST,infrastructure_only=True)


# F20: partial, contradictory or duplicated terminal evidence is never success.
@pytest.mark.parametrize('before,after', [
    ('project=cnz-restore-20261218t120000z-aabbccdd', 'FAILED'),
    ('CNZ_INFRA_VERIFIED', 'CNZ_RESTORE_VERIFIED\nCNZ_INFRA_VERIFIED'),
    ('COUNTS_OK=86', 'COUNTS_OK=0'),
    ('CNZ_INFRA_CLEANED_OK', 'CNZ_INFRA_CLEANED_OK\nCNZ_INFRA_CLEANED_OK'),
    ('CNZ_INFRA_VERIFIED', 'F8_CLEANUP_INCOMPLETE\nCNZ_INFRA_VERIFIED'),
    ('ARCHIVES_OK=4', 'ARCHIVES_OK=40'),
    ('COUNTS_OK=86', 'COUNTS_OK=86\nDATABASE_TABLE_COUNTS_OK=86'),
    ('CNZ_INFRA_VERIFIED', 'CNZ_RESTORE_RETRIEVAL_OK=1\nCNZ_INFRA_VERIFIED'),
])
def test_F20_infrastructure_rejects_conflicts(monkeypatch, before, after):
    monkeypatch.setattr(restore.base, 'main_sha', lambda: 'a'*40)
    monkeypatch.setattr(restore.base, 'remote', lambda *a,**k: completed(INFRA_OUTPUT.replace(before,after)))
    with pytest.raises(RuntimeError):
        restore.restore('yunan-101', BACKUP, '', '', '', infrastructure_only=True)


def test_F19_mode_requires_exact_option(monkeypatch):
    import sys
    monkeypatch.setattr(sys,'argv',['restore','--target','yunan-101','--backup-path',BACKUP,'--i'])
    monkeypatch.setattr(restore.base, 'main_sha', lambda: pytest.fail('unexpected network'))
    with pytest.raises(SystemExit):
        restore.main()


# F21: ParadeDB bootstraps extension schemas into both the initial DB and
# template1. Only the current isolated container may prepare a template0 DB.
@pytest.mark.parametrize("project,label,ok", [
    ("cnz-restore-20261218t120000z-aabbccdd", "same", True),
    ("cnz-weknora", "same", False),
    ("cnz-restore-20261218t120000z-aabbccdd", "other", False),
])
def test_F21_only_owned_disposable_database_is_prepared(tmp_path, project, label, ok):
    for script in (restore.REMOTE_RESTORE, restore._INFRA_RESTORE):
        start = script.index("prepare_restore_database() {")
        end = script.index("\n}",start)+2
        assert script.index("CNZ_RESTORE_DB_STEP=postgres_ready") < script.index("\nprepare_restore_database\n") < script.index("CNZ_RESTORE_DB_STEP=dump_restore")
        assert 'cnz.restore.project' in script[start:end]
        wrapper = r'''
set -eu
docker(){
  if [ "$1" = inspect ]; then
    test "$4" = "$restore_project-postgres" || exit 2
    echo "$fixture_owner"
  else
    test "$1 $2 $3" = "exec -i $restore_project-postgres" || exit 3
    shift 3
    echo "called" > "$tmp/invoked"
    "$@"
  fi
}
''' + script[start:end] + '\nprepare_restore_database\n'
        fake = tmp_path / "psql"
        fake.write_text('#!/bin/sh\necho "$@"\ncat\n')
        fake.chmod(0o700)
        for db in ('cnz_weknora','postgres','template0','template1','paradedb','cnz_restore_bootstrap','bad/db'):
            run = subprocess.run(['bash','-c',wrapper], text=True, capture_output=True, env={
                'PATH': str(tmp_path)+':'+os.defpath, 'tmp':str(tmp_path), 'restore_project':project,
                'fixture_owner': project if label=='same' else label, 'POSTGRES_DB': db,
                'POSTGRES_PASSWORD':'simulated','POSTGRES_USER':'demo',
            })
            assert (tmp_path/'invoked').exists() == ok
            if ok and db=='cnz_weknora':
                assert run.returncode==0, run.stderr
                assert '-h 127.0.0.1' in run.stdout and '-d postgres' in run.stdout
                assert '-X' in run.stdout and 'ON_ERROR_STOP=1' in run.stdout
                assert 'ALTER DATABASE :"db" RENAME TO cnz_restore_bootstrap;' in run.stdout
                assert 'CREATE DATABASE :"db" TEMPLATE template0;' in run.stdout
                assert 'SET search_path TO public,paradedb;' in run.stdout
                assert 'DROP ' not in run.stdout and 'simulated' not in run.stdout
            else:
                assert run.returncode!=0 and 'CREATE DATABASE' not in run.stdout


# F22: BusyBox wget may resolve localhost to ::1 while nginx listens only
# on IPv4. Only a successful HTTP 200 after bounded startup retries is valid.
@pytest.mark.parametrize('initial,final,expected,attempts', [
    ('200','200',True,1), ('refused','200',True,2), ('503','200',True,2),
    ('301','301',False,3), ('500','500',False,3), ('refused','refused',False,3),
    ('error200','error200',False,3),
])
def test_F22_real_frontend_probe_function(tmp_path, initial, final, expected, attempts):
    script = restore.REMOTE_RESTORE
    start = script.index('wait_for_frontend_http() {')
    finish = script.index('\n}', start)+2
    function = script[start:finish]
    assert function in restore._INFRA_RESTORE
    assert script.index('F7_APP_HEALTH') < start < script.index('phase=synthetic_retrieval')
    assert 'wait_for_frontend_http 30 2 ||' in script
    wrapper = r'''
set -eu
restore_project=isolated
sleep(){ :; }
docker(){
    test "$1 $2 $3" = "exec isolated-frontend curl" || return 2
    test "${!#}" = "http://127.0.0.1/" || return 2
    [[ "$*" == *"--max-time 5"* && "$*" == *"--noproxy *"* ]] || return 2
    if test -s "$counter"; then reply="$final"; else reply="$initial"; fi
    echo attempt >> "$counter"
    case "$reply" in
        refused) return 7 ;;
        error200) printf 200; return 28 ;;
        *) printf '%s' "$reply" ;;
    esac
}
''' + function + '\nwait_for_frontend_http 3 0\n'
    counter = tmp_path/'calls'
    result = subprocess.run(['bash','-c',wrapper], capture_output=True,
                            env={'counter':str(counter),'initial':initial,'final':final,'PATH':os.defpath})
    assert (result.returncode==0) is expected
    assert len(counter.read_text().splitlines()) == attempts
