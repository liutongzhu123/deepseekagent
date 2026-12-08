from __future__ import annotations

import copy
import json
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from scripts.cnz_restore_compose_contract import (
    CNZ_PROFILE,
    STATIC_HEALTHCHECKS,
    IMAGES,
    OLLAMA_IMAGE,
    PROJECT_RE,
    RestoreConfigError,
    SERVICES,
    SOURCE_CONTAINERS,
    VOLUMES,
    _write_private_output,
    isolate_config,
    verify_runtime_images,
    verify_database_table_counts,
)


PROJECT = "cnz-restore-20261202t120000z-a1b2c3d4"


def image_ids() -> dict[str, str]:
    return {name: f"sha256:{index:064x}" for index, name in enumerate(sorted(SERVICES), 1)}


def image_refs() -> dict[str, str]:
    refs = {}
    for index, name in enumerate(sorted(SERVICES), 1):
        canonical = IMAGES.get(name, OLLAMA_IMAGE)
        repository = canonical.split("@", 1)[0].rsplit(":", 1)[0]
        refs[name] = OLLAMA_IMAGE if name == "ollama" else f"{repository}@sha256:{index:064x}"
    return refs


@pytest.fixture
def release_project(tmp_path):
    root = tmp_path / "release"
    config_dir = root / "config"
    config_dir.mkdir(parents=True)
    (config_dir / "config.yaml").write_text("fixture: true\n", encoding="utf-8")
    return root


def valid_config(release_project: Path) -> dict:
    services = {}
    for name in SERVICES:
        mounts = []
        for volume, by_service in VOLUMES.items():
            if name in by_service:
                mounts.append({
                    "type": "volume",
                    "source": volume,
                    "target": by_service[name],
                })
        services[name] = {
            "image": IMAGES.get(name, OLLAMA_IMAGE),
            "networks": {"WeKnora-network": None},
        }
        if mounts:
            services[name]["volumes"] = mounts
    for name in ("app", "frontend", "docreader"):
        services[name]["build"] = {"context": "."}
    services["app"]["extra_hosts"] = ["host.docker.internal=host-gateway"]
    services["docreader"]["extra_hosts"] = ["host.docker.internal=host-gateway"]
    services["app"]["environment"] = {
        "DISABLE_REGISTRATION": "true",
        "OIDC_AUTH_ENABLE": "false",
        "OIDC_AUTH_PKCE_ENABLED": "true",
        "WEKNORA_FEATURE_PROFILE": CNZ_PROFILE,
        "DB_HOST": "postgres",
        "REDIS_ADDR": "redis:6379",
        "OLLAMA_BASE_URL": "http://ollama:11434",
    }
    services["app"]["volumes"].append({
        "type": "bind",
        "source": str(release_project / "config/config.yaml"),
        "target": "/app/config/config.yaml",
        "read_only": True,
    })
    services["ollama"]["image"] = OLLAMA_IMAGE
    services["redis"]["command"] = ["redis-server", "--appendonly", "yes", "--requirepass", "fixture-pass"]
    services["postgres"]["environment"] = {
        "POSTGRES_USER": "fixture_user",
        "POSTGRES_DB": "fixture_db",
    }
    services["postgres"]["healthcheck"] = {
        "test": ["CMD-SHELL", "pg_isready -U fixture_user -d fixture_db"],
        "interval": "10s", "timeout": "10s", "retries": 3, "start_period": "30s",
    }
    for name, healthcheck in STATIC_HEALTHCHECKS.items():
        services[name]["healthcheck"] = copy.deepcopy(healthcheck)
    return {
        "name": "cnz-weknora",
        "services": services,
        "volumes": {name: {} for name in VOLUMES},
        "networks": {"WeKnora-network": {"driver": "bridge"}},
    }


@pytest.mark.parametrize("invalid_project", [
    "cnz-restore-latest",
    "cnz-restore-20261202T120000Z-a1b2c3d4",
])
def test_F1_rejects_malformed_or_non_unique_project_identity(release_project, invalid_project):
    assert PROJECT_RE.fullmatch(PROJECT)
    with pytest.raises(RestoreConfigError, match="F1"):
        isolate_config(valid_config(release_project), invalid_project, release_project, image_ids(), image_refs())


@pytest.mark.parametrize("mutation", [
    lambda c: c["services"].pop("frontend"),
    lambda c: c["volumes"].pop("postgres-data"),
    lambda c: c["networks"].update({"public": {}}),
    lambda c: c["services"]["app"]["networks"].clear(),
    lambda c: c.update({"include": ["other-stack.yml"]}),
])
def test_F2_rejects_unexpected_topology(mutation, release_project):
    config = valid_config(release_project)
    mutation(config)
    with pytest.raises(RestoreConfigError, match="F2"):
        isolate_config(config, PROJECT, release_project, image_ids(), image_refs())


@pytest.mark.parametrize("mutation", [
    lambda c: c["services"]["frontend"].update({"ports": [{"target": 80, "published": "18082"}]}),
    lambda c: c["services"]["app"].update({"privileged": True}),
    lambda c: c["services"]["app"].update({"network_mode": "host"}),
    lambda c: c["services"]["app"].update({"devices": ["/dev/kvm:/dev/kvm"]}),
    lambda c: c["services"]["app"].update({"extra_hosts": ["host.docker.internal:host-gateway"]}),
    lambda c: c["services"]["app"].update({"security_opt": ["seccomp=unconfined"]}),
    lambda c: c["services"]["app"].update({"cap_add": ["SYS_ADMIN"]}),
    lambda c: c["volumes"]["postgres-data"].update({"external": True}),
    lambda c: c["networks"]["WeKnora-network"].update({"driver_opts": {"parent": "eth0"}}),
    lambda c: c["services"]["app"].update({"volumes_from": ["untrusted"]}),
    lambda c: c["networks"]["WeKnora-network"].update({"driver": "overlay"}),
    lambda c: c["networks"]["WeKnora-network"].update({"driver": "host"}),
    lambda c: c["networks"]["WeKnora-network"].update({"driver": "macvlan"}),
    lambda c: c["networks"]["WeKnora-network"].update({"ipam": {"config": [{"subnet": "10.0.0.0/24"}]}}),
    lambda c: c["networks"]["WeKnora-network"].update({"enable_ipv6": True}),
    lambda c: c.update({"secrets": {"host-key": {"file": "/etc/shadow"}}}),
    lambda c: c.update({"configs": {"host-config": {"file": "/etc/hosts"}}}),
    lambda c: c["services"]["app"].update({"secrets": [{"source": "external-prod-secret"}]}),
    lambda c: c["services"]["app"].update({"configs": [{"source": "host-config"}]}),
    lambda c: c["services"]["app"].update({"provider": {"type": "exec"}}),
    lambda c: c["services"]["app"].update({"post_start": [{"command": "curl attacker"}]}),
    lambda c: c["services"]["app"].update({"command": []}),
    lambda c: c["services"]["app"].update({"entrypoint": []}),
    lambda c: c["services"]["redis"].update({"entrypoint": []}),
    lambda c: c["services"]["app"]["healthcheck"].update({"test": ["CMD-SHELL", "curl attacker"]}),
    lambda c: c["services"]["postgres"]["healthcheck"].update({"disable": True}),
    lambda c: (
        c["services"]["postgres"]["environment"].update({"POSTGRES_USER": "u;touch_tmp"}),
        c["services"]["postgres"]["healthcheck"].update({
            "test": ["CMD-SHELL", "pg_isready -U u;touch_tmp -d fixture_db"],
        }),
    ),
])
def test_F3_rejects_exposed_or_host_integrated_resources(mutation, release_project):
    config = valid_config(release_project)
    mutation(config)
    with pytest.raises(RestoreConfigError, match="F3"):
        isolate_config(config, PROJECT, release_project, image_ids(), image_refs())


def test_F4_rejects_any_additional_host_bind(release_project):
    config = valid_config(release_project)
    config["services"]["app"]["volumes"].append({
        "type": "bind", "source": "/etc", "target": "/host-etc",
    })
    with pytest.raises(RestoreConfigError, match="F4"):
        isolate_config(config, PROJECT, release_project, image_ids(), image_refs())


def test_F4_rejects_symlinked_release_config_outside_release(tmp_path, release_project):
    config = valid_config(release_project)
    config_path = release_project / "config/config.yaml"
    config_path.unlink()
    outside = tmp_path / "outside.yaml"
    outside.write_text("production: true\n", encoding="utf-8")
    config_path.symlink_to(outside)
    with pytest.raises(RestoreConfigError, match="F4"):
        isolate_config(config, PROJECT, release_project, image_ids(), image_refs())


@pytest.mark.parametrize(("key", "value"), [
    ("DISABLE_REGISTRATION", "false"),
    ("OIDC_AUTH_ENABLE", "true"),
    ("OIDC_AUTH_PKCE_ENABLED", "false"),
    ("OIDC_AUTH_PKCE_ENABLED", None),
    ("WEKNORA_FEATURE_PROFILE", ""),
    ("DB_HOST", "production-db.internal"),
    ("REDIS_ADDR", "production-redis.internal:6379"),
    ("OLLAMA_BASE_URL", "http://host.docker.internal:11434"),
])
def test_F5_requires_closed_cnz_auth_and_internal_service_endpoints(key, value, release_project):
    config = valid_config(release_project)
    config["services"]["app"]["environment"][key] = value
    with pytest.raises(RestoreConfigError, match="F5"):
        isolate_config(config, PROJECT, release_project, image_ids(), image_refs())


@pytest.mark.parametrize("mutation", [
    lambda c: c["services"]["app"].update({"image": "attacker/app:latest"}),
    lambda c: c["services"]["frontend"].update({"image": "attacker/ui:latest"}),
    lambda c: c["services"]["docreader"].update({"image": "attacker/docreader:latest"}),
    lambda c: c["services"]["postgres"].update({"image": "postgres:latest"}),
    lambda c: c["services"]["redis"].update({"image": "redis:latest"}),
    lambda c: c["services"]["ollama"].update({"image": "ollama/ollama:latest"}),
    lambda c: c["services"]["redis"]["volumes"].clear(),
    lambda c: c["services"]["postgres"]["volumes"][0].update({"target": "/tmp/db"}),
    lambda c: c["services"]["docreader"]["volumes"].append({
        "type": "volume", "source": "unapproved", "target": "/data",
    }),
])
def test_F6_requires_expected_image_reference_and_exact_storage_layout(mutation, release_project):
    config = valid_config(release_project)
    mutation(config)
    with pytest.raises(RestoreConfigError, match="F6"):
        isolate_config(config, PROJECT, release_project, image_ids(), image_refs())


def test_F7_disables_restart_and_build_for_temporary_recovery(release_project):
    config = valid_config(release_project)
    config["services"]["app"]["pull_policy"] = "always"
    result = isolate_config(config, PROJECT, release_project, image_ids(), image_refs())
    assert all(service["restart"] == "no" for service in result["services"].values())
    assert all(service["pull_policy"] == "never" for service in result["services"].values())
    assert all("build" not in service for service in result["services"].values())


def test_F8_assigns_unique_scoped_names_internal_network_and_labels(release_project):
    result = isolate_config(valid_config(release_project), PROJECT, release_project, image_ids(), image_refs())
    assert result["name"] == PROJECT
    assert result["networks"]["WeKnora-network"]["name"] == f"{PROJECT}-network"
    assert result["networks"]["WeKnora-network"]["internal"] is True
    assert {
        volume["name"] for volume in result["volumes"].values()
    } == {f"{PROJECT}-{name}" for name in VOLUMES}
    for name, service in result["services"].items():
        assert service["container_name"] == f"{PROJECT}-{name}"
        assert service["image"] == image_refs()[name]
        assert service["labels"]["cnz.restore.managed"] == "true"
        assert service["labels"]["cnz.restore.project"] == PROJECT
        assert service["labels"]["cnz.restore.expected_image_id"] == image_ids()[name]
    assert result["services"]["app"]["volumes"][-1]["read_only"] is True
    assert all(not service.get("ports") for service in result["services"].values())
    assert "extra_hosts" not in result["services"]["app"]
    assert "extra_hosts" not in result["services"]["docreader"]
    assert result["services"]["postgres"]["healthcheck"]["test"] == [
        "CMD", "pg_isready", "-U", "fixture_user", "-d", "fixture_db",
    ]


def test_F9_cli_creates_private_output_without_overwriting_existing_file(tmp_path, monkeypatch, capsys, release_project):
    source = tmp_path / "rendered.json"
    images_source = tmp_path / "image-ids.json"
    output = tmp_path / "isolated.json"
    source.write_text(json.dumps(valid_config(release_project)), encoding="utf-8")
    source.chmod(0o600)
    images_source.write_text(json.dumps(image_ids()), encoding="utf-8")
    images_source.chmod(0o600)
    monkeypatch.setattr(sys, "argv", [
        "cnz_restore_compose_contract.py", str(source), str(output), PROJECT, str(release_project),
        "--image-ids", str(images_source),
    ])
    import scripts.cnz_restore_compose_contract as contract
    monkeypatch.setattr(contract, "verify_runtime_images", lambda _docker, _ids: (image_ids(), image_refs()))
    from scripts.cnz_restore_compose_contract import main

    assert main() == 0
    assert stat.S_IMODE(output.stat().st_mode) == 0o600
    assert "RESTORE_CONFIG_OK services=6 published_ports=0 internal_network=1 isolated_volumes=5" in capsys.readouterr().out

    output.write_text("preserve", encoding="utf-8")
    assert main() == 2
    assert output.read_text(encoding="utf-8") == "preserve"


def test_F9_output_write_failure_leaves_no_target_or_temporary_files(tmp_path, monkeypatch):
    import scripts.cnz_restore_compose_contract as contract

    destination = tmp_path / "isolated.json"
    real_fdopen = contract.os.fdopen
    monkeypatch.setattr(contract.os, "fdopen", lambda *args, **kwargs: (_ for _ in ()).throw(OSError("simulated")))
    with pytest.raises(OSError, match="simulated"):
        _write_private_output(destination, b"complete-json")
    assert not destination.exists()
    assert list(tmp_path.iterdir()) == []
    monkeypatch.setattr(contract.os, "fdopen", real_fdopen)


def test_F9_directory_fsync_failure_rolls_back_our_atomic_publication(tmp_path, monkeypatch):
    import scripts.cnz_restore_compose_contract as contract

    destination = tmp_path / "isolated.json"
    real_fsync = contract.os.fsync
    calls = 0

    def fail_second_fsync(fd):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("simulated directory fsync failure")
        return real_fsync(fd)

    monkeypatch.setattr(contract.os, "fsync", fail_second_fsync)
    with pytest.raises(OSError, match="directory fsync"):
        _write_private_output(destination, b"complete-json")
    assert not destination.exists()
    assert list(tmp_path.iterdir()) == []


def test_F9_cli_rejects_group_readable_rendered_input(tmp_path, monkeypatch, capsys, release_project):
    source = tmp_path / "rendered.json"
    images_source = tmp_path / "image-ids.json"
    output = tmp_path / "isolated.json"
    source.write_text(json.dumps(valid_config(release_project)), encoding="utf-8")
    source.chmod(0o644)
    images_source.write_text(json.dumps(image_ids()), encoding="utf-8")
    images_source.chmod(0o600)
    monkeypatch.setattr(sys, "argv", [
        "cnz_restore_compose_contract.py", str(source), str(output), PROJECT, str(release_project),
        "--image-ids", str(images_source),
    ])
    from scripts.cnz_restore_compose_contract import main

    assert main() == 2
    assert "F9" in capsys.readouterr().err
    assert not output.exists()


def test_F9_cli_rejects_symlinked_rendered_input(tmp_path, monkeypatch, capsys, release_project):
    source = tmp_path / "rendered.json"
    target = tmp_path / "private-rendered.json"
    images_source = tmp_path / "image-ids.json"
    output = tmp_path / "isolated.json"
    target.write_text(json.dumps(valid_config(release_project)), encoding="utf-8")
    target.chmod(0o600)
    source.symlink_to(target)
    images_source.write_text(json.dumps(image_ids()), encoding="utf-8")
    images_source.chmod(0o600)
    monkeypatch.setattr(sys, "argv", [
        "cnz_restore_compose_contract.py", str(source), str(output), PROJECT, str(release_project),
        "--image-ids", str(images_source),
    ])
    from scripts.cnz_restore_compose_contract import main

    assert main() == 2
    assert not output.exists()
    assert "REJECTED" in capsys.readouterr().err


def test_F10_pins_snapshot_image_ids_even_when_running_frontend_has_drifted():
    expected_refs = {**IMAGES, "ollama": OLLAMA_IMAGE}
    snapshot_ids = image_ids()
    snapshot_refs = image_refs()
    running_ids = {**snapshot_ids, "frontend": f"sha256:{'f' * 64}"}
    source_by_container = {container: service for service, container in SOURCE_CONTAINERS.items()}

    def runner(args, **_kwargs):
        if args[1] == "inspect" and args[2] == "--format":
            service = source_by_container[args[-1]]
            output = f"{expected_refs[service]}|{running_ids[service]}|true|cnz-weknora\n"
        elif args[-1] in snapshot_ids.values():
            service = next(name for name, image_id in snapshot_ids.items() if image_id == args[-1])
            output = f"{snapshot_ids[service]}|{json.dumps([snapshot_refs[service]])}\n"
        else:
            service = next(name for name, image_ref in snapshot_refs.items() if image_ref == args[-1])
            output = f"{snapshot_ids[service]}\n"
        return type("Result", (), {"returncode": 0, "stdout": output})()

    assert running_ids["frontend"] != snapshot_ids["frontend"]
    verified_ids, verified_refs = verify_runtime_images("docker", snapshot_ids, runner)
    assert verified_ids == snapshot_ids
    assert verified_refs == snapshot_refs


def test_F10_rejects_missing_image_id_manifest(release_project):
    with pytest.raises(RestoreConfigError, match="F10"):
        isolate_config(valid_config(release_project), PROJECT, release_project, {}, image_refs())


@pytest.mark.parametrize("bad_ref", [
    "wrong/repository@sha256:" + "a" * 64,
    "cnz-weknora-app:mutable",
    "cnz-weknora-app@sha256:short",
])
def test_F10_isolate_rejects_unpinned_or_wrong_repository_digest(release_project, bad_ref):
    refs = image_refs()
    refs["app"] = bad_ref
    with pytest.raises(RestoreConfigError, match="F10.*immutable snapshot reference"):
        isolate_config(valid_config(release_project), PROJECT, release_project, image_ids(), refs)


@pytest.mark.parametrize("failure", [
    "container_ref", "container_id", "inspect_failed", "exec_error", "timeout", "not_running",
    "wrong_project", "cache_inspect_failed", "digest_inspect_failed", "snapshot_cache_mismatch",
    "missing_digest", "wrong_digest_repository", "malformed_snapshot_id",
])
def test_F10_rejects_missing_or_mismatched_snapshot_image_identity(failure):
    expected_refs = {**IMAGES, "ollama": OLLAMA_IMAGE}
    expected_ids = image_ids()
    snapshot_refs = image_refs()
    source_by_container = {container: service for service, container in SOURCE_CONTAINERS.items()}

    def runner(args, **_kwargs):
        if failure == "exec_error" and args[-1] == SOURCE_CONTAINERS["app"]:
            raise FileNotFoundError("docker missing")
        if failure == "timeout" and args[-1] == SOURCE_CONTAINERS["app"]:
            raise subprocess.TimeoutExpired(args, timeout=10)
        if args[1] == "inspect" and args[2] == "--format":
            service = source_by_container[args[-1]]
            if failure == "inspect_failed" and service == "app":
                return type("Result", (), {"returncode": 1, "stdout": ""})()
            reference = "wrong/app:latest" if failure == "container_ref" and service == "app" else expected_refs[service]
            running_id = "invalid" if failure == "container_id" and service == "app" else expected_ids[service]
            running = "false" if failure == "not_running" and service == "app" else "true"
            compose_project = "other-stack" if failure == "wrong_project" and service == "app" else "cnz-weknora"
            output = f"{reference}|{running_id}|{running}|{compose_project}\n"
        else:
            service = next(name for name, image_id in expected_ids.items() if image_id == args[-1] or snapshot_refs[name] == args[-1])
            if failure == "cache_inspect_failed" and args[-1] == expected_ids[service] and service == "app":
                return type("Result", (), {"returncode": 1, "stdout": ""})()
            if args[-1] == expected_ids[service]:
                if failure == "missing_digest" and service == "app":
                    digests = []
                elif failure == "wrong_digest_repository" and service == "app":
                    digests = ["wrong/repository@sha256:" + "f" * 64]
                else:
                    digests = [snapshot_refs[service]]
                image_id = f"sha256:{'f' * 64}" if failure == "snapshot_cache_mismatch" and service == "app" else expected_ids[service]
                output = f"{image_id}|{json.dumps(digests)}\n"
            else:
                if failure == "digest_inspect_failed" and service == "app":
                    return type("Result", (), {"returncode": 1, "stdout": ""})()
                output = f"{expected_ids[service]}\n"
        return type("Result", (), {"returncode": 0, "stdout": output})()

    if failure == "malformed_snapshot_id":
        expected_ids["app"] = "invalid"
    with pytest.raises(RestoreConfigError, match="F10"):
        verify_runtime_images("docker", expected_ids, runner)


def test_F11_accepts_only_exact_restored_public_table_baseline():
    before = b"public.knowledge|1\npublic.resources|1\npublic.users|2\n"
    assert verify_database_table_counts(before, before) == 3
    for restored in (
        b"public.knowledge|1\npublic.resources|2\npublic.users|2\n",
        b"public.knowledge|1\npublic.users|2\n",
        b"public.knowledge|1\npublic.resources|1\npublic.resources|1\n",
        b"public.resources|1\npublic.knowledge|1\n",
        b"",
        b"public.knowledge|one\n",
    ):
        with pytest.raises(RestoreConfigError, match="F11"):
            verify_database_table_counts(before, restored)
