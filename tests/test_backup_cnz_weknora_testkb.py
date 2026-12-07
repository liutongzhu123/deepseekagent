"""Failure-mode coverage for the CNZ-only snapshot workflow."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "backup_cnz_weknora_testkb", ROOT / "scripts/backup_cnz_weknora_testkb.py"
)
assert SPEC and SPEC.loader
backup = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(backup)


def completed(stdout: str = "", returncode: int = 0, stderr: str = ""):
    return subprocess.CompletedProcess([], returncode, stdout.encode(), stderr.encode())


def test_target_allowlist_refuses_before_ssh(monkeypatch):
    calls = []
    monkeypatch.setattr(backup.base, "remote", lambda *args, **kwargs: calls.append(args))
    with pytest.raises(ValueError, match="only the authorized CNZ host alias"):
        backup.backup("some-other-host")
    assert calls == []


def test_remote_preflight_requires_isolated_healthy_stack_backup_and_clean_schema():
    script = backup.REMOTE_BACKUP
    for required in (
        "cnz-weknora-app", "cnz-weknora-postgres", "cnz-weknora-redis",
        "cnz-weknora-ollama",
        "cnz-weknora_docreader-tmp", "cnz-weknora_postgres-data",
        "cnz-weknora_ollama-data",
        "com.docker.compose.project", "schema_migrations", "10485760",
        "yunan-persist", "127.0.0.1:39301", "127.0.0.1:18082",
        "DEPLOYED_FROM_MAIN", "DEPLOYED_FROM_CODE", "verify_release_marker", "stat -c %a \"$active/.env\"",
    ):
        assert required in script
    for expected in (
        "docker inspect -f '{{json .Mounts}}'", "assert_mounts cnz-weknora-app",
        "assert_mounts cnz-weknora-docreader", "assert_mounts cnz-weknora-postgres",
        "assert_mounts cnz-weknora-redis",
        "assert_mounts cnz-weknora-ollama",
        "runtime_source_sha=", "runtime_config_sha256=", "runtime_env_path=",
        "{{ index .Config.Labels \"com.docker.compose.project\" }}",
    ):
        assert expected in script


def test_backup_rejects_persistent_bootstrap_container():
    script = backup.REMOTE_BACKUP
    assert "CNZ_PERSISTENT_BOOTSTRAP_CONTAINER_FORBIDDEN" in script
    assert "bootstrap_config" not in script


def test_backup_supports_pre_ollama_and_post_ollama_cnz_stacks():
    script = backup.REMOTE_BACKUP
    assert 'if docker inspect cnz-weknora-ollama' in script
    assert 'expected_containers="$(printf' in script
    assert 'expected_volumes="$(printf' in script
    assert 'if [ "$ollama_present" -eq 1 ]; then' in script
    assert 'ollama_image=none' in script
    assert 'if [ "$ollama_volume_present" -eq 1 ]; then\n  test -s "$backup/ollama-data.tar.gz"' in script


def test_remote_script_quiesces_and_restarts_only_cnz_services_in_safe_order():
    script = backup.REMOTE_BACKUP
    stop_app = script.index("docker stop --time 60 cnz-weknora-app")
    stop_docreader = script.index("docker stop --time 60 cnz-weknora-docreader")
    stop_redis = script.index("docker stop --time 60 cnz-weknora-redis")
    stop_ollama = script.index("docker stop --time 60 cnz-weknora-ollama")
    assert stop_app < stop_docreader < stop_redis < stop_ollama
    start_ollama = script.index("docker start cnz-weknora-ollama")
    start_redis = script.index("docker start cnz-weknora-redis")
    start_docreader = script.index("docker start cnz-weknora-docreader")
    start_app = script.index("docker start cnz-weknora-app")
    assert start_ollama < start_redis < start_docreader < start_app
    assert "docker compose down" not in script
    assert "docker volume rm" not in script
    assert "down -v" not in script
    for attempted in (
        "echo CNZ_RESTART_START_FAILED=redis", "echo CNZ_RESTART_START_FAILED=docreader",
        "echo CNZ_RESTART_START_FAILED=app", 'return "$failures"',
        "echo CNZ_RESTART_START_FAILED=ollama",
    ):
        assert attempted in script
    assert 'mktemp -d "$backup_root/${stamp}-${source_sha}.XXXXXX"' in script
    assert "--volumes-from" not in script
    assert "--mount type=volume,source=cnz-weknora_data-files,target=/data/files,readonly" in script
    assert script.index('test ! -L "$backup_root"') < script.index('install -d -m 0700 "$backup_root"')
    assert 'app_stopped=1; docker stop --time 60 cnz-weknora-app' in script
    assert "CNZ_PERSISTENT_BOOTSTRAP_CONTAINER_FORBIDDEN" in script
    assert 'oidc_contract="$runtime_release/cnz_oidc_contract.py"' in script
    assert 'python3 "$oidc_contract" --runtime-json' in script
    assert "--environment-lines" not in script
    assert "{{range .Config.Env}}{{println .}}{{end}}" not in script
    assert script.index('case "$runtime_state"') < script.index('app_stopped=1; docker stop --time 60 cnz-weknora-app')


def test_backup_uses_json_runtime_state_without_line_protocol():
    script = backup.REMOTE_BACKUP
    assert "docker inspect -f '{{json .Config.Env}}' cnz-weknora-app | python3" in script
    assert 'python3 "$oidc_contract" --runtime-json' in script
    assert "--environment-lines" not in script
    assert "{{range .Config.Env}}{{println .}}{{end}}" not in script
    assert 'env.get("OIDC_AUTH_ENABLE")!="false"' in script
    assert 'env.get("OIDC_AUTH_PKCE_ENABLED")!="true"' in script
    assert 'env.get("DISABLE_REGISTRATION")!="true"' in script


def test_backup_legacy_runtime_json_fallback_is_unambiguous_and_cnz_only():
    script = backup.REMOTE_BACKUP
    marker = "docker inspect -f '{{json .Config.Env}}' cnz-weknora-app | python3 -c '"
    start = script.index(marker) + len(marker)
    end = script.index("\n')\"", start)
    parser = script[start:end]

    def run(entries):
        return subprocess.run(
            [sys.executable, "-c", parser],
            input=json.dumps(entries).encode(),
            capture_output=True,
            text=False,
            check=False,
        )

    assert run(["DISABLE_REGISTRATION=true", "OIDC_AUTH_ENABLE=false", "OIDC_AUTH_PKCE_ENABLED=true"]).stdout == b"CNZ_RUNTIME_CONFIG_VALID enabled=false profile=\n"
    assert run(["DISABLE_REGISTRATION=true", "OIDC_AUTH_ENABLE=false", "OIDC_AUTH_PKCE_ENABLED=true", "WEKNORA_FEATURE_PROFILE=cnz-knowledge-admin"]).stdout == b"CNZ_RUNTIME_CONFIG_VALID enabled=false profile=cnz-knowledge-admin\n"
    assert run(["DISABLE_REGISTRATION=true", "OIDC_AUTH_ENABLE=false", "OIDC_AUTH_PKCE_ENABLED=true", "OTHER=x\nOIDC_AUTH_ENABLE=true"]).stdout == b"CNZ_RUNTIME_CONFIG_VALID enabled=false profile=\n"
    for entries in (
        ["DISABLE_REGISTRATION=false", "OIDC_AUTH_ENABLE=false"],
        ["DISABLE_REGISTRATION=true", "OIDC_AUTH_ENABLE=true", "OIDC_AUTH_ENABLE=false"],
        ["DISABLE_REGISTRATION=true", "OIDC_AUTH_ENABLE=false", "OIDC_AUTH_PKCE_ENABLED=false"],
        ["DISABLE_REGISTRATION=true", "OIDC_AUTH_ENABLE=false", "WEKNORA_FEATURE_PROFILE=unrelated-profile"],
        ["DISABLE_REGISTRATION=true", "OIDC_AUTH_ENABLE=true", "OTHER=x\nOIDC_AUTH_ENABLE=false"],
    ):
        result = run(entries)
        assert result.returncode == 1
        assert b"unrelated-profile" not in result.stdout + result.stderr


def test_backup_archives_are_verified_private_and_do_not_copy_credentials():
    script = backup.REMOTE_BACKUP
    assert "pg_dump" in script and 'docker run --rm --network none --mount type=bind,source="$backup",target=/backup,readonly --entrypoint pg_restore "$pg_image" --list /backup/database.dump' in script
    assert "database-table-counts.txt" in script
    assert "pg_database_size(current_database())" in script
    assert "database_size_bytes=%s" in script
    assert "runtime_env_sha256=%s" in script
    assert "runtime_source_fingerprint=%s" in script
    for image_field in (
        "app_image_id", "frontend_image", "frontend_image_id", "postgres_image_id",
        "docreader_image_id", "redis_image_id", "ollama_image_id",
    ):
        assert image_field in script
    assert "\\gexec" not in script
    assert "CREATE TEMP TABLE cnz_table_counts" in script
    assert 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER"' in script
    assert "LC_ALL=C sort -c \"$backup/database-table-counts.txt\"" in script
    assert '"$backup/files.tar.gz"' in script
    assert '"$backup/docreader-tmp.tar.gz"' in script
    assert '"$backup/redis-volume.tar.gz"' in script
    assert '"$backup/ollama-data.tar.gz"' in script
    assert "sha256sum -c SHA256SUMS" in script
    assert 'stat -c %a "$active/.env"' in script
    assert 'runtime_env_path=%s' in script
    assert 'cp -- "$active/.env"' not in script
    assert '"$backup/.env"' not in script
    assert 'test "$(stat -c %a "$backup")" = 700' in script
    assert "cat \"$backup/.env\"" not in script
    assert 'find "$backup" -type f ! -perm 0600' in script
    assert "CNZ_BACKUP_OK=$backup" in script
    assert 'backup_complete=0' in script and 'backup_complete=1' in script
    assert 'if [ "$code" -eq 0 ] && [ "$backup_complete" -ne 1 ]; then' in script
    assert "CNZ_BACKUP_NOT_COMPLETE" in script


def test_F8_table_count_sql_is_forwarded_to_the_postgres_container():
    line = next(
        line
        for line in backup.REMOTE_BACKUP.splitlines()
        if '> "$backup/database-table-counts.txt" <<\'SQL\'' in line
    )
    assert "docker exec -i cnz-weknora-postgres" in line
    assert "<<'SQL'" in line


def test_F9_count_artifact_emits_only_deterministic_table_rows():
    script = backup.REMOTE_BACKUP
    assert "DO $cnz$" in script
    assert "EXECUTE format('SELECT count(*) FROM %I.%I'" in script
    assert "INSERT INTO pg_temp.cnz_table_counts" in script
    assert "SELECT qualified_name || '|' || row_count::text" in script
    assert "\\gexec" not in script


@pytest.mark.parametrize(
    ("table_counts", "expected_returncode"),
    [
        ("public.knowledge|4\npublic.resources|9\n", 0),
        ("public.knowledge|four\n", 1),
        ("public.bad-name|1\n", 1),
        ("SELECT 'public.knowledge', count(*) FROM public.knowledge;\npublic.knowledge|4\n", 1),
        ("", 1),
    ],
)
def test_F4_table_count_baseline_rejects_malformed_or_empty_output(table_counts, expected_returncode):
    line = next(line for line in backup.REMOTE_BACKUP.splitlines() if line.startswith("awk -F"))
    validator = line.split("awk -F '|' '", 1)[1].split("' \"$backup/", 1)[0]
    result = subprocess.run(
        ["awk", "-F", "|", validator],
        input=table_counts,
        capture_output=True,
        text=True,
    )
    assert result.returncode == expected_returncode


def test_remote_shell_script_parses(tmp_path):
    path = tmp_path / "backup.sh"
    path.write_text(backup.REMOTE_BACKUP, encoding="utf-8")
    result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_backup_serializes_with_deploy_transactions():
    assert 'exec 9>"$root/.deploy.lock"' in backup.REMOTE_BACKUP
    assert "flock -n 9" in backup.REMOTE_BACKUP


def test_success_requires_completion_marker_and_failure_does_not_leak_output(monkeypatch):
    monkeypatch.setattr(
        backup.base,
        "remote",
        lambda *args, **kwargs: completed("CNZ_BACKUP_OK=/var/backups/cnz-weknora/backup\n"),
    )
    assert backup.backup("yunan-101") == "/var/backups/cnz-weknora/backup"
    monkeypatch.setattr(
        backup.base,
        "remote",
        lambda *args, **kwargs: completed("secret-value\nCNZ_BACKUP_FAILED_STAGE=database_dump\n", 1),
    )
    with pytest.raises(RuntimeError, match="stopped safely") as error:
        backup.backup("yunan-101")
    assert "secret-value" not in str(error.value)
