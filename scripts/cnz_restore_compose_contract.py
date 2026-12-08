#!/usr/bin/env python3
"""Turn the deployed CNZ Compose model into a sealed, isolated restore model.

The module is importable for unit tests and executable from stdin on yunan-101.
The rendered Compose document can contain production environment values; callers
must keep both input and output private (0600) and never print the document.
"""
from __future__ import annotations

import argparse
import copy
import json
import os
import re
import stat
import subprocess
import sys
import tempfile
from pathlib import Path


SERVICES = {"app", "frontend", "docreader", "postgres", "redis", "ollama"}
SERVICE_FIELDS = {
    "app": {"build", "command", "container_name", "depends_on", "entrypoint", "environment", "extra_hosts", "healthcheck", "image", "networks", "ports", "restart", "volumes", "pull_policy", "labels"},
    "frontend": {"build", "command", "container_name", "depends_on", "entrypoint", "environment", "image", "networks", "restart", "ports", "pull_policy", "labels"},
    "docreader": {"build", "command", "container_name", "entrypoint", "environment", "expose", "extra_hosts", "healthcheck", "image", "networks", "restart", "volumes", "pull_policy", "labels"},
    "postgres": {"command", "container_name", "entrypoint", "environment", "healthcheck", "image", "networks", "restart", "stop_grace_period", "volumes", "pull_policy", "labels"},
    "redis": {"command", "container_name", "entrypoint", "healthcheck", "image", "networks", "restart", "volumes", "pull_policy", "labels"},
    "ollama": {"command", "container_name", "entrypoint", "environment", "healthcheck", "image", "networks", "volumes", "pull_policy", "labels"},
}
SOURCE_CONTAINERS = {
    "app": "cnz-weknora-app",
    "frontend": "cnz-weknora-frontend",
    "docreader": "cnz-weknora-docreader",
    "postgres": "cnz-weknora-postgres",
    "redis": "cnz-weknora-redis",
    "ollama": "cnz-weknora-ollama",
}
IMAGES = {
    "app": "cnz-weknora-app:dev",
    "frontend": "cnz-weknora-ui:dev",
    "docreader": "cnz-weknora-docreader:dev",
    "postgres": "paradedb/paradedb:v0.25.11-pg17",
    "redis": "redis:7.0-alpine",
}
VOLUMES = {
    "data-files": {"app": "/data/files"},
    "docreader-tmp": {
        "app": "/tmp/docreader",
        "docreader": "/tmp/docreader",
    },
    "postgres-data": {"postgres": "/var/lib/postgresql/data"},
    "redis-data": {"redis": "/data"},
    "ollama-data": {"ollama": "/root/.ollama"},
}
PROJECT_RE = re.compile(r"^cnz-restore-[0-9]{8}T[0-9]{6}Z-[0-9a-f]{8}$")
NETWORK_KEY = "WeKnora-network"
CNZ_PROFILE = "cnz-knowledge-admin"
APP_SERVICE_ENDPOINTS = {
    "DB_HOST": "postgres",
    "REDIS_ADDR": "redis:6379",
    "OLLAMA_BASE_URL": "http://ollama:11434",
}
STATIC_HEALTHCHECKS = {
    "app": {"test": ["CMD", "curl", "-f", "http://localhost:8080/health"], "interval": "30s", "timeout": "10s", "retries": 3, "start_period": "1m0s"},
    "docreader": {"test": ["CMD", "grpc_health_probe", "-addr=localhost:50051"], "interval": "30s", "timeout": "10s", "retries": 3, "start_period": "1m0s"},
    "redis": {"test": ["CMD", "redis-cli", "ping"], "interval": "5s", "timeout": "3s", "retries": 20},
    "ollama": {"test": ["CMD", "ollama", "list"], "interval": "15s", "timeout": "10s", "retries": 6, "start_period": "15s"},
}
OLLAMA_IMAGE = (
    "ollama/ollama@sha256:b2f0122c476bc9fe7ce679d8bb4bd555351e25e2554eefb156f61cb0a89cf429"
)
PG_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
IMAGE_ID_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
TABLE_COUNT_RE = re.compile(r"^(public\.[A-Za-z_][A-Za-z0-9_]*)\|([0-9]+)$")


class RestoreConfigError(ValueError):
    pass


def parse_database_table_counts(payload: bytes) -> dict[str, int]:
    """Parse deterministic `schema.table|count` output without accepting omissions."""
    try:
        text = payload.decode("ascii")
    except UnicodeDecodeError as exc:
        raise RestoreConfigError("F11: table-count output is not ASCII") from exc
    rows: dict[str, int] = {}
    previous = ""
    for line in text.splitlines():
        match = TABLE_COUNT_RE.fullmatch(line)
        if not match:
            raise RestoreConfigError("F11: table-count output is malformed")
        table, count = match.groups()
        if table in rows or (previous and table <= previous):
            raise RestoreConfigError("F11: table-count rows are duplicated or unordered")
        rows[table] = int(count)
        previous = table
    if not rows:
        raise RestoreConfigError("F11: table-count output is empty")
    return rows


def verify_database_table_counts(snapshot: bytes, restored: bytes) -> int:
    """Require identical public table names and row counts; return checked table count."""
    expected = parse_database_table_counts(snapshot)
    actual = parse_database_table_counts(restored)
    if expected != actual:
        raise RestoreConfigError("F11: restored database table-count baseline differs")
    return len(expected)


def isolate_config(
    raw: dict,
    project: str,
    release_project: Path,
    verified_image_ids: dict[str, str],
    verified_image_refs: dict[str, str] | None = None,
) -> dict:
    """Validate the released CNZ topology, then make every runtime resource unique.

    Failure cases:
    F1 malformed/random project identity: no Compose model is emitted.
    F2 unexpected services, networks, volumes, or host bindings: refuse.
    F3 any host port, external volume/network, host-mode network, privileged
       setting, device, or Docker socket: refuse before resource creation.
    F4 a bind mount other than the released config file: refuse.
    F5 registration/OIDC/profile differs from the closed CNZ contract: refuse.
    F6 image references or storage mounts differ from the released WeKnora stack: refuse.
    F7 build definitions are removed, image pulls are disabled, and restart
       policies are disabled; recovery cannot build, pull, or daemonize services.
    F8 all generated names and labels are scoped to the unique restore project.
    F9 input configuration must be a private regular file; output is atomically
       published with private mode and never overwrites an existing path.
    F10 each snapshot image ID and immutable RepoDigest must resolve to the captured
        manifest; isolated services use the immutable digest references.
    F11 restored public-table names and row counts must exactly match the snapshot.
    """
    if not PROJECT_RE.fullmatch(project):
        raise RestoreConfigError("F1: invalid temporary restore project name")
    config = copy.deepcopy(raw)
    if "secrets" in config or "configs" in config:
        raise RestoreConfigError("F3: top-level secrets/configs are forbidden")
    if set(config) - {"name", "services", "volumes", "networks"}:
        raise RestoreConfigError("F2: unexpected top-level Compose configuration")
    if set(verified_image_ids) != SERVICES or any(
        not isinstance(image_id, str) or not IMAGE_ID_RE.fullmatch(image_id)
        for image_id in verified_image_ids.values()
    ):
        raise RestoreConfigError("F10: verified image ID set is incomplete or malformed")
    if verified_image_refs is None or set(verified_image_refs) != SERVICES:
        raise RestoreConfigError("F10: immutable image reference set is incomplete")
    for name, image_ref in verified_image_refs.items():
        expected_repository = IMAGES.get(name, OLLAMA_IMAGE).split("@", 1)[0].rsplit(":", 1)[0]
        if (
            not isinstance(image_ref, str)
            or not re.fullmatch(r"[a-z0-9._/-]+@sha256:[0-9a-f]{64}", image_ref)
            or image_ref.split("@", 1)[0] != expected_repository
            or (name == "ollama" and image_ref != OLLAMA_IMAGE)
        ):
            raise RestoreConfigError(f"F10: immutable snapshot reference is invalid: {name}")
    services = config.get("services")
    if not isinstance(services, dict) or set(services) != SERVICES:
        raise RestoreConfigError("F2: unexpected Compose service set")
    volumes = config.get("volumes")
    if not isinstance(volumes, dict) or set(volumes) != set(VOLUMES):
        raise RestoreConfigError("F2: unexpected Compose volume set")
    networks = config.get("networks")
    if not isinstance(networks, dict) or set(networks) != {NETWORK_KEY}:
        raise RestoreConfigError("F2: unexpected Compose network set")

    app_env = services["app"].get("environment")
    if not isinstance(app_env, dict):
        raise RestoreConfigError("F5: app environment is not rendered as a mapping")
    if (
        str(app_env.get("DISABLE_REGISTRATION", "")).lower() != "true"
        or str(app_env.get("OIDC_AUTH_ENABLE", "")).lower() != "false"
        or app_env.get("OIDC_AUTH_PKCE_ENABLED") != "true"
        or app_env.get("WEKNORA_FEATURE_PROFILE") != CNZ_PROFILE
        or any(app_env.get(key) != value for key, value in APP_SERVICE_ENDPOINTS.items())
    ):
        raise RestoreConfigError("F5: CNZ auth/profile/internal-service endpoint guard failed")
    if services["ollama"].get("image") != OLLAMA_IMAGE:
        raise RestoreConfigError("F6: Ollama image is not the pinned CNZ image")

    try:
        release_info = release_project.lstat()
        config_dir = release_project / "config"
        config_info = config_dir.lstat()
        config_file = config_dir / "config.yaml"
        config_info_file = config_file.lstat()
    except OSError as exc:
        raise RestoreConfigError("F4: released config path is missing") from exc
    if (
        stat.S_ISLNK(release_info.st_mode)
        or not stat.S_ISDIR(release_info.st_mode)
        or stat.S_ISLNK(config_info.st_mode)
        or not stat.S_ISDIR(config_info.st_mode)
        or stat.S_ISLNK(config_info_file.st_mode)
        or not stat.S_ISREG(config_info_file.st_mode)
    ):
        raise RestoreConfigError("F4: released config must be a real file under the release directory")
    expected_bind = config_file.resolve(strict=True)
    seen_mounts: dict[str, dict[str, str]] = {name: {} for name in SERVICES}
    for service_name, service in services.items():
        if set(service) - SERVICE_FIELDS[service_name]:
            unexpected = sorted(set(service) - SERVICE_FIELDS[service_name])[0]
            raise RestoreConfigError(f"F3: unsupported Compose service field: {service_name}.{unexpected}")
        if "secrets" in service or "configs" in service:
            raise RestoreConfigError(f"F3: service secrets/configs are forbidden: {service_name}")
        extra_hosts = service.pop("extra_hosts", None)
        if extra_hosts not in (None, [], ["host.docker.internal=host-gateway"]) or (
            extra_hosts and service_name not in {"app", "docreader"}
        ):
            raise RestoreConfigError(f"F3: unexpected host mapping: {service_name}")
        # The source runtime may need host-gateway mappings. The restore removes
        # those mappings and publishes no ports, but an internal bridge alone
        # does not prove that host services are unreachable.
        if any(
            service.get(key)
            for key in (
                "privileged", "network_mode", "pid", "ipc", "devices",
                "device_cgroup_rules", "volumes_from", "runtime",
                "security_opt", "configs", "secrets",
            )
        ):
            raise RestoreConfigError(f"F3: forbidden host isolation setting: {service_name}")
        if service.get("cap_add"):
            raise RestoreConfigError(f"F3: extra capabilities are forbidden: {service_name}")
        if set(service.get("networks") or {}) != {NETWORK_KEY}:
            raise RestoreConfigError(f"F2: service is outside the private CNZ network: {service_name}")
        for mount in service.get("volumes", []):
            if not isinstance(mount, dict):
                raise RestoreConfigError(f"F2: malformed volume mount: {service_name}")
            target = str(mount.get("target") or "")
            kind = mount.get("type")
            if kind == "bind":
                source = Path(str(mount.get("source") or "")).resolve()
                if service_name != "app" or target != "/app/config/config.yaml" or source != expected_bind:
                    raise RestoreConfigError(f"F4: unexpected host bind mount: {service_name}")
                mount["read_only"] = True
                continue
            if kind != "volume":
                raise RestoreConfigError(f"F2: unsupported mount type: {service_name}")
            source = str(mount.get("source") or "")
            if source not in VOLUMES or VOLUMES[source].get(service_name) != target:
                raise RestoreConfigError(f"F6: unexpected data-volume mount: {service_name}:{target}")
            if source in seen_mounts[service_name]:
                raise RestoreConfigError(f"F6: duplicate data-volume mount: {service_name}:{source}")
            seen_mounts[service_name][source] = target
        if service.get("ports"):
            # The caller must use the tested !reset override; never silently strip a
            # published port after Compose rendered it, as that would hide a bad merge.
            raise RestoreConfigError(f"F3: published host ports remain: {service_name}")
        if service.get("external_links") or service.get("links"):
            raise RestoreConfigError(f"F3: cross-project links are forbidden: {service_name}")
        command = service.get("command")
        entrypoint = service.get("entrypoint")
        if service_name == "redis":
            if (
                not isinstance(command, list)
                or command[:4] != ["redis-server", "--appendonly", "yes", "--requirepass"]
                or len(command) != 5
                or not isinstance(command[4], str)
                or not command[4]
                or ("entrypoint" in service and entrypoint is not None)
            ):
                raise RestoreConfigError("F3: Redis startup command differs from the expected service contract")
        elif ("command" in service and command is not None) or ("entrypoint" in service and entrypoint is not None):
            raise RestoreConfigError(f"F3: custom startup command is forbidden: {service_name}")
        if service_name in STATIC_HEALTHCHECKS:
            if service.get("healthcheck") != STATIC_HEALTHCHECKS[service_name]:
                raise RestoreConfigError(f"F3: healthcheck differs from the release contract: {service_name}")
        elif service_name == "postgres":
            healthcheck = service.get("healthcheck")
            pg_env = service.get("environment") or {}
            pg_user = pg_env.get("POSTGRES_USER", "")
            pg_database = pg_env.get("POSTGRES_DB", "")
            if not PG_IDENTIFIER_RE.fullmatch(pg_user) or not PG_IDENTIFIER_RE.fullmatch(pg_database):
                raise RestoreConfigError("F3: PostgreSQL healthcheck identifiers are unsafe")
            expected_test = [
                "CMD-SHELL",
                f"pg_isready -U {pg_user} -d {pg_database}",
            ]
            expected_healthcheck = {
                "test": expected_test,
                "interval": "10s",
                "timeout": "10s",
                "retries": 3,
                "start_period": "30s",
            }
            if not pg_env.get("POSTGRES_USER") or not pg_env.get("POSTGRES_DB") or healthcheck != expected_healthcheck:
                raise RestoreConfigError("F3: PostgreSQL healthcheck differs from the release contract")
            # Do not execute interpolated identifiers through a shell in the restore stack.
            service["healthcheck"]["test"] = ["CMD", "pg_isready", "-U", pg_user, "-d", pg_database]

    expected_mounts = {service: {} for service in SERVICES}
    for volume, mappings in VOLUMES.items():
        for service, target in mappings.items():
            expected_mounts[service][volume] = target
    if seen_mounts != expected_mounts:
        raise RestoreConfigError("F6: storage mount set differs from the CNZ layout")

    for name, definition in volumes.items():
        if definition.get("external") or definition.get("driver", "local") != "local":
            raise RestoreConfigError(f"F3: external/non-local volume is forbidden: {name}")
        if definition.get("driver_opts"):
            raise RestoreConfigError(f"F3: host-backed volume is forbidden: {name}")
        definition["name"] = f"{project}-{name}"
        definition["external"] = False
        definition["driver"] = "local"
        definition["labels"] = {
            "cnz.restore.managed": "true",
            "cnz.restore.project": project,
        }

    network = networks[NETWORK_KEY]
    if network.get("external") or network.get("driver_opts"):
        raise RestoreConfigError("F3: external/host-backed network is forbidden")
    if network.get("driver") not in (None, "bridge"):
        raise RestoreConfigError("F3: restore network must use the local bridge driver")
    if network.get("ipam") or network.get("enable_ipv6") or network.get("attachable"):
        raise RestoreConfigError("F3: custom network routing is forbidden")
    network.update(
        {
            "name": f"{project}-network",
            "driver": "bridge",
            "internal": True,
            "external": False,
            "labels": {
                "cnz.restore.managed": "true",
                "cnz.restore.project": project,
            },
        }
    )

    for name, service in services.items():
        image = service.get("image")
        expected_image = IMAGES.get(name, OLLAMA_IMAGE)
        if image != expected_image:
            raise RestoreConfigError(f"F6: image reference differs from the CNZ release: {name}")
        service["container_name"] = f"{project}-{name}"
        service["image"] = verified_image_refs[name]
        service["restart"] = "no"
        # Restore must use a prevalidated local image cache; never contact a registry.
        service["pull_policy"] = "never"
        service.pop("build", None)
        service["labels"] = {
            **service.get("labels", {}),
            "cnz.restore.managed": "true",
            "cnz.restore.project": project,
            "cnz.restore.expected_image_id": verified_image_ids[name],
        }

    config["name"] = project
    return config


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw_config", type=Path)
    parser.add_argument("output_config", type=Path)
    parser.add_argument("project")
    parser.add_argument("release_project", type=Path)
    parser.add_argument("--image-ids", required=True, type=Path)
    parser.add_argument("--docker", default="docker")
    args = parser.parse_args()
    try:
        raw = _read_private_input(args.raw_config)
        expected_image_ids = _read_private_input(args.image_ids)
        image_ids, image_refs = verify_runtime_images(args.docker, expected_image_ids)
        isolated = isolate_config(raw, args.project, args.release_project, image_ids, image_refs)
        payload = json.dumps(isolated, separators=(",", ":")).encode("utf-8")
        _write_private_output(args.output_config, payload)
    except (OSError, UnicodeError, json.JSONDecodeError, RestoreConfigError) as exc:
        print(f"RESTORE_CONFIG_REJECTED: {exc}", file=sys.stderr)
        return 2
    print("RESTORE_CONFIG_OK services=6 published_ports=0 internal_network=1 isolated_volumes=5")
    return 0


def verify_runtime_images(
    docker_executable: str = "docker",
    expected_image_ids: dict[str, str] | None = None,
    runner=subprocess.run,
) -> tuple[dict[str, str], dict[str, str]]:
    """Verify snapshot-pinned local images and the active CNZ service references."""
    if expected_image_ids is None or set(expected_image_ids) != set(SERVICES) or any(
        not isinstance(image_id, str) or not IMAGE_ID_RE.fullmatch(image_id)
        for image_id in expected_image_ids.values()
    ):
        raise RestoreConfigError("F10: snapshot image ID manifest is incomplete or malformed")
    image_ids: dict[str, str] = {}
    image_refs: dict[str, str] = {}
    for service, expected_ref in (IMAGES | {"ollama": OLLAMA_IMAGE}).items():
        container = SOURCE_CONTAINERS[service]
        try:
            inspect = runner(
                [
                    docker_executable,
                    "inspect",
                    "--format",
                    '{{.Config.Image}}|{{.Image}}|{{.State.Running}}|{{index .Config.Labels "com.docker.compose.project"}}',
                    container,
                ],
                capture_output=True, text=True, check=False, timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RestoreConfigError(f"F10: cannot execute the Docker image inspector: {service}") from exc
        if inspect.returncode != 0:
            raise RestoreConfigError(f"F10: cannot inspect active CNZ image: {service}")
        parts = inspect.stdout.strip().split("|")
        if (
            len(parts) != 4
            or parts[0] != expected_ref
            or not IMAGE_ID_RE.fullmatch(parts[1])
            or parts[2] != "true"
            or parts[3] != "cnz-weknora"
        ):
            raise RestoreConfigError(f"F10: active CNZ container reference/state mismatch: {service}")
        snapshot_id = expected_image_ids[service]
        try:
            cached = runner(
                [docker_executable, "image", "inspect", "--format", "{{.Id}}|{{json .RepoDigests}}", snapshot_id],
                capture_output=True, text=True, check=False, timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RestoreConfigError(f"F10: cannot inspect the cached CNZ image: {service}") from exc
        if cached.returncode != 0:
            raise RestoreConfigError(f"F10: snapshot image is not available in the local cache: {service}")
        cached_parts = cached.stdout.strip().split("|", 1)
        if len(cached_parts) != 2 or cached_parts[0] != snapshot_id:
            raise RestoreConfigError(f"F10: snapshot image cache identity differs from metadata: {service}")
        try:
            repo_digests = json.loads(cached_parts[1])
        except json.JSONDecodeError as exc:
            raise RestoreConfigError(f"F10: snapshot RepoDigests are malformed: {service}") from exc
        expected_repository = expected_ref.split("@", 1)[0].rsplit(":", 1)[0]
        candidates = sorted(
            candidate for candidate in repo_digests or []
            if isinstance(candidate, str)
            and re.fullmatch(r"[a-z0-9._/-]+@sha256:[0-9a-f]{64}", candidate)
            and candidate.split("@", 1)[0] == expected_repository
        ) if isinstance(repo_digests, list) else []
        if service == "ollama":
            candidates = [OLLAMA_IMAGE] if OLLAMA_IMAGE in candidates else []
        if not candidates:
            raise RestoreConfigError(f"F10: snapshot image has no immutable CNZ RepoDigest: {service}")
        image_ref = candidates[0]
        try:
            digest_inspect = runner(
                [docker_executable, "image", "inspect", "--format", "{{.Id}}", image_ref],
                capture_output=True, text=True, check=False, timeout=10,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RestoreConfigError(f"F10: cannot resolve immutable snapshot digest: {service}") from exc
        if digest_inspect.returncode != 0 or digest_inspect.stdout.strip() != snapshot_id:
            raise RestoreConfigError(f"F10: snapshot RepoDigest does not resolve to its image ID: {service}")
        image_ids[service] = snapshot_id
        image_refs[service] = image_ref
    return image_ids, image_refs


def _write_private_output(destination: Path, payload: bytes) -> None:
    """Publish a complete mode-0600 document atomically, without replacing a path."""
    fd, temp_name = tempfile.mkstemp(prefix=".cnz-restore-config-", dir=destination.parent)
    temp_path = Path(temp_name)
    published = False
    temp_identity: tuple[int, int] | None = None
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "wb") as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
            info = os.fstat(output.fileno())
            temp_identity = (info.st_dev, info.st_ino)
        # A hard link is atomic and fails if the destination already exists.
        os.link(temp_path, destination)
        published = True
        dir_fd = os.open(destination.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)
    except OSError:
        if published and temp_identity is not None:
            try:
                current = destination.lstat()
                if (current.st_dev, current.st_ino) == temp_identity:
                    destination.unlink()
                    dir_fd = os.open(destination.parent, os.O_RDONLY)
                    try:
                        os.fsync(dir_fd)
                    finally:
                        os.close(dir_fd)
            except OSError:
                pass
        raise
    finally:
        try:
            os.close(fd)
        except OSError:
            pass
        temp_path.unlink(missing_ok=True)


def _read_private_input(source: Path) -> dict:
    """Read from the checked file descriptor so a path swap cannot bypass mode checks."""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(source, flags)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) & 0o077:
            raise RestoreConfigError("F9: rendered input must be a private regular file")
        with os.fdopen(fd, "r", encoding="utf-8") as input_file:
            value = json.load(input_file)
            if not isinstance(value, dict):
                raise RestoreConfigError("F9: rendered input must contain a Compose object")
            return value
    finally:
        try:
            os.close(fd)
        except OSError:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
