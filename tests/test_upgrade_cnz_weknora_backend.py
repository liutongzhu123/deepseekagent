from __future__ import annotations

import importlib.util
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "upgrade_cnz_weknora_backend", ROOT / "scripts/upgrade_cnz_weknora_backend.py"
)
assert SPEC and SPEC.loader
upgrade = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(upgrade)


def test_preflight_requires_valid_snapshot_and_pinned_runtime_state():
    assert "(SELECT count(*) FROM public.tenants) = 1" in upgrade.WORKSPACE_QUERY
    assert "t.name = '中汽零部件'" in upgrade.WORKSPACE_QUERY
    assert "NOT u.can_access_all_tenants" in upgrade.WORKSPACE_QUERY
    for required in (
        "sha256sum -c SHA256SUMS", "active_source_sha=$active_sha",
        "runtime_source_sha=$runtime_sha", "database_schema=138|f",
        "schema\" = 138\\|f", "cnz-weknora-postgres", "yunan-persist",
        "cnz-weknora_postgres-data", "cnz-weknora_redis-data", "cnz-weknora_ollama-data",
        "127.0.0.1:39301/health", "127.0.0.1:18082/", "DEPLOYED_FROM_CODE", "DEPLOYED_FROM_MAIN",
        "realpath -e -- \"$backup\"",
        "cnz-weknora_data-files", "cnz-weknora_WeKnora-network",
        "cnz-weknora-bootstrap", "BACKEND_PERSISTENT_BOOTSTRAP_CONTAINER_FORBIDDEN",
        "WORKSPACE_STATE=", "bootstrap_required", "bootstrap_resume_required", "BACKEND_BOOTSTRAP_EMPTY_STATE_REJECTED",
        "BACKEND_PERSISTENT_BOOTSTRAP_CONTAINER_FORBIDDEN",
    ):
        assert required in upgrade.PREFLIGHT
    assert "WORKSPACE_BOOTSTRAP_CREATED=" in upgrade.UPGRADE


def test_preflight_docker_go_templates_use_literal_double_quotes():
    preflight = upgrade.PREFLIGHT
    assert r'\"' not in preflight
    assert '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' in preflight
    assert '{{range .Mounts}}{{if eq .Destination "/app/config/config.yaml"}}{{.Source}}{{end}}{{end}}' in preflight


def test_release_build_has_no_sql_migration_after_138():
    assert "max(versions)!=138" in Path(upgrade.__file__).read_text()
    assert "DEPLOYED_FROM_CODE" in upgrade.CONFIGURE
    assert "docker-compose.testkb.bootstrap.override.yml" in Path(upgrade.__file__).read_text()


def test_backend_bundle_contains_one_hash_verified_oidc_contract(tmp_path, monkeypatch):
    archive = tmp_path / "upstream.tar.gz"
    archive.write_bytes(b"synthetic upstream archive")
    work = tmp_path / "bundle-work"
    work.mkdir()

    class Result:
        returncode = 0
        stdout = ""

    def prepare_source(args, timeout):
        prepared = Path(args[-1])
        migrations = prepared / "WeKnora-0.9.1/migrations/versioned"
        migrations.mkdir(parents=True)
        (migrations / "138_synthetic.up.sql").write_text("-- synthetic", encoding="utf-8")
        return Result()

    monkeypatch.setattr(upgrade.base, "run", prepare_source)
    bundle, _ = upgrade.make_bundle("a" * 40, archive, work)

    import hashlib
    import tarfile

    with tarfile.open(bundle, "r:gz") as tar:
        members = tar.getnames()
        assert members.count("cnz_oidc_contract.py") == 1
        assert members.count("CNZ_OIDC_CONTRACT_SHA256") == 1
        contract = tar.extractfile("cnz_oidc_contract.py").read()
        checksum = tar.extractfile("CNZ_OIDC_CONTRACT_SHA256").read().decode().split()[0]
    assert contract == (ROOT / "scripts/cnz_oidc_contract.py").read_bytes()
    assert checksum == hashlib.sha256(contract).hexdigest()


def test_validated_staged_release_is_reused_without_retransfer():
    assert 'release_state=ready' in upgrade.PREFLIGHT
    assert 'RELEASE_STATE=%s' in upgrade.PREFLIGHT
    assert 'if release_state=="new":' in Path(upgrade.__file__).read_text()
    assert upgrade.release_state_from_preflight(b"RELEASE_STATE=new\n") == "new"
    assert upgrade.release_state_from_preflight(b"RELEASE_STATE=ready\n") == "ready"
    with pytest.raises(RuntimeError, match="source-release state missing"):
        upgrade.release_state_from_preflight(b"BACKEND_PREFLIGHT_OK\n")


def test_missing_completion_marker_names_are_reported_without_remote_logs():
    commit = "a" * 40
    assert upgrade.missing_completion_markers(b"", commit) == (
        "BACKEND_UPGRADE_OK_APP_ONLY", "ACTIVE_RELEASE", "DATABASE_SCHEMA", "OIDC_AUTH_ENABLE"
    )
    complete = b"BACKEND_UPGRADE_OK_APP_ONLY\nACTIVE_RELEASE=" + commit.encode() + b"\nDATABASE_SCHEMA=138|f\nOIDC_AUTH_ENABLE=true\n"
    assert upgrade.missing_completion_markers(complete, commit) == ()
    missing_oidc_mode = complete.replace(b"OIDC_AUTH_ENABLE=true\n", b"")
    assert upgrade.missing_completion_markers(missing_oidc_mode, commit) == ("OIDC_AUTH_ENABLE",)


def test_upgrade_builds_and_replaces_only_app_with_rollback():
    script = upgrade.UPGRADE
    assert "compose_new build app" in script
    assert "compose_new up -d --no-deps app" in script
    assert 'python3 "$new_release/cnz_oidc_contract.py" --runtime-json' in script
    assert "--environment-lines" not in script
    assert "{{range .Config.Env}}{{println .}}{{end}}" not in script
    assert "{{json .Config.Env}}" in script
    assert 'echo "OIDC_AUTH_ENABLE=$oidc_mode"' in script
    assert "compose_old up -d --no-deps app" in script
    assert "compose_bootstrap_new run --rm --no-deps bootstrap-app" in script
    assert "WEKNORA_BOOTSTRAP_TENANT_NAME='中汽零部件'" in script
    assert "WORKSPACE_BOOTSTRAP_CREATED=1" in script
    assert 's.get("container_name") is None and s["restart"]=="no"' in script
    assert 's.get("ports",[])==[]' in script
    assert 'assert s.get("container_name") is None' in script
    assert script.index("compose_new build app") < script.index("phase=app_replace") < script.index("compose_new up -d --no-deps app")
    assert "BACKEND_ROLLBACK_OK_NON_APP_CONTAINERS_UNTOUCHED" in script
    assert "BACKEND_ROLLBACK_POINTER_VERIFY_FAILED" in script
    assert "BACKEND_ACTIVE_POINTER_CHANGED" in script
    assert "flock -n 9" in script
    assert "trap 'exit 129' HUP" in script
    assert "trap 'exit 130' INT" in script
    assert "trap 'exit 143' TERM" in script
    assert 'exec 9>"$root/.deploy.lock"' in script
    assert 'assert not definition.get("external",False)' in script
    assert 'assert not definition.get("driver_opts")' in script
    assert 'runtime_state_matches "$runtime_state" "$expected_profile"' in script
    assert "'CNZ_RUNTIME_CONFIG_VALID enabled=false profile=cnz-knowledge-admin'" in script
    assert 'assert definition.get("name") in (None,"cnz-weknora_"+logical)' in script
    assert "down -v" not in script and "volume rm" not in script
    assert "compose_new up -d --no-deps frontend" not in script
    assert script.index('app_mounts=') < script.index("compose_new up -d --no-deps app")
    assert 'set(c["networks"])=={"WeKnora-network"}' in script


def test_f13a_failed_runtime_helper_cannot_match_empty_legacy_profile():
    script = upgrade.UPGRADE
    start = script.index("runtime_state_matches() {")
    end = script.index("\n}\n", start) + 2
    function = script[start:end]

    def run(runtime_state, expected_profile):
        return subprocess.run(
            ["bash", "-c", function + "\nruntime_state_matches \"$1\" \"$2\"", "test", runtime_state, expected_profile],
            capture_output=True,
            text=True,
            check=False,
        )

    assert run("", "").returncode != 0
    assert run("CNZ_RUNTIME_CONFIG_VALID enabled=false profile=", "").returncode == 0
    assert run("CNZ_RUNTIME_CONFIG_VALID enabled=true profile=cnz-knowledge-admin", "cnz-knowledge-admin").returncode == 0
    assert run("CNZ_RUNTIME_CONFIG_VALID enabled=false profile=unknown", "").returncode != 0


def test_bootstrap_is_transient_and_persistent_bootstrap_services_are_rejected():
    preflight = upgrade.PREFLIGHT
    assert "BACKEND_PERSISTENT_BOOTSTRAP_CONTAINER_FORBIDDEN" in preflight
    script = upgrade.UPGRADE
    assert 'compose_bootstrap_new run --rm --no-deps bootstrap-app' in script
    assert 'docker stop --time 60 cnz-weknora-app' in script


def test_empty_bootstrap_query_allows_only_clean_database_and_single_bound_admin():
    import sqlite3
    query = upgrade.EMPTY_BOOTSTRAP_QUERY.replace("public.", "").replace(":'bootstrap_email'", "'admin@example.test'")
    with sqlite3.connect(":memory:") as db:
        db.executescript("""
            CREATE TABLE tenants(id INTEGER,name TEXT,status TEXT,deleted_at TEXT,default_storage_backend_id TEXT);
            CREATE TABLE storage_backends(id TEXT,tenant_id INTEGER,status TEXT,deleted_at TEXT);
            CREATE TABLE tenant_members(tenant_id INTEGER,user_id TEXT,role TEXT,status TEXT,deleted_at TEXT);
            CREATE TABLE users(id TEXT, email TEXT, is_active BOOLEAN, is_system_admin BOOLEAN,
                               tenant_id INTEGER, can_access_all_tenants BOOLEAN, deleted_at TEXT);
            CREATE TABLE organizations(id INTEGER);
            CREATE TABLE knowledge_bases(id INTEGER);
            CREATE TABLE knowledges(id INTEGER);
            CREATE TABLE resources(id INTEGER);
            CREATE TABLE data_sources(id INTEGER);
            CREATE TABLE chunks(id INTEGER);
            CREATE TABLE messages(id INTEGER);
            INSERT INTO users VALUES('admin','admin@example.test',1,1,NULL,0,NULL);
        """)
        assert db.execute(query).fetchone() == ("bootstrap_ready",)
        db.execute("UPDATE users SET tenant_id=0")
        assert db.execute(query).fetchone() == ("bootstrap_ready",)
        db.execute("UPDATE users SET tenant_id=NULL")
        db.execute("INSERT INTO storage_backends VALUES('orphan',0,'active',NULL)")
        assert db.execute(query).fetchone() == ("not_ready",)
        db.execute("DELETE FROM storage_backends")
        db.execute("INSERT INTO tenants VALUES(1,'中汽零部件','active',NULL,'backend-1')")
        assert db.execute(query).fetchone() == ("not_ready",)
        db.execute("INSERT INTO storage_backends VALUES('backend-1',1,'active',NULL)")
        assert db.execute(query).fetchone() == ("bootstrap_resume_ready",)
        db.execute("INSERT INTO storage_backends VALUES('extra',1,'active',NULL)")
        assert db.execute(query).fetchone() == ("not_ready",)
        db.execute("DELETE FROM storage_backends WHERE id='extra'")
        db.execute("INSERT INTO tenant_members VALUES(1,'admin','owner','active',NULL)")
        assert db.execute(query).fetchone() == ("bootstrap_resume_ready",)
        db.execute("UPDATE tenant_members SET role='admin'")
        assert db.execute(query).fetchone() == ("not_ready",)
        db.execute("DELETE FROM tenant_members")
        db.execute("UPDATE storage_backends SET status='disabled'")
        assert db.execute(query).fetchone() == ("not_ready",)
        db.execute("DELETE FROM tenants"); db.execute("DELETE FROM storage_backends")
        db.execute("INSERT INTO resources VALUES (1)")
        assert db.execute(query).fetchone() == ("not_ready",)
        db.execute("DELETE FROM resources")
        db.execute("UPDATE users SET tenant_id=42")
        assert db.execute(query).fetchone() == ("not_ready",)


def test_bootstrap_psql_query_is_sent_on_stdin_for_psql_variable_substitution():
    guard = upgrade.BOOTSTRAP_STATE_GUARD
    assert "docker exec -i cnz-weknora-postgres" in guard
    assert '-v bootstrap_email="$1" -Atq -f -' in guard
    assert '<<< "$2"' in guard
    assert "-Atqc \"$2\"" not in upgrade.PREFLIGHT + upgrade.UPGRADE
    script = guard + '''
bootstrap_state_query "admin@example.test" "SELECT :'bootstrap_email';"
'''
    harness = '''docker() { test "$1" = exec && test "$2" = -i; cat; }\n''' + script
    result = subprocess.run(["bash", "-c", harness], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "SELECT :'bootstrap_email';\n"


@pytest.mark.parametrize('reply,expected_state,code,allowed', [
    ('bootstrap_ready', 'bootstrap_ready', 0, True),
    ('bootstrap_resume_ready', 'bootstrap_resume_ready', 0, True),
    ('not_ready', 'bootstrap_ready', 0, False),
    ('', 'bootstrap_ready', 0, False),
    ('bootstrap_ready', 'bootstrap_ready', 1, False),
])
def test_bootstrap_state_guard_fails_closed(reply, expected_state, code, allowed):
    script = upgrade.UPGRADE
    start = script.index('require_bootstrap_state() {')
    end = script.index('\n}\ncase "$workspace_state"', start) + 2
    function = script[start:end]
    harness = '''set -eu
docker() { printf '%s' "$CNZ_TEST_REPLY"; return "$CNZ_TEST_CODE"; }
''' + upgrade.BOOTSTRAP_STATE_GUARD + function + f'\nrequire_bootstrap_state admin@example.test {expected_state}\necho BOOTSTRAP_ALLOWED\n'
    result = subprocess.run(['bash', '-c', harness], capture_output=True, text=True,
                            env={**os.environ, 'CNZ_TEST_REPLY': reply, 'CNZ_TEST_CODE': str(code)})
    assert (result.returncode == 0) == allowed
    assert ('BOOTSTRAP_ALLOWED' in result.stdout) == allowed


def test_old_app_compose_uses_active_overlay_for_current_ollama_service():
    script = upgrade.UPGRADE
    compose_old = next(line for line in script.splitlines() if line.startswith("compose_old()"))
    assert '"$old_project/docker-compose.yml"' in compose_old
    assert '"$active_release/docker-compose.testkb.override.yml"' in compose_old
    assert '"$old_release/docker-compose.testkb.override.yml"' not in compose_old
    assert 'check_compose "$old_project/config/config.yaml" "$runtime_profile" any "$new_release/cnz_oidc_contract.py" compose_old' in script
    assert 'check_compose "$new_project/config/config.yaml" cnz-knowledge-admin true "$new_release/cnz_oidc_contract.py" compose_new' in script
    assert 'assert s["app"]["environment"].get("WEKNORA_FEATURE_PROFILE","")==sys.argv[2]' in script
    assert 'BACKEND_RUNTIME_PROFILE_UNKNOWN' in script



def test_bootstrap_override_is_one_shot_and_cannot_accept_requests():
    override = (ROOT / "weknora/docker-compose.testkb.bootstrap.override.yml").read_text()
    assert 'container_name: !reset null' in override
    assert 'ports: !override []' in override
    assert 'restart: "no"' in override
    assert 'DISABLE_REGISTRATION: "true"' in override
    assert 'OIDC_AUTH_ENABLE: "false"' in override
    assert 'WEKNORA_TENANT_SELF_SERVICE_CREATION_ENABLED: "false"' in override
    assert 'WEKNORA_TENANT_ENABLE_CROSS_TENANT_ACCESS: "false"' in override
    assert 'WEKNORA_BOOTSTRAP_SYSTEM_ADMIN_EMAIL: ${WEKNORA_BOOTSTRAP_SYSTEM_ADMIN_EMAIL:-}' in override
    assert 'WEKNORA_BOOTSTRAP_TENANT_NAME: ${WEKNORA_BOOTSTRAP_TENANT_NAME:-}' in override
    assert "OLLAMA_BASE_URL: http://ollama:11434" in override
    assert "WEKNORA_FEATURE_PROFILE" not in override


def test_bootstrap_runtime_is_profile_free_while_main_app_requires_profile():
    script = upgrade.UPGRADE
    assert 'compose_bootstrap_new run --rm --no-deps bootstrap-app' in script
    assert 'require_bootstrap_state' in script
    assert "WEKNORA_BOOTSTRAP_TENANT_NAME='中汽零部件'" in script
    assert 'wait_app "$new_image" cnz-knowledge-admin "$new_release/cnz_oidc_contract.py"' in script
    assert 'wait_app "$old_image" "$runtime_profile" "$new_release/cnz_oidc_contract.py"' in script


def test_post_upgrade_checks_database_siblings_volumes_and_validated_oidc_mode():
    script = upgrade.UPGRADE
    for required in (
        "schema_after", "frontend_id", "docreader_id", "postgres_id", "redis_id",
        "volumes_before", "OIDC_AUTH_ENABLE=$oidc_mode", "BACKEND_UPGRADE_OK_APP_ONLY",
        "cnz-weknora_data-files", "cnz-weknora_docreader-tmp",
    ):
        assert required in script


def test_compose_contract_rejects_extra_mounts_and_networks(tmp_path):
    script = upgrade.UPGRADE
    marker = 'config --format json | python3 -c \'\n'
    start = script.index(marker) + len(marker)
    end = script.index('\n \' "$project_config"', start)
    validator = script[start:end]
    config_file = tmp_path / "config.yaml"
    config_file.write_text("synthetic only\n", encoding="utf-8")
    names = {"app":"cnz-weknora-app", "frontend":"cnz-weknora-frontend", "docreader":"cnz-weknora-docreader", "postgres":"cnz-weknora-postgres", "redis":"cnz-weknora-redis", "ollama":"cnz-weknora-ollama"}
    services = {name:{"container_name":container,"networks":{"WeKnora-network":{}}} for name,container in names.items()}
    services["ollama"].update({
        "image":"ollama/ollama@sha256:b2f0122c476bc9fe7ce679d8bb4bd555351e25e2554eefb156f61cb0a89cf429",
        "environment":{"OLLAMA_HOST":"0.0.0.0:11434"},
        "healthcheck":{"test":["CMD","ollama","list"]},
        "volumes":[{"type":"volume","source":"ollama-data","target":"/root/.ollama"}],
    })
    services["app"].update({
        "environment":{"DISABLE_REGISTRATION":"true","OIDC_AUTH_ENABLE":"false","OIDC_AUTH_PKCE_ENABLED":"true","WEKNORA_FEATURE_PROFILE":"cnz-knowledge-admin"},
        "ports":[{"host_ip":"127.0.0.1","target":8080,"published":"39301"}],
        "volumes":[
            {"type":"volume","source":"data-files","target":"/data/files"},
            {"type":"volume","source":"docreader-tmp","target":"/tmp/docreader","read_only":True},
            {"type":"bind","source":os.path.abspath(config_file),"target":"/app/config/config.yaml"},
        ],
    })
    services["frontend"]["ports"]=[{"host_ip":"127.0.0.1","target":80,"published":"18082"}]
    valid={"services":services,"volumes":{"data-files":{"driver":"local"},"docreader-tmp":{"driver":"local"},"postgres-data":{"driver":"local"},"redis-data":{"driver":"local"},"ollama-data":{"driver":"local"}},"networks":{"WeKnora-network":{"driver":"bridge"}}}
    def validate(config):
        return subprocess.run([sys.executable,"-c",validator,str(config_file),"cnz-knowledge-admin","true"],input=json.dumps(config).encode(),capture_output=True)
    assert validate(valid).returncode == 0
    pkce_disabled=json.loads(json.dumps(valid))
    pkce_disabled["services"]["app"]["environment"]["OIDC_AUTH_PKCE_ENABLED"]="false"
    assert validate(pkce_disabled).returncode != 0
    private_host_port=json.loads(json.dumps(valid))
    private_host_port["services"]["ollama"]["ports"]=[{"host_ip":"0.0.0.0","target":11434,"published":"11434"}]
    assert validate(private_host_port).returncode != 0
    shared_volume=json.loads(json.dumps(valid))
    shared_volume["services"]["ollama"]["volumes"][0]["source"]="redis-data"
    assert validate(shared_volume).returncode != 0
    extra_mount=json.loads(json.dumps(valid))
    extra_mount["services"]["app"]["volumes"].append({"type":"bind","source":"/etc","target":"/host"})
    assert validate(extra_mount).returncode != 0
    extra_network=json.loads(json.dumps(valid))
    extra_network["networks"]["shared"]={"external":True}
    assert validate(extra_network).returncode != 0
    driver_opts=json.loads(json.dumps(valid))
    driver_opts["volumes"]["data-files"]={"driver":"local","driver_opts":{"type":"none","o":"bind","device":"/srv/yunan-persist/data-files"}}
    assert validate(driver_opts).returncode != 0
    external_yunan_volume=json.loads(json.dumps(valid))
    external_yunan_volume["volumes"]["data-files"]={"external":True,"name":"yunan-persist_data-files"}
    assert validate(external_yunan_volume).returncode != 0
    renamed_volume=json.loads(json.dumps(valid))
    renamed_volume["volumes"]["data-files"]={"name":"yunan-persist_data-files"}
    assert validate(renamed_volume).returncode != 0


def test_wrong_target_is_rejected_before_any_remote_call(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(upgrade, "remote", lambda *args, **kwargs: calls.append(args))
    with pytest.raises(ValueError, match="only yunan-101"):
        upgrade.upgrade("other-host", tmp_path / "archive.tar.gz", "/var/backups/cnz-weknora/x")
    assert calls == []


def test_remote_shell_arguments_are_quoted_as_individual_arguments(monkeypatch):
    captured = {}
    def fake_run(args, **kwargs):
        captured["args"] = args
        captured["input"] = kwargs["input"]
        return subprocess.CompletedProcess(args, 0, b"", b"")
    monkeypatch.setattr(upgrade.subprocess, "run", fake_run)
    payload = "/var/backups/cnz-weknora/x; touch /tmp/pwn $(id)"
    upgrade.remote("yunan-101", "printf test", payload, timeout=17)
    assert shlex.split(captured["args"][-1]) == ["bash", "-s", "--", payload]
    assert captured["input"] == b"printf test"


def test_backup_path_rejects_shell_metacharacters_before_remote_call(tmp_path, monkeypatch):
    archive = tmp_path / "archive.tar.gz"
    archive.write_bytes(b"fixture")
    def fake_run(args, *_, **kwargs):
        if args[1:3] == ["branch", "--show-current"]: stdout = "main\n"
        elif args[1:3] == ["fetch", "--no-tags"]: stdout = ""
        elif args[1:3] in (["rev-parse", "HEAD"], ["rev-parse", "refs/remotes/origin/main"]): stdout = "a" * 40 + "\n"
        else: stdout = ""
        return type("Result", (), {"returncode": 0, "stdout": stdout})()
    monkeypatch.setattr(upgrade.base, "run", fake_run)
    calls = []
    monkeypatch.setattr(upgrade, "remote", lambda *args, **kwargs: calls.append(args))
    with pytest.raises(ValueError, match="direct child of CNZ backup root"):
        upgrade.upgrade("yunan-101", archive, "/var/backups/cnz-weknora/x; id")
    assert calls == []


def test_dirty_worktree_is_rejected_before_remote_call(tmp_path, monkeypatch):
    archive = tmp_path / "archive.tar.gz"
    archive.write_bytes(b"fixture")
    calls = []
    def fake_run(args, timeout=300):
        if args[1:3] == ["branch", "--show-current"]:
            return type("Result", (), {"returncode": 0, "stdout": "main\n"})()
        if args[1:3] == ["fetch", "--no-tags"]:
            return type("Result", (), {"returncode": 0, "stdout": ""})()
        if args[1:3] == ["rev-parse", "HEAD"]:
            return type("Result", (), {"returncode": 0, "stdout": "a" * 40})()
        if args[1:3] == ["rev-parse", "refs/remotes/origin/main"]:
            return type("Result", (), {"returncode": 0, "stdout": "a" * 40})()
        if args[1:3] == ["status", "--porcelain"]:
            return type("Result", (), {"returncode": 0, "stdout": " M tracked.py"})()
        raise AssertionError(args)
    monkeypatch.setattr(upgrade.base, "run", fake_run)
    monkeypatch.setattr(upgrade, "remote", lambda *args, **kwargs: calls.append(args))
    with pytest.raises(RuntimeError, match="commit intended changes"):
        upgrade.upgrade("yunan-101", archive, "/var/backups/cnz-weknora/x")
    assert calls == []


def test_unmerged_branch_is_rejected_before_fetch_or_remote_call(tmp_path, monkeypatch):
    archive = tmp_path / "archive.tar.gz"
    archive.write_bytes(b"fixture")
    commands = []
    def fake_run(args, *_, **kwargs):
        commands.append(args)
        return type("Result", (), {"returncode": 0, "stdout": "codex/feature\n"})()
    monkeypatch.setattr(upgrade.base, "run", fake_run)
    remote_calls = []
    monkeypatch.setattr(upgrade, "remote", lambda *args, **kwargs: remote_calls.append(args))
    with pytest.raises(RuntimeError, match="deployment must run from main"):
        upgrade.upgrade("yunan-101", archive, "/var/backups/cnz-weknora/snapshot")
    assert len(commands) == 1
    assert remote_calls == []


def test_success_path_uses_clean_commit_and_verified_backup(monkeypatch, tmp_path):
    sha = "a" * 40
    archive = tmp_path / "upstream.tar.gz"
    archive.write_bytes(b"fixture")
    bundle = tmp_path / "release.tar.gz"
    bundle.write_bytes(b"bundle")
    class Result:
        returncode = 0
        def __init__(self, stdout): self.stdout = stdout
    def fake_git(args, *_, **kwargs):
        if args[1:3] == ["branch", "--show-current"]: return Result("main\n")
        if args[1:3] == ["fetch", "--no-tags"]: return Result("")
        if args[1:3] in (["rev-parse", "HEAD"], ["rev-parse", "refs/remotes/origin/main"]): return Result(sha + "\n")
        return Result("")
    monkeypatch.setattr(upgrade.base, "run", fake_git)
    monkeypatch.setattr(upgrade, "make_bundle", lambda *_: (bundle, "d" * 64))
    responses = [
        Result(b"BACKEND_PREFLIGHT_OK\nACTIVE_SHA=" + b"e" * 40 + b"\nRUNTIME_SHA=" + b"b" * 40 + b"\nOLD_IMAGE=sha256:" + b"c" * 64 + b"\nRELEASE_STATE=new\nWORKSPACE_STATE=ready\n"),
        Result(b""), Result(b"BACKEND_RELEASE_READY\n"),
        Result(b"BACKEND_UPGRADE_OK_APP_ONLY\nACTIVE_RELEASE=" + sha.encode() + b"\nDATABASE_SCHEMA=138|f\nOIDC_AUTH_ENABLE=false\nWORKSPACE_BOOTSTRAP_CREATED=0\n"),
    ]
    remote_calls = []
    def fake_remote(target, script, *args, **kwargs):
        remote_calls.append((script, args))
        return responses.pop(0)
    monkeypatch.setattr(upgrade, "remote", fake_remote)
    monkeypatch.setattr(upgrade.base, "stream_bundle", lambda *_: Result(b""))
    monkeypatch.setattr(upgrade.base, "cleanup_incoming", lambda *_: None)
    upgrade.upgrade("yunan-101", archive, "/var/backups/cnz-weknora/snapshot")
    assert len(remote_calls) == 4
    assert remote_calls[0][0] == upgrade.PREFLIGHT
    assert remote_calls[-1][0] == upgrade.UPGRADE
    assert remote_calls[-1][1][-2:] == ("ready", "")


def test_remote_shell_scripts_pass_bash_parser(tmp_path):
    for name, script in (("preflight", upgrade.PREFLIGHT),
                         ("configure", upgrade.CONFIGURE),
                         ("upgrade", upgrade.UPGRADE)):
        path = tmp_path / f"{name}.sh"
        path.write_text(script, encoding="utf-8")
        result = subprocess.run(["bash", "-n", str(path)], capture_output=True, text=True)
        assert result.returncode == 0, result.stderr


def test_all_remote_deploy_transactions_share_nonblocking_lock():
    for path, marker in (
        (ROOT / "scripts/deploy_cnz_weknora_testkb.py", "CNZ_DEPLOY_LOCKED"),
        (ROOT / "scripts/upgrade_cnz_weknora_frontend.py", "CNZ_DEPLOY_LOCKED"),
        (ROOT / "scripts/upgrade_cnz_weknora_backend.py", "BACKEND_DEPLOY_LOCKED"),
    ):
        source = path.read_text(encoding="utf-8")
        assert "flock -n 9" in source
        assert marker in source
    frontend = (ROOT / "scripts/upgrade_cnz_weknora_frontend.py").read_text(encoding="utf-8")
    assert 'test "$(readlink -f "$root/active-release")" = "$old_project"' in frontend


# F8: a profile that disables tenant creation must not strand the administrator.
# F9: failed/ambiguous reads or a changed workspace must not authorize replacement.
@pytest.mark.parametrize('change,expected', [
    ('', 'ready'),
    ("UPDATE tenant_members SET role='admin'", 'ready'),
    ('DELETE FROM tenant_members', 'not_ready'),
    ('DELETE FROM tenants', 'not_ready'),
    ("INSERT INTO tenants VALUES (2,'中汽零部件','active',NULL,'backend-2')", 'not_ready'),
    ("UPDATE tenants SET status='suspended'", 'not_ready'),
    ("UPDATE tenants SET deleted_at='deleted'", 'not_ready'),
    ("UPDATE tenant_members SET status='suspended'", 'not_ready'),
    ("UPDATE tenant_members SET status='invited'", 'not_ready'),
    ("UPDATE tenant_members SET role='viewer'", 'not_ready'),
    ("UPDATE tenant_members SET role='contributor'", 'not_ready'),
    ("UPDATE tenant_members SET deleted_at='deleted'", 'not_ready'),
    ('UPDATE tenant_members SET tenant_id=2', 'not_ready'),
    ("UPDATE tenant_members SET user_id='other'", 'not_ready'),
    ('UPDATE users SET is_active=0', 'not_ready'),
    ('UPDATE users SET is_system_admin=0', 'not_ready'),
    ('UPDATE users SET can_access_all_tenants=1', 'not_ready'),
    ('UPDATE users SET tenant_id=2', 'not_ready'),
    ("UPDATE users SET deleted_at='deleted'", 'not_ready'),
    ('DELETE FROM storage_backends', 'not_ready'),
    ("UPDATE storage_backends SET status='disabled'", 'not_ready'),
])
def test_workspace_query_requires_single_active_workspace_and_admin_membership(change, expected):
    import sqlite3
    # Execute the same portable SELECT, including the public schema qualifier.
    with sqlite3.connect(':memory:') as db:
        db.execute("ATTACH DATABASE ':memory:' AS public")
        db.executescript("""
            CREATE TABLE public.tenants (id INTEGER, name TEXT, status TEXT, deleted_at TEXT, default_storage_backend_id TEXT);
            CREATE TABLE public.storage_backends (id TEXT, tenant_id INTEGER, status TEXT, deleted_at TEXT);
            CREATE TABLE public.users (id TEXT, email TEXT, is_active BOOLEAN, is_system_admin BOOLEAN, can_access_all_tenants BOOLEAN, tenant_id INTEGER, deleted_at TEXT);
            CREATE TABLE public.tenant_members (tenant_id INTEGER, user_id TEXT, role TEXT, status TEXT, deleted_at TEXT);
            INSERT INTO public.tenants VALUES (1,'中汽零部件','active',NULL,'backend-1');
            INSERT INTO public.storage_backends VALUES ('backend-1',1,'active',NULL);
            INSERT INTO public.users VALUES ('synthetic-admin','admin@example.test',1,1,0,1,NULL);
            INSERT INTO public.tenant_members VALUES (1,'synthetic-admin','owner','active',NULL);
        """)
        if change:
            db.execute(change)
        assert db.execute(upgrade.WORKSPACE_QUERY).fetchone() == (expected,)


@pytest.mark.parametrize('reply,code,allowed', [
    ('ready\n', 0, True),
    ('not_ready\n', 0, False),
    ('', 0, False),
    ('ready\nready\n', 0, False),
    (' ready\n', 0, False),
    ('ready\n', 1, False),
    ('', 1, False),
])
def test_workspace_guard_fails_closed_without_replacement(reply, code, allowed):
    # Mock docker; no network, DB, container or live service is touched.
    script = '''set -eu
docker() { printf '%s' "$CNZ_TEST_REPLY"; return "$CNZ_TEST_CODE"; }
''' + upgrade.WORKSPACE_GUARD + '\nrequire_cnz_workspace\necho CAN_REPLACE\n'
    result = subprocess.run(['bash', '-c', script], capture_output=True, text=True,
                            env={**os.environ, 'CNZ_TEST_REPLY': reply, 'CNZ_TEST_CODE': str(code)})
    assert (result.returncode == 0) == allowed
    assert ('CAN_REPLACE' in result.stdout) == allowed
    if not allowed:
        assert result.returncode == 35
        assert 'BACKEND_WORKSPACE_' in result.stdout


def test_workspace_guard_is_read_only_and_rechecked_before_app_replacement():
    assert 'PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=5000"' in upgrade.WORKSPACE_GUARD
    assert '-X' in upgrade.WORKSPACE_GUARD and 'ON_ERROR_STOP=1' in upgrade.WORKSPACE_GUARD
    assert upgrade.WORKSPACE_GUARD in upgrade.PREFLIGHT
    # Bootstrap-capable preflight uses the shared read-only workspace query
    # to classify ready/empty/resumable states instead of rejecting an empty DB.
    assert 'workspace_ready="$(docker exec cnz-weknora-postgres' in upgrade.PREFLIGHT
    assert 'workspace_state=bootstrap_required' in upgrade.PREFLIGHT
    assert '\nrequire_cnz_workspace\n' not in upgrade.PREFLIGHT
    script = upgrade.UPGRADE
    pre_bootstrap_ready_gate = script.index('ready) require_cnz_workspace ;;')
    post_bootstrap_ready_gate = script.index('\nrequire_cnz_workspace\n')
    assert script.index('flock -n 9') < pre_bootstrap_ready_gate < script.index('compose_new build app')
    assert script.index('compose_new build app') < script.index('phase=workspace_quiesce')
    assert script.index('phase=workspace_quiesce') < script.index('docker stop --time 60 cnz-weknora-app') < post_bootstrap_ready_gate
    assert script.index('compose_bootstrap_new run --rm --no-deps bootstrap-app') < post_bootstrap_ready_gate
    assert script.index('docker stop --time 60 cnz-weknora-app') < script.index('require_bootstrap_state "$bootstrap_email" bootstrap_ready', script.index('docker stop --time 60 cnz-weknora-app'))
    assert post_bootstrap_ready_gate < script.index('phase=app_replace')


@pytest.mark.parametrize('replacement_started', [0, 1])
@pytest.mark.parametrize('app_quiescence_started', [0, 1])
def test_rollback_restores_quiesced_app_after_workspace_gate_failure(replacement_started, app_quiescence_started):
    script = upgrade.UPGRADE
    rollback = script[script.index('rollback() {'):script.index('\ntrap rollback EXIT')]
    harness = """set -eu
phase=app_build; switch_started=1
old_image=synthetic; runtime_profile=old; new_release=/synthetic/release
old_active=/synthetic/old; new_project=/synthetic/new; root=/synthetic; sha=synthetic
app_replace_started="$CNZ_TEST_REPLACED"
app_quiesce_started="$CNZ_TEST_QUIESCED"
docker() { echo IMAGE_TAG_RESTORED; }
compose_old() { echo APP_RECREATED; }
wait_app() { echo APP_WAITED; }
readlink() { echo /synthetic/old; }
""" + rollback + '\ntrap rollback EXIT\nexit 35\n'
    result = subprocess.run(['bash', '-c', harness], capture_output=True, text=True,
                            env={**os.environ, 'CNZ_TEST_REPLACED': str(replacement_started),
                                 'CNZ_TEST_QUIESCED': str(app_quiescence_started)})
    assert result.returncode == 35
    assert 'IMAGE_TAG_RESTORED' in result.stdout
    restore_app = bool(replacement_started or app_quiescence_started)
    assert ('APP_RECREATED' in result.stdout) == restore_app
    assert ('APP_WAITED' in result.stdout) == restore_app


def test_term_signal_runs_exit_rollback_after_app_quiescence():
    script = upgrade.UPGRADE
    rollback = script[script.index('rollback() {'):script.index("\ntrap 'exit 129' HUP")]
    harness = """set -eu
phase=workspace_bootstrap; switch_started=1; app_replace_started=0; app_quiesce_started=1
old_image=synthetic; runtime_profile=old; old_active=/synthetic/old; new_release=/synthetic/release
new_project=/synthetic/new; root=/synthetic; sha=synthetic
docker() { echo IMAGE_TAG_RESTORED; }
compose_old() { echo APP_RECREATED; }
wait_app() { echo APP_WAITED; }
readlink() { echo /synthetic/old; }
""" + rollback + """
trap 'exit 143' TERM
trap rollback EXIT
kill -TERM $$
"""
    result = subprocess.run(['bash', '-c', harness], capture_output=True, text=True)
    assert result.returncode == 143
    assert 'APP_RECREATED' in result.stdout and 'APP_WAITED' in result.stdout
