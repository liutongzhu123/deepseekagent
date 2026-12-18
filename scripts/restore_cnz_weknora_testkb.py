#!/usr/bin/env python3
"""Run a temporary, isolated CNZ restore exercise for the zqkb runtime from a verified snapshot.

Failure paths:
F1 unsupported target/path or non-main local checkout: no remote mutation.
F2 lock, live-stack, or yunan-persist preflight failure: create no restore resources.
F3 missing/incomplete/invalid snapshot or archive: do not import data.
F4 rendered Compose contract failure: create no containers, volumes, or network.
F5.1 absolute/escaping member paths, duplicate normalized paths, non-directory path ancestors, hard links, or special files: do not create restore resources.
F5.2 symlink is absolute, escapes the archive root, is dangling, targets another symlink, or has archive members nested beneath it: reject before resource creation.
F5.3 disk-space discovery fails or any inspected filesystem lacks the required margin: do not create restore resources.
F6 snapshot image is absent or its immutable RepoDigest does not resolve to the recorded image ID: do not start services; remove only this run's tagged resources.
F7 API-key tmpfs, import/count/health/synthetic-query failure: remove only tagged resources.
F8 cleanup failure: return failure and report only resources with this run's label.
F9 yunan-persist identity or health drift: stop the run and report protection failure.
F10 restored file/Redis/Ollama volume content or symlink target differs from its snapshot: do not start services.
F11 Docker data-root discovery fails, or an inspected filesystem has insufficient free space: do not create restore resources.
F12 missing, conflicting, symlinked, or mismatched deployment-source markers: do not restore from an unproven release.
F13 generated temporary project names must use lowercase Compose-safe UTC timestamps; reject an invalid generated name before creating restore resources.
F14 fingerprint commands can fail or a container can omit optional health state; fail closed and never hash a partial container/volume list.
F15 database restore failures expose only exact allowlisted stage/step markers, never command output, SQL text, or the API key.
F16 pg_restore reads the archive from stdin only when the filename argument is omitted; passing '-' is treated as an input path and aborts the isolated restore.
F17 PostgreSQL health can briefly pass on the initialization-only Unix socket; do not import until authenticated SQL succeeds over TCP.

F18 use an importable contract filename for the post-import table comparison.
F19 infrastructure-only mode is explicit, never consumes a key, and has distinct verification and cleanup markers.

F20 require unambiguous, mode-specific verification followed by exactly one cleanup marker.

F21 ParadeDB preloads schemas in the default DB and template1. Use template0 only inside this run’s tagged container.

F22 use IPv4 loopback and bounded retries for the isolated frontend, requiring HTTP 200.

The live restore transaction runs only from a clean checkout of GitHub main. It
never changes the running CNZ stack and always deletes the temporary copy.
"""
from __future__ import annotations

import argparse
import base64
import importlib.util
import json
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "deploy_cnz_weknora_testkb", ROOT / "scripts/deploy_cnz_weknora_testkb.py"
)
assert SPEC and SPEC.loader
base = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(base)

TARGETS = {"yunan-101"}
BACKUP_RE = re.compile(r"^/var/backups/cnz-weknora/[A-Za-z0-9_.-]+$")

_PREFLIGHT = r'''set -Eeuo pipefail
backup="$1"; root=/opt/cnz-weknora
case "$backup" in /var/backups/cnz-weknora/*) ;; *) echo F1_BACKUP_PATH; exit 21 ;; esac
backup="$(realpath -e -- "$backup")"
case "$backup" in /var/backups/cnz-weknora/*) ;; *) echo F1_BACKUP_PATH; exit 21 ;; esac
test -d "$root" && test ! -L "$root"
test -d /var/backups/cnz-weknora && test ! -L /var/backups/cnz-weknora
test -f "$root/.deploy.lock" && test ! -L "$root/.deploy.lock"
exec 9>>"$root/.deploy.lock"
flock -n 9 || { echo F2_DEPLOY_LOCKED; exit 40; }
phase=preflight; restore_project=""; temp_dir=""; persist_before=""; cnz_before=""; api_key_file=""
set +x
umask 077

fingerprint_source() {
  python3 - "$1" <<'PY'
import hashlib, os, stat, sys
from pathlib import Path
root=Path(sys.argv[1]); digest=hashlib.sha256()
for path in sorted(root.rglob("*"), key=lambda p: p.relative_to(root).as_posix()):
    rel=path.relative_to(root).as_posix()
    if rel == ".env" or ".git" in path.relative_to(root).parts: continue
    mode=stat.S_IMODE(path.lstat().st_mode)
    if path.is_symlink(): kind,payload=b"L",os.readlink(path).encode()
    elif path.is_dir(): kind,payload=b"D",b""
    elif path.is_file(): kind,payload=b"F",path.read_bytes()
    else: raise SystemExit(2)
    digest.update(kind+mode.to_bytes(4,"big")+rel.encode()+b"\0")
    digest.update(len(payload).to_bytes(8,"big")); digest.update(payload)
print(digest.hexdigest())
PY
}

project_fingerprint() {
  local project="$1" expected_count="$2" expected_volumes="$3" containers volumes names labeled name container_id project_label running health expected_containers volume_identities expected_volume_identities
  if [ "$project" = yunan-persist ]; then
    names="yunan-persist-app-1 yunan-persist-frontend-1 yunan-persist-docreader-1 yunan-persist-postgres-1 yunan-persist-redis-1"
    containers=""
    for name in $names; do
      project_label="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$name")" || return 1
      test "$project_label" = yunan-persist || return 1
      running="$(docker inspect -f '{{.State.Running}}' "$name")" || return 1
      test "$running" = true || return 1
      health="$(docker inspect -f '{{.State.Health.Status}}' "$name")" || return 1
      test "$health" = healthy || return 1
      container_id="$(docker inspect -f '{{.Id}}' "$name")" || return 1
      containers+="$container_id"$'\n'
    done
    containers="$(printf '%s' "$containers" | sort)" || return 1
    labeled="$(docker ps -q --no-trunc --filter 'label=com.docker.compose.project=yunan-persist' | sort)" || return 1
    test "$containers" = "$labeled" || return 1
  elif [ "$project" = cnz-weknora ]; then
    names="cnz-weknora-app cnz-weknora-frontend cnz-weknora-docreader cnz-weknora-postgres cnz-weknora-redis cnz-weknora-ollama"
    expected_containers=""
    for name in $names; do
      project_label="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$name")" || return 1
      test "$project_label" = cnz-weknora || return 1
      running="$(docker inspect -f '{{.State.Running}}' "$name")" || return 1
      test "$running" = true || return 1
      if [ "$name" != cnz-weknora-frontend ]; then
        health="$(docker inspect -f '{{.State.Health.Status}}' "$name")" || return 1
        test "$health" = healthy || return 1
      fi
      container_id="$(docker inspect -f '{{.Id}}' "$name")" || return 1
      expected_containers+="$container_id"$'\n'
    done
    expected_containers="$(printf '%s' "$expected_containers" | sort)" || return 1
    labeled="$(docker ps -q --no-trunc --filter 'label=com.docker.compose.project=cnz-weknora')" || return 1
    labeled="$(printf '%s\n' "$labeled" | sed '/^$/d' | sort)" || return 1
    test "$expected_containers" = "$labeled" || return 1
    containers="$labeled"
  else
    containers="$(docker ps -q --filter "label=com.docker.compose.project=$project" | sort)" || return 1
  fi
  test "$(printf '%s\n' "$containers" | sed '/^$/d' | wc -l)" -eq "$expected_count" || return 1
  while IFS= read -r container; do
    [ -n "$container" ] || continue
    docker inspect -f '{{.Name}}|{{.Id}}|{{.State.Status}}|{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}} {{end}}{{end}}' "$container" || return 1
  done <<< "$containers" | sort > "$temp_dir/$project-containers.txt" || return 1
  volumes="$(while IFS= read -r container; do [ -n "$container" ] || continue; docker inspect -f '{{range .Mounts}}{{if eq .Type "volume"}}{{.Name}}{{"\n"}}{{end}}{{end}}' "$container" || exit 1; done <<< "$containers" | sed '/^$/d' | sort -u)" || return 1
  test "$(printf '%s\n' "$volumes" | sed '/^$/d' | wc -l)" -eq "$expected_volumes" || return 1
  if [ "$project" = cnz-weknora ]; then
    volume_identities="$(while IFS= read -r volume; do [ -n "$volume" ] || continue; docker volume inspect -f '{{index .Labels "com.docker.compose.project"}}|{{index .Labels "com.docker.compose.volume"}}' "$volume" || exit 1; done <<< "$volumes" | sed '/^$/d' | sort)" || return 1
    expected_volume_identities="$(printf '%s\n' cnz-weknora\|data-files cnz-weknora\|docreader-tmp cnz-weknora\|ollama-data cnz-weknora\|postgres-data cnz-weknora\|redis-data | sort)" || return 1
    test "$volume_identities" = "$expected_volume_identities" || return 1
  fi
  while IFS= read -r volume; do
    [ -n "$volume" ] || continue
    docker volume inspect -f '{{.Name}}|{{.Driver}}|{{.Mountpoint}}|{{index .Labels "com.docker.compose.project"}}|{{index .Labels "com.docker.compose.volume"}}' "$volume" || return 1
  done <<< "$volumes" | sort > "$temp_dir/$project-volumes.txt" || return 1
  cat "$temp_dir/$project-containers.txt" "$temp_dir/$project-volumes.txt" | sha256sum | cut -d' ' -f1 || return 1
}
restore_resources_absent() {
  local containers volumes networks
  containers="$(docker ps -aq --filter "label=cnz.restore.project=$restore_project")" || return 1
  volumes="$(docker volume ls -q --filter "label=cnz.restore.project=$restore_project")" || return 1
  networks="$(docker network ls -q --filter "label=cnz.restore.project=$restore_project")" || return 1
  test -z "$containers" && test -z "$volumes" && test -z "$networks"
}

cleanup_restore_resources() {
  local failures=0 resource label containers volumes networks
  containers="$(docker ps -aq --filter "label=cnz.restore.project=$restore_project" 2>/dev/null)" || failures=1
  for resource in $containers; do
    label="$(docker inspect -f '{{index .Config.Labels "cnz.restore.project"}}' "$resource" 2>/dev/null || true)"
    if [ "$label" = "$restore_project" ]; then docker rm -f "$resource" >/dev/null || failures=1; else failures=1; fi
  done
  volumes="$(docker volume ls -q --filter "label=cnz.restore.project=$restore_project" 2>/dev/null)" || failures=1
  for resource in $volumes; do
    label="$(docker volume inspect -f '{{index .Labels "cnz.restore.project"}}' "$resource" 2>/dev/null || true)"
    if [ "$label" = "$restore_project" ]; then docker volume rm "$resource" >/dev/null || failures=1; else failures=1; fi
  done
  networks="$(docker network ls -q --filter "label=cnz.restore.project=$restore_project" 2>/dev/null)" || failures=1
  for resource in $networks; do
    label="$(docker network inspect -f '{{index .Labels "cnz.restore.project"}}' "$resource" 2>/dev/null || true)"
    if [ "$label" = "$restore_project" ]; then docker network rm "$resource" >/dev/null || failures=1; else failures=1; fi
  done
  return "$failures"
}

on_exit() {
  local code=$? clean=0 persist_after="" cnz_after="" failed_phase="$phase"
  trap - EXIT HUP INT TERM
  set +e
  if [ -n "$restore_project" ]; then
    phase=cleanup
    cleanup_restore_resources || clean=1
    restore_resources_absent || clean=1
  fi
  if [ -n "$persist_before" ] && [ -n "$temp_dir" ]; then
    persist_after="$(project_fingerprint yunan-persist 5 3 2>/dev/null)" || clean=1
    if [ "$persist_after" != "$persist_before" ]; then echo F9_PERSISTENCE_DRIFT; clean=1; fi
    cnz_after="$(project_fingerprint cnz-weknora 6 5 2>/dev/null)" || clean=1
    if [ "$cnz_after" != "$cnz_before" ]; then echo F9_SOURCE_STACK_DRIFT; clean=1; fi
  fi
  if [ -n "$temp_dir" ]; then rm -rf -- "$temp_dir" || clean=1; fi
  if [ -n "$api_key_file" ]; then
    rm -f -- "$api_key_file" || clean=1
    test ! -e "$api_key_file" || clean=1
  fi
  if [ "$clean" -ne 0 ]; then
    if [ -n "$restore_project" ]; then
      docker ps -a --filter "label=cnz.restore.project=$restore_project" --format 'CNZ_RESTORE_REMAINS container={{.Names}}' 2>/dev/null
      docker volume ls --filter "label=cnz.restore.project=$restore_project" --format 'CNZ_RESTORE_REMAINS volume={{.Name}}' 2>/dev/null
      docker network ls --filter "label=cnz.restore.project=$restore_project" --format 'CNZ_RESTORE_REMAINS network={{.Name}}' 2>/dev/null
      if [ -n "$api_key_file" ] && [ -e "$api_key_file" ]; then echo "CNZ_RESTORE_REMAINS secret_file=$api_key_file"; fi
    fi
    echo F8_CLEANUP_INCOMPLETE
    exit 91
  fi
  if [ "$code" -eq 0 ]; then echo CNZ_RESTORE_CLEANED_OK; else echo "CNZ_RESTORE_FAILED_PHASE=$failed_phase"; fi
  exit "$code"
}
trap on_exit EXIT
trap 'exit 129' HUP
trap 'exit 130' INT TERM

verify_release_marker() {
  local expected="$1" directory="$2"
  if [ -f "$directory/DEPLOYED_FROM_MAIN" ] && [ ! -L "$directory/DEPLOYED_FROM_MAIN" ] \
    && [ ! -e "$directory/DEPLOYED_FROM_CODE" ] && [ ! -L "$directory/DEPLOYED_FROM_CODE" ]; then
    [ "$(wc -l < "$directory/DEPLOYED_FROM_MAIN")" -eq 1 ] \
      && [ "$(wc -c < "$directory/DEPLOYED_FROM_MAIN")" -eq 41 ] \
      && grep -Fxq "$expected" "$directory/DEPLOYED_FROM_MAIN"
  elif [ -f "$directory/DEPLOYED_FROM_CODE" ] && [ ! -L "$directory/DEPLOYED_FROM_CODE" ] \
    && [ ! -e "$directory/DEPLOYED_FROM_MAIN" ] && [ ! -L "$directory/DEPLOYED_FROM_MAIN" ]; then
    [ "$(wc -l < "$directory/DEPLOYED_FROM_CODE")" -eq 1 ] \
      && [ "$(wc -c < "$directory/DEPLOYED_FROM_CODE")" -eq 41 ] \
      && grep -Fxq "$expected" "$directory/DEPLOYED_FROM_CODE"
  else
    return 1
  fi
}

test -d "$backup" && test ! -L "$backup" && test ! -e "$backup/INCOMPLETE"
test "$(stat -c %a "$backup")" = 700
test -f "$backup/SHA256SUMS" && test -f "$backup/METADATA.txt"
test -f "$backup/database.dump" && test -s "$backup/database.contents.txt"
test -f "$backup/database-table-counts.txt"
test -f "$backup/files.tar.gz" && test -f "$backup/docreader-tmp.tar.gz" && test -f "$backup/redis-volume.tar.gz"
test -z "$(find "$backup" -mindepth 1 -maxdepth 1 ! -type f -print -quit)"
test -z "$(find "$backup" -type l -print -quit)"
test -z "$(find "$backup" -type f ! -perm 0600 -print -quit)"
(cd "$backup" && sha256sum -c SHA256SUMS >/dev/null)
python3 - "$backup/METADATA.txt" <<'PY'
import sys
values={}
for line in open(sys.argv[1], encoding="utf-8"):
    key, separator, value=line.rstrip("\n").partition("=")
    if not separator or not key or key in values: raise SystemExit(1)
    values[key]=value
required={"runtime_source_sha", "runtime_source_fingerprint", "runtime_config_sha256", "runtime_env_sha256", "database_schema", "database_size_bytes", "app_image_id", "frontend_image_id", "postgres_image_id", "docreader_image_id", "redis_image_id", "ollama_image_id"}
if not required.issubset(values): raise SystemExit(2)
PY
grep -Fxq 'database_schema=138|f' "$backup/METADATA.txt"
source_sha="$(awk -F= '$1=="runtime_source_sha" {print $2}' "$backup/METADATA.txt")"
[[ "$source_sha" =~ ^[[:xdigit:]]{40}$ ]]
release="$root/releases/$source_sha"; project="$release/source/WeKnora-0.9.1"
test -d "$root/releases" && test ! -L "$root/releases"
test -d "$release" && test ! -L "$release" && test "$(realpath -e "$release")" = "$release"
test -d "$release/source" && test ! -L "$release/source"
test -d "$project" && test ! -L "$project"
if ! verify_release_marker "$source_sha" "$release"; then echo F12_RELEASE_SOURCE_MARKER; exit 46; fi
test -f "$project/docker-compose.yml" && test ! -L "$project/docker-compose.yml"
test -f "$release/docker-compose.testkb.override.yml" && test ! -L "$release/docker-compose.testkb.override.yml"
source_fingerprint="$(awk -F= '$1=="runtime_source_fingerprint" {print $2}' "$backup/METADATA.txt")"
test "${#source_fingerprint}" -eq 64
test "$(fingerprint_source "$project")" = "$source_fingerprint"
test "$(stat -c %a "$project/.env")" = 600
test ! -L "$project/.env"
runtime_config_sha="$(awk -F= '$1=="runtime_config_sha256" {print $2}' "$backup/METADATA.txt")"
test "${#runtime_config_sha}" -eq 64
test "$(sha256sum "$project/config/config.yaml" | cut -d' ' -f1)" = "$runtime_config_sha"
runtime_env_sha="$(awk -F= '$1=="runtime_env_sha256" {print $2}' "$backup/METADATA.txt")"
test "${#runtime_env_sha}" -eq 64
test "$(sha256sum "$project/.env" | cut -d' ' -f1)" = "$runtime_env_sha"
for pair in app:cnz-weknora-app frontend:cnz-weknora-frontend postgres:cnz-weknora-postgres docreader:cnz-weknora-docreader redis:cnz-weknora-redis ollama:cnz-weknora-ollama; do
  field="${pair%%:*}"; container="${pair#*:}"
  [[ "$(grep -c "^${field}_image_id=" "$backup/METADATA.txt")" -eq 1 ]]
  expected_image_id="$(awk -F= -v key="${field}_image_id" '$1==key {print $2}' "$backup/METADATA.txt")"
  [[ "$expected_image_id" =~ ^sha256:[0-9a-f]{64}$ ]]
  test "$(docker image inspect -f '{{.Id}}' "$expected_image_id")" = "$expected_image_id"
  case "$field" in
    app) expected_ref=cnz-weknora-app:dev ;;
    frontend) expected_ref=cnz-weknora-ui:dev ;;
    postgres) expected_ref=paradedb/paradedb:v0.25.11-pg17 ;;
    docreader) expected_ref=cnz-weknora-docreader:dev ;;
    redis) expected_ref=redis:7.0-alpine ;;
    ollama) expected_ref=ollama/ollama@sha256:b2f0122c476bc9fe7ce679d8bb4bd555351e25e2554eefb156f61cb0a89cf429 ;;
  esac
  test "$(docker inspect -f '{{.Config.Image}}' "$container")" = "$expected_ref"
done

app_health="$(docker inspect -f '{{.State.Health.Status}}' cnz-weknora-app)"
pg_health="$(docker inspect -f '{{.State.Health.Status}}' cnz-weknora-postgres)"
redis_health="$(docker inspect -f '{{.State.Health.Status}}' cnz-weknora-redis)"
doc_health="$(docker inspect -f '{{.State.Health.Status}}' cnz-weknora-docreader)"
ollama_health="$(docker inspect -f '{{.State.Health.Status}}' cnz-weknora-ollama)"
test "$app_health" = healthy && test "$pg_health" = healthy && test "$redis_health" = healthy && test "$doc_health" = healthy && test "$ollama_health" = healthy
test "$(docker ps --filter label=com.docker.compose.project=yunan-persist --format '{{.Status}}' | grep -c '(healthy)' || true)" -eq 5
for container in cnz-weknora-app cnz-weknora-frontend cnz-weknora-docreader cnz-weknora-postgres cnz-weknora-redis cnz-weknora-ollama; do
  test "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$container")" = cnz-weknora
  test "$(docker inspect -f '{{.State.Running}}' "$container")" = true
done
new_restore_project_name() {
  local timestamp suffix
  timestamp="$(date -u +%Y%m%dt%H%M%Sz)"
  suffix="$(od -An -N4 -tx1 /dev/urandom | tr -d ' \n')"
  [[ "$timestamp" =~ ^[0-9]{8}t[0-9]{6}z$ && "$suffix" =~ ^[0-9a-f]{8}$ ]] || { echo F13_PROJECT_NAME; return 1; }
  printf 'cnz-restore-%s-%s\n' "$timestamp" "$suffix"
}
restore_project="$(new_restore_project_name)"
temp_dir="$(mktemp -d /var/tmp/cnz-restore.XXXXXX)"
chmod 0700 "$temp_dir"
persist_before="$(project_fingerprint yunan-persist 5 3)"
cnz_before="$(project_fingerprint cnz-weknora 6 5)"
test "$(docker ps --filter "label=cnz.restore.project=$restore_project" -q | wc -l)" -eq 0
test "$(docker volume ls --filter "label=cnz.restore.project=$restore_project" -q | wc -l)" -eq 0
test "$(docker network ls --filter "label=cnz.restore.project=$restore_project" -q | wc -l)" -eq 0
volume_verifier="$temp_dir/cnz_volume_archive.py"
printf '%s' '__VOLUME_VERIFIER_B64__' | base64 -d > "$volume_verifier"
chmod 0600 "$volume_verifier"
phase=archive_preflight
expanded_bytes="$(python3 - "$volume_verifier" "$backup" <<'PY'
import importlib.util, pathlib, sys
module_path=pathlib.Path(sys.argv[1])
spec=importlib.util.spec_from_file_location("cnz_volume_archive", module_path)
module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
root=pathlib.Path(sys.argv[2]); total=0
for name in ("files.tar.gz", "docreader-tmp.tar.gz", "redis-volume.tar.gz", "ollama-data.tar.gz"):
    path=root/name
    if not path.exists():
        if name == "ollama-data.tar.gz": continue
        raise SystemExit(10)
    total += module.validate_archive(str(path))
print(total)
PY
)"
dump_bytes="$(stat -c %s "$backup/database.dump")"
database_size_bytes="$(awk -F= '$1=="database_size_bytes" {print $2}' "$backup/METADATA.txt")"
[[ "$database_size_bytes" =~ ^[0-9]+$ ]]
if ! docker_root="$(docker info --format '{{.DockerRootDir}}')"; then
  printf 'F5_DOCKER_ROOT_INVALID\n'
  exit 50
fi
[[ -n "$docker_root" && "$docker_root" = /* && -d "$docker_root" ]] || { printf 'F5_DOCKER_ROOT_INVALID\n'; exit 50; }
docker_root_available_kib="$(df -Pk "$docker_root" | awk 'NR==2 {print $4}')"
backup_available_kib="$(df -Pk "$backup" | awk 'NR==2 {print $4}')"
temp_available_kib="$(df -Pk "$temp_dir" | awk 'NR==2 {print $4}')"
python3 - "$expanded_bytes" "$database_size_bytes" "$dump_bytes" "$docker_root_available_kib" "$backup_available_kib" "$temp_available_kib" <<'PY'
import re, sys
if any(not re.fullmatch(r"[0-9]+", value) for value in sys.argv[1:]):
    raise SystemExit("F5_DISK_SPACE_INVALID")
expanded, database, dump, docker_kib, backup_kib, temp_kib = map(int, sys.argv[1:])
required = expanded + database + dump + 4294967296
docker_available = docker_kib * 1024
side_margin = 64 * 1024 * 1024
if docker_available < required or backup_kib * 1024 < side_margin or temp_kib * 1024 < side_margin:
    print("F5_DISK_SPACE")
    raise SystemExit(51)
PY

phase=render_compose
cat > "$temp_dir/ports-reset.yml" <<'YAML'
services:
  app:
    ports: !reset []
  frontend:
    ports: !reset []
YAML
contract_source="$temp_dir/cnz_restore_contract.py"
printf '%s' '__CONTRACT_SOURCE_B64__' | base64 -d > "$contract_source"
chmod 0600 "$contract_source"
'''
_KEY_FILES = r'''test "$(findmnt -n -o FSTYPE -T /dev/shm)" = tmpfs || { echo F7_API_KEY_TMPFS; exit 62; }
api_key_file="$(mktemp /dev/shm/cnz-restore-api-key.XXXXXX)"
chmod 0600 "$api_key_file"
printf '%s' '__API_KEY_B64__' | base64 -d > "$api_key_file"
printf '%s' '__RETRIEVAL_REQUEST_B64__' | base64 -d > "$temp_dir/retrieval-request.json"
chmod 0600 "$api_key_file" "$temp_dir/retrieval-request.json"
'''
_RECOVER = r'''docker compose -p "$restore_project" --project-directory "$project" --env-file "$project/.env" \
  -f "$project/docker-compose.yml" -f "$release/docker-compose.testkb.override.yml" -f "$temp_dir/ports-reset.yml" \
  config --format json > "$temp_dir/raw.json"
chmod 0600 "$temp_dir/raw.json"
python3 - "$backup/METADATA.txt" "$temp_dir/image-ids.json" <<'PY'
import json, re, sys
mapping={"app":"app_image_id","frontend":"frontend_image_id","postgres":"postgres_image_id","docreader":"docreader_image_id","redis":"redis_image_id","ollama":"ollama_image_id"}
values={}
for line in open(sys.argv[1], encoding="utf-8"):
    key, separator, value=line.rstrip("\n").partition("=")
    if not separator or key in values: raise SystemExit(1)
    values[key]=value
images={name:values[key] for name,key in mapping.items()}
if any(not re.fullmatch(r"sha256:[0-9a-f]{64}", value) for value in images.values()): raise SystemExit(2)
with open(sys.argv[2], "x", encoding="utf-8") as output: json.dump(images, output, separators=(",",":"))
PY
chmod 0600 "$temp_dir/image-ids.json"
python3 "$contract_source" "$temp_dir/raw.json" "$temp_dir/isolated.json" "$restore_project" "$project" --image-ids "$temp_dir/image-ids.json"
chmod 0600 "$temp_dir/isolated.json"
restore_resources_absent

phase=create_isolated_resources
docker compose -p "$restore_project" -f "$temp_dir/isolated.json" create --no-build --pull never >/dev/null
created=1
for service in app frontend docreader postgres redis ollama; do
  container="$restore_project-$service"
  expected="$(docker inspect -f '{{index .Config.Labels "cnz.restore.expected_image_id"}}' "$container")"
  actual="$(docker inspect -f '{{.Image}}' "$container")"
  test -n "$expected" && test "$actual" = "$expected" || { phase=image_identity; echo F6_IMAGE_ID; exit 61; }
done

phase=restore_archives
restore_archive() {
  local service="$1" logical_volume="$2" archive="$3" entry="$4" image suffix
  suffix="${service}-${logical_volume}"
  image="$(docker inspect -f '{{.Image}}' "$restore_project-$service")"
  docker run --rm --name "$restore_project-extract-$suffix" --label "cnz.restore.project=$restore_project" --label cnz.restore.managed=true --network none --mount "type=volume,source=$restore_project-$logical_volume,target=/restore" \
    --mount "type=bind,source=$backup/$archive,target=/archive.tgz,readonly" --entrypoint "$entry" "$image" \
    -xzf /archive.tgz -C /restore
}
verify_restored_volume() {
  local service="$1" logical_volume="$2" archive="$3" entry image check
  image="$(docker inspect -f '{{.Image}}' "$restore_project-$service")"
  case "$service" in app) entry=/usr/bin/tar ;; *) entry=/bin/tar ;; esac
  check="$(docker run --rm --name "$restore_project-verify-$service-$logical_volume" \
    --label "cnz.restore.project=$restore_project" --label cnz.restore.managed=true --network none \
    --mount "type=volume,source=$restore_project-$logical_volume,target=/restore,readonly" \
    --entrypoint "$entry" "$image" -czf - -C /restore . \
    | python3 "$volume_verifier" "$backup/$archive")"
  [[ "$check" =~ ^CNZ_VOLUME_CONTENTS_OK\ entries=[0-9]+$ ]] || { echo F10_VOLUME_CHECK; return 1; }
  echo "CNZ_RESTORE_VOLUME_OK volume=$logical_volume ${check#CNZ_VOLUME_CONTENTS_OK }"
}
restore_archive app data-files files.tar.gz /usr/bin/tar
verify_restored_volume app data-files files.tar.gz
restore_archive app docreader-tmp docreader-tmp.tar.gz /usr/bin/tar
verify_restored_volume app docreader-tmp docreader-tmp.tar.gz
restore_archive redis redis-data redis-volume.tar.gz /bin/tar
verify_restored_volume redis redis-data redis-volume.tar.gz
volume_archive_count=3
if [ -f "$backup/ollama-data.tar.gz" ]; then
  restore_archive ollama ollama-data ollama-data.tar.gz /bin/tar
  verify_restored_volume ollama ollama-data ollama-data.tar.gz
  volume_archive_count=4
fi
echo "CNZ_RESTORE_VOLUME_ARCHIVES_OK=$volume_archive_count"

phase=restore_database
echo CNZ_RESTORE_DB_STEP=postgres_start
docker start "$restore_project-postgres" >/dev/null
echo CNZ_RESTORE_DB_STEP=postgres_wait
wait_for_postgres_sql() {
  local attempts="$1" delay="$2" attempt result
  for attempt in $(seq 1 "$attempts"); do
    if result="$(docker exec "$restore_project-postgres" sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -X -v ON_ERROR_STOP=1 -h 127.0.0.1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atqc "SELECT 1"' 2>/dev/null)" \
      && [ "$result" = "1" ]; then
      return 0
    fi
    if [ "$attempt" -lt "$attempts" ]; then sleep "$delay"; fi
  done
  return 1
}
if wait_for_postgres_sql 90 2; then
  echo CNZ_RESTORE_DB_STEP=postgres_ready
else
  echo F17_POSTGRES_SQL_NOT_READY
  exit 71
fi
prepare_restore_database() {
  local owner
  [[ "$restore_project" =~ ^cnz-restore-[0-9]{8}t[0-9]{6}z-[0-9a-f]{8}$ ]] || return 1
  owner="$(docker inspect -f '{{index .Config.Labels "cnz.restore.project"}}' "$restore_project-postgres")" || return 1
  test "$owner" = "$restore_project" || return 1
  # Preserve the bootstrap DB. This private cluster is removed by the exit trap.
  docker exec -i "$restore_project-postgres" sh -ceu '
    case "$POSTGRES_DB" in
      ""|*[!A-Za-z0-9_]*|postgres|template0|template1|paradedb|cnz_restore_bootstrap) exit 1 ;;
    esac
    PGPASSWORD="$POSTGRES_PASSWORD" psql -X -v ON_ERROR_STOP=1 -h 127.0.0.1 -U "$POSTGRES_USER" -d postgres -Atq
  ' <<'SQL'
\getenv db POSTGRES_DB
ALTER DATABASE :"db" RENAME TO cnz_restore_bootstrap;
CREATE DATABASE :"db" TEMPLATE template0;
ALTER DATABASE :"db" SET search_path TO public,paradedb;
SQL
}
echo CNZ_RESTORE_DB_STEP=prepare_empty_database
prepare_restore_database
echo CNZ_RESTORE_DB_STEP=dump_restore
docker exec -i "$restore_project-postgres" sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" pg_restore --exit-on-error --no-owner --no-acl -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < "$backup/database.dump"
echo CNZ_RESTORE_DB_STEP=dump_restore_done
echo CNZ_RESTORE_DB_STEP=row_count_query
docker exec -i "$restore_project-postgres" sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atq' > "$temp_dir/restored-counts.txt" <<'SQL'
CREATE TEMP TABLE cnz_table_counts (
  qualified_name text NOT NULL,
  row_count bigint NOT NULL
) ON COMMIT PRESERVE ROWS;
DO $cnz$
DECLARE rel record; table_rows bigint;
BEGIN
  FOR rel IN
    SELECT schemaname, tablename FROM pg_tables
    WHERE schemaname = 'public'
    ORDER BY schemaname COLLATE "C", tablename COLLATE "C"
  LOOP
    EXECUTE format('SELECT count(*) FROM %I.%I', rel.schemaname, rel.tablename) INTO table_rows;
    INSERT INTO pg_temp.cnz_table_counts VALUES (rel.schemaname || '.' || rel.tablename, table_rows);
  END LOOP;
END
$cnz$;
SELECT qualified_name || '|' || row_count::text
FROM pg_temp.cnz_table_counts
ORDER BY qualified_name COLLATE "C";
SQL
echo CNZ_RESTORE_DB_STEP=row_count_query_done
echo CNZ_RESTORE_DB_STEP=row_count_validation
python3 - "$contract_source" "$backup/database-table-counts.txt" "$temp_dir/restored-counts.txt" <<'PY'
import importlib.util, pathlib, sys
spec=importlib.util.spec_from_file_location("cnz_restore_contract", sys.argv[1]); module=importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
count=module.verify_database_table_counts(pathlib.Path(sys.argv[2]).read_bytes(), pathlib.Path(sys.argv[3]).read_bytes())
print(f"DATABASE_TABLE_COUNTS_OK={count}")
PY

phase=health_and_smoke
docker compose -p "$restore_project" -f "$temp_dir/isolated.json" start docreader redis ollama >/dev/null
ready=0
for _ in $(seq 1 90); do
  healthy=1
  for service in docreader redis ollama; do
    status="$(docker inspect -f '{{.State.Health.Status}}' "$restore_project-$service" 2>/dev/null || true)"
    [ "$status" = healthy ] || healthy=0
  done
  if [ "$healthy" -eq 1 ]; then ready=1; break; fi
  sleep 2
done
test "$ready" -eq 1 || { echo F7_DEPENDENCY_HEALTH; exit 72; }
docker compose -p "$restore_project" -f "$temp_dir/isolated.json" start app frontend >/dev/null
ready=0
for _ in $(seq 1 90); do
  status="$(docker inspect -f '{{.State.Health.Status}}' "$restore_project-app" 2>/dev/null || true)"
  if [ "$status" = healthy ]; then ready=1; break; fi
  sleep 2
done
test "$ready" -eq 1 || { echo F7_APP_HEALTH; exit 73; }
docker exec "$restore_project-app" curl -fsS --max-time 5 http://localhost:8080/health >/dev/null
wait_for_frontend_http() {
  local attempts="$1" delay="$2" attempt code
  for attempt in $(seq 1 "$attempts"); do
    if code="$(docker exec "$restore_project-frontend" curl --noproxy '*' -fsS --max-time 5 -o /dev/null -w '%{http_code}' http://127.0.0.1/ 2>/dev/null)" \
      && [ "$code" = 200 ]; then
      return 0
    fi
    if [ "$attempt" -lt "$attempts" ]; then sleep "$delay"; fi
  done
  return 1
}
wait_for_frontend_http 30 2 || { echo F22_FRONTEND_HTTP_NOT_READY; exit 74; }
'''
_SEARCH = r'''phase=synthetic_retrieval
python3 - "$temp_dir/retrieval-request.json" "$temp_dir/search-body.json" <<'PY'
import json, pathlib, sys
request=json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8"))
body={"query_text": request["query"], "match_count": 6, "knowledge_ids": [request["knowledge_id"]]}
pathlib.Path(sys.argv[2]).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
PY
chmod 0600 "$temp_dir/search-body.json"
: > "$temp_dir/search-response.json"; chmod 0600 "$temp_dir/search-response.json"
app_image="$(docker inspect -f '{{.Image}}' "$restore_project-app")"
docker run --rm --network "$restore_project-network" \
  --name "$restore_project-retrieval" --label "cnz.restore.project=$restore_project" --label cnz.restore.managed=true \
  --mount "type=bind,source=$api_key_file,target=/run/api-key,readonly" \
  --mount "type=bind,source=$temp_dir/search-body.json,target=/run/search-body.json,readonly" \
  --mount "type=bind,source=$temp_dir/search-response.json,target=/run/search-response.json" \
  --entrypoint sh "$app_image" -c 'secret="$(cat /run/api-key)"; printf "X-API-Key: %s\\n" "$secret" | curl --fail --silent --show-error --max-time 60 -H @- -H "Content-Type: application/json" --data-binary @/run/search-body.json --output /run/search-response.json http://app:8080/api/v1/knowledge-bases/'"$(python3 -c 'import json,sys; print(json.load(open(sys.argv[1]))["kb_id"])' "$temp_dir/retrieval-request.json")"'/hybrid-search'
python3 - "$temp_dir/search-response.json" "$temp_dir/retrieval-request.json" <<'PY'
import json, pathlib, sys
payload=json.loads(pathlib.Path(sys.argv[1]).read_text(encoding="utf-8")); request=json.loads(pathlib.Path(sys.argv[2]).read_text(encoding="utf-8"))
rows=payload.get("data") or []
if not isinstance(rows, list) or not any(isinstance(row, dict) and row.get("knowledge_id") == request["knowledge_id"] and (row.get("content") or row.get("text")) for row in rows):
    raise SystemExit("synthetic knowledge retrieval assertion failed")
print("CNZ_RESTORE_RETRIEVAL_OK=1")
PY
'''
_FINISH = r'''persist_after="$(project_fingerprint yunan-persist 5 3)"
test "$persist_after" = "$persist_before" || { echo F9_PERSISTENCE_DRIFT; exit 79; }
phase=verified
echo "CNZ_RESTORE_VERIFIED project=$restore_project"
'''


REMOTE_RESTORE = _PREFLIGHT + _KEY_FILES + _RECOVER + _SEARCH + _FINISH
_INFRA_RESTORE = (
    _PREFLIGHT.replace("CNZ_RESTORE_CLEANED_OK", "CNZ_INFRA_CLEANED_OK")
    + _RECOVER + _FINISH.replace("CNZ_RESTORE_VERIFIED", "CNZ_INFRA_VERIFIED")
)


def _render(template: str, contract_source: bytes) -> str:
    volume_verifier = (ROOT / "scripts/cnz_volume_archive.py").read_bytes()
    return template.replace(
        "__CONTRACT_SOURCE_B64__", base64.b64encode(contract_source).decode("ascii")
    ).replace("__VOLUME_VERIFIER_B64__", base64.b64encode(volume_verifier).decode("ascii"))


def build_remote_script(api_key: str, request: dict, contract_source: bytes) -> str:
    if "\n" in api_key or "\r" in api_key or not 8 <= len(api_key) <= 4096:
        raise ValueError("F7: WeKnora API key has an invalid shape")
    if set(request) != {"kb_id", "knowledge_id", "query"}:
        raise ValueError("F7: synthetic retrieval request is incomplete")
    script = _render(REMOTE_RESTORE, contract_source).replace(
        "__API_KEY_B64__", base64.b64encode(api_key.encode("utf-8")).decode("ascii")
    )
    return script.replace(
        "__RETRIEVAL_REQUEST_B64__",
        base64.b64encode(json.dumps(request, ensure_ascii=False, separators=(",", ":")).encode("utf-8")).decode("ascii"),
    )


def restore(target: str, backup_path: str, kb_id: str, knowledge_id: str, query: str, *, infrastructure_only: bool = False) -> int:
    if target not in TARGETS:
        raise ValueError("F1: only the authorized CNZ host alias yunan-101 (zqkb.yunanht.com) is supported")
    if not BACKUP_RE.fullmatch(backup_path) or Path(backup_path).name in {".", ".."}:
        raise ValueError("F1: backup must be a direct child of /var/backups/cnz-weknora")
    if infrastructure_only:
        if kb_id or knowledge_id or query:
            raise ValueError("F19: infrastructure-only cannot accept retrieval options")
        api_key = ""
    else:
        if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", kb_id) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,128}", knowledge_id):
            raise ValueError("F1: synthetic KB/knowledge IDs have unsupported characters")
        query = query.strip()
        if not query or len(query) > 2000:
            raise ValueError("F1: synthetic query is empty or too long")
        api_key = os.environ.get("P0_WEKNORA_API_KEY", "").strip()
        if not api_key:
            raise ValueError("F7: P0_WEKNORA_API_KEY must be configured in the private local environment")
    print("CNZ_RESTORE_STAGE=verify_github_main", flush=True)
    inherited = os.environ.pop("P0_WEKNORA_API_KEY", None)
    try:
        base.main_sha()
        request = {"kb_id": kb_id, "knowledge_id": knowledge_id, "query": query}
        source = (ROOT / "scripts/cnz_restore_compose_contract.py").read_bytes()
        script = _render(_INFRA_RESTORE, source) if infrastructure_only else build_remote_script(api_key, request, source)
        cleaned = b"CNZ_INFRA_CLEANED_OK" if infrastructure_only else b"CNZ_RESTORE_CLEANED_OK"
        verified = b"CNZ_INFRA_VERIFIED" if infrastructure_only else b"CNZ_RESTORE_VERIFIED"
        print("CNZ_RESTORE_STAGE=remote_restore_started", flush=True)
        result = base.remote(target, script, backup_path, timeout=7200)
    finally:
        if inherited is not None:
            os.environ["P0_WEKNORA_API_KEY"] = inherited
    output = (result.stdout + result.stderr).decode("utf-8", "replace")
    if result.returncode != 0 or cleaned not in result.stdout.splitlines():
        match = re.search(r"CNZ_RESTORE_FAILED_PHASE=([a-z_]+)", output)
        allowed_phases = {
            "preflight", "archive_preflight", "render_compose", "create_isolated_resources",
            "image_identity", "restore_archives", "restore_database", "health_and_smoke",
            "synthetic_retrieval", "verified", "cleanup",
        }
        phase_candidate = match.group(1) if match else "unknown"
        phase = phase_candidate if phase_candidate in allowed_phases and (not api_key or api_key not in phase_candidate) else "unknown"
        allowed_database_steps = {
            "CNZ_RESTORE_DB_STEP=postgres_start",
            "CNZ_RESTORE_DB_STEP=postgres_wait",
            "CNZ_RESTORE_DB_STEP=postgres_ready",
            "CNZ_RESTORE_DB_STEP=prepare_empty_database",
            "CNZ_RESTORE_DB_STEP=dump_restore",
            "CNZ_RESTORE_DB_STEP=dump_restore_done",
            "CNZ_RESTORE_DB_STEP=row_count_query",
            "CNZ_RESTORE_DB_STEP=row_count_query_done",
            "CNZ_RESTORE_DB_STEP=row_count_validation",
        }
        safe_diagnostics = [
            line for line in output.splitlines()
            if line in allowed_database_steps and (not api_key or api_key not in line)
        ]
        diagnostic_suffix = f"; diagnostics={','.join(safe_diagnostics)}" if safe_diagnostics else ""
        if "F8_CLEANUP_INCOMPLETE" in output:
            raise RuntimeError("F8: restore failed; tagged temporary resources may remain")
        if "F9_PERSISTENCE_DRIFT" in output:
            raise RuntimeError("F9: restore stopped because yunan-persist state changed")
        if "F12_RELEASE_SOURCE_MARKER" in output:
            raise RuntimeError("F12: release source marker is missing, conflicting, or does not match the snapshot")
        if "F22_FRONTEND_HTTP_NOT_READY" in output:
            raise RuntimeError("F22: isolated frontend did not return HTTP 200 before timeout")
        if "F17_POSTGRES_SQL_NOT_READY" in output:
            raise RuntimeError("F17: PostgreSQL did not accept an authenticated TCP query before timeout")
        raise RuntimeError(f"F2-F7: isolated restore stopped safely at stage {phase}{diagnostic_suffix}")
    lines = result.stdout.splitlines()
    terminal = [line for line in lines if line.startswith((
        b"CNZ_INFRA_", b"CNZ_RESTORE_VERIFIED", b"CNZ_RESTORE_CLEANED",
        b"CNZ_RESTORE_RETRIEVAL", b"CNZ_RESTORE_FAILED", b"CNZ_RESTORE_REMAINS"))]
    expected = [lines[-2], cleaned] if len(lines) >= 2 else []
    if not infrastructure_only:
        expected.insert(0, b"CNZ_RESTORE_RETRIEVAL_OK=1")
    if (len(lines) < 2 or lines[-1] != cleaned or terminal != expected
            or not re.fullmatch(verified + rb" project=cnz-restore-[0-9]{8}t[0-9]{6}z-[0-9a-f]{8}", lines[-2])
            or re.search(rb"(?m)^(?:F[0-9]+_|CNZ_RESTORE_FAILED|CNZ_RESTORE_REMAINS)", result.stdout + b"\n" + result.stderr)):
        raise RuntimeError("F20: missing or conflicting restore evidence")
    def unique(prefix, pattern):
        matches = [row for row in lines if row.startswith(prefix)]
        return re.fullmatch(pattern, matches[0]) if len(matches) == 1 else None

    volume_match = unique(b"CNZ_RESTORE_VOLUME_ARCHIVES", rb"CNZ_RESTORE_VOLUME_ARCHIVES_OK=([34])")
    if not volume_match:
        raise RuntimeError("F10: cleanup succeeded but restored volume content checks were not confirmed")
    volume_results = re.findall(rb"(?m)^CNZ_RESTORE_VOLUME_OK volume=(data-files|docreader-tmp|redis-data|ollama-data) entries=([0-9]+)$", result.stdout)
    if len(volume_results) != sum(line.startswith(b"CNZ_RESTORE_VOLUME_OK") for line in lines):
        raise RuntimeError("F10: malformed volume evidence")
    expected_volumes = {b"data-files", b"docreader-tmp", b"redis-data"}
    if volume_match.group(1) == b"4":
        expected_volumes.add(b"ollama-data")
    if len(volume_results) != len(expected_volumes) or {name for name, _ in volume_results} != expected_volumes:
        raise RuntimeError("F10: cleanup succeeded but per-volume content evidence is incomplete")
    entries_by_volume = dict(volume_results)
    volume_summary = ",".join(
        f"{name.decode('ascii')}:{entries_by_volume[name].decode('ascii')}"
        for name in (b"data-files", b"docreader-tmp", b"redis-data", b"ollama-data")
        if name in entries_by_volume
    )
    count_match = unique(b"DATABASE_TABLE_COUNTS", rb"DATABASE_TABLE_COUNTS_OK=([1-9][0-9]*)")
    if not count_match:
        raise RuntimeError("F7: cleanup succeeded but database row-count verification was not confirmed")
    retrieval = "not_run" if infrastructure_only else "1"
    print(f"{cleaned.decode('ascii')} services=6 database_tables={count_match.group(1).decode('ascii')} volume_archives={volume_match.group(1).decode('ascii')} volume_entries={volume_summary} synthetic_retrieval={retrieval} yunan_persist=unchanged")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--target", required=True, help="authorized CNZ host alias for zqkb.yunanht.com (currently yunan-101)")
    parser.add_argument("--backup-path", required=True, help="verified CNZ snapshot direct child path")
    parser.add_argument("--kb-id", default="", help="synthetic knowledge base ID")
    parser.add_argument("--knowledge-id", default="", help="single synthetic knowledge ID to query")
    parser.add_argument("--query", default="", help="synthetic retrieval question")
    parser.add_argument("--infrastructure-only", action="store_true",
                        help="Verify isolated volumes, database, service health and cleanup only. No retrieval.")
    args = parser.parse_args()
    try:
        return restore(args.target, args.backup_path, args.kb_id, args.knowledge_id, args.query,
                       infrastructure_only=args.infrastructure_only)
    except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
        print(f"CNZ restore stopped safely: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
