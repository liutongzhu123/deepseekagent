#!/usr/bin/env python3
"""Build pinned WeKnora source and replace only the CNZ app on testkb.

Failure paths:
F1 wrong target or dirty local checkout: refuse before SSH/build.
F2 archive, manifest, patch, or migration baseline mismatch: no remote mutation.
F3 missing/invalid backup, runtime drift, unhealthy service, or non-138 DB: no switch.
F4 transfer/staging failure: remove only the unactivated incoming directory.
F5 app build or health failure: restore the previous app image and runtime Compose project.
F6 post-start schema, sibling container, volume, API/UI, or isolation mismatch: rollback app.
F7 missing completion markers: report failure instead of claiming deployment.
F8 zero/multiple workspaces or no active system-admin owner/admin membership: refuse profile upgrade.
F9 workspace query errors/malformed output: fail closed; recheck under lock and after app writers are stopped.
F10 failure before app replacement: restore the image tag; restart only CNZ services stopped in this run.
F11 workspace can change between the final query and app replacement: quiesce the app writer,
    query again, and restart the prior release if quiescence or the final guard fails.
F12 empty-state bootstrap requested for a different, non-empty, or mismatched-admin database: refuse.
F13 runtime Config.Env is malformed, ambiguous, registration-enabled, or outside
     the CNZ profile/OIDC contract: refuse before replacing or accepting the app.
F13a rollback runtime inspection fails while the approved legacy profile is empty:
     never treat the empty failed result as proof that the old app was restored.
"""
from __future__ import annotations
import argparse, hashlib, importlib.util, json, re, shlex, subprocess, sys, tarfile, tempfile
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
REMOTE_ROOT="/opt/cnz-weknora"
SCHEMA="138|f"
TARGETS={"yunan-101"}
SHA_RE=re.compile(r"^[0-9a-f]{40}$")
EMAIL_RE=re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}$")
SPEC=importlib.util.spec_from_file_location("deploy_cnz",ROOT/"scripts/deploy_cnz_weknora_testkb.py")
assert SPEC and SPEC.loader
base=importlib.util.module_from_spec(SPEC); SPEC.loader.exec_module(base)

WORKSPACE_QUERY = """SELECT CASE WHEN
 (SELECT count(*) FROM public.tenants) = 1
 AND EXISTS (
  SELECT 1 FROM public.tenants t
  JOIN public.tenant_members m ON m.tenant_id = t.id
  JOIN public.users u ON u.id = m.user_id
  WHERE t.deleted_at IS NULL AND t.name = '中汽零部件' AND t.status = 'active'
    AND EXISTS (
     SELECT 1 FROM public.storage_backends sb
     WHERE sb.id = t.default_storage_backend_id AND sb.tenant_id = t.id
       AND sb.status = 'active' AND sb.deleted_at IS NULL
    )
    AND m.deleted_at IS NULL AND m.status = 'active' AND m.role IN ('owner', 'admin')
    AND u.deleted_at IS NULL AND u.is_active AND u.is_system_admin
    AND NOT u.can_access_all_tenants
    AND u.tenant_id = t.id
 ) THEN 'ready' ELSE 'not_ready' END"""

EMPTY_BOOTSTRAP_QUERY = """SELECT CASE WHEN
 (SELECT count(*) FROM public.users WHERE deleted_at IS NULL AND is_active) = 1
 AND (SELECT count(*) FROM public.users WHERE deleted_at IS NULL AND is_active AND is_system_admin) = 1
 AND EXISTS (
  SELECT 1 FROM public.users u
  WHERE u.deleted_at IS NULL AND u.is_active AND u.is_system_admin
    AND NOT u.can_access_all_tenants
    AND lower(u.email) = lower(:'bootstrap_email')
 )
 AND (
  ((SELECT count(*) FROM public.tenants) = 0
   AND (SELECT count(*) FROM public.storage_backends) = 0 AND EXISTS (
   SELECT 1 FROM public.users u WHERE u.deleted_at IS NULL AND u.is_active
     AND u.is_system_admin AND (u.tenant_id IS NULL OR u.tenant_id = 0)
     AND NOT u.can_access_all_tenants
     AND lower(u.email) = lower(:'bootstrap_email')
  ))
  OR
  ((SELECT count(*) FROM public.tenants) = 1 AND EXISTS (
   SELECT 1 FROM public.tenants t JOIN public.users u
    ON lower(u.email) = lower(:'bootstrap_email')
   WHERE t.deleted_at IS NULL AND t.status = 'active' AND t.name = '中汽零部件'
     AND (SELECT count(*) FROM public.storage_backends sbx WHERE sbx.tenant_id = t.id) = 1
     AND EXISTS (
      SELECT 1 FROM public.storage_backends sb
      WHERE sb.id = t.default_storage_backend_id AND sb.tenant_id = t.id
        AND sb.status = 'active' AND sb.deleted_at IS NULL
     )
     AND u.deleted_at IS NULL AND u.is_active AND u.is_system_admin
     AND (u.tenant_id IS NULL OR u.tenant_id IN (0, t.id))
     AND NOT u.can_access_all_tenants
     AND NOT EXISTS (
      SELECT 1 FROM public.tenant_members m
      WHERE m.tenant_id = t.id AND m.user_id = u.id AND m.deleted_at IS NULL
        AND (m.status <> 'active' OR m.role <> 'owner')
     )
  ))
 )
 AND (SELECT count(*) FROM public.organizations) = 0
 AND (SELECT count(*) FROM public.knowledge_bases) = 0
 AND (SELECT count(*) FROM public.knowledges) = 0
 AND (SELECT count(*) FROM public.resources) = 0
 AND (SELECT count(*) FROM public.data_sources) = 0
 AND (SELECT count(*) FROM public.chunks) = 0
 AND (SELECT count(*) FROM public.messages) = 0
 THEN CASE WHEN (SELECT count(*) FROM public.tenants) = 0
           THEN 'bootstrap_ready' ELSE 'bootstrap_resume_ready' END
 ELSE 'not_ready' END"""

# Use a single read-only SQL statement so count and membership share a snapshot.
# Never emit account identifiers or attempt to initialize/repair memberships here.
WORKSPACE_GUARD = r'''require_cnz_workspace() {
 if ! workspace_ready="$(docker exec cnz-weknora-postgres sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=5000" psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -Atqc "$1"' sh ''' + shlex.quote(WORKSPACE_QUERY) + r''')"; then
  echo BACKEND_WORKSPACE_CHECK_FAILED; return 35
 fi
 if [ "$workspace_ready" != ready ]; then
  echo BACKEND_WORKSPACE_NOT_READY; return 35
 fi
}
'''

BOOTSTRAP_STATE_GUARD = r'''bootstrap_state_query() {
 docker exec -i cnz-weknora-postgres sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=5000" psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -v bootstrap_email="$1" -Atq -f -' sh "$1" <<< "$2"
}
'''

PREFLIGHT=r'''set -Eeuo pipefail
''' + WORKSPACE_GUARD + BOOTSTRAP_STATE_GUARD + r'''sha="$1"; fingerprint="$2"; backup="$3"; bootstrap_email="$4"; root=/opt/cnz-weknora
[[ "$sha" =~ ^[0-9a-f]{40}$ && "$fingerprint" =~ ^[0-9a-f]{64}$ ]]
new_release="$root/releases/$sha"; new_project="$new_release/source/WeKnora-0.9.1"
if [ -e "$new_release" ] || [ -L "$new_release" ]; then
 test -d "$new_release" && test ! -L "$new_release"
 test -f "$new_release/DEPLOYED_FROM_CODE" && grep -Fxq "$sha" "$new_release/DEPLOYED_FROM_CODE"
 test -f "$new_project/docker-compose.yml" && test -f "$new_release/docker-compose.testkb.override.yml"
 release_state=ready
else release_state=new; fi
case "$backup" in /var/backups/cnz-weknora/*) ;; *) exit 31 ;; esac
backup="$(realpath -e -- "$backup")"
case "$backup" in /var/backups/cnz-weknora/*) ;; *) exit 31 ;; esac
test -d "$backup" && test ! -L "$backup" && test ! -e "$backup/INCOMPLETE"
test -f "$backup/SHA256SUMS" && test -f "$backup/database.dump" && test -s "$backup/database.contents.txt"
(cd "$backup" && sha256sum -c SHA256SUMS >/dev/null)
test "$(stat -c %a "$backup")" = 700
test -z "$(find "$backup" -type f ! -perm 0600 -print -quit)"
active="$(readlink -f "$root/active-release")"
case "$active" in "$root"/releases/*/source/WeKnora-0.9.1) ;; *) exit 32 ;; esac
active_release="$(dirname "$(dirname "$active")")"; active_sha="$(basename "$active_release")"
marker_ok() {
  if [ -f "$2/DEPLOYED_FROM_CODE" ]; then grep -Fxq "$1" "$2/DEPLOYED_FROM_CODE"
  elif [ -f "$2/DEPLOYED_FROM_MAIN" ]; then grep -Fxq "$1" "$2/DEPLOYED_FROM_MAIN"
  else return 1; fi
}
test -f "$active/.env" && test ! -L "$active/.env"
marker_ok "$active_sha" "$active_release"
grep -Fxq "active_source_sha=$active_sha" "$backup/METADATA.txt"
test "$(stat -c %a "$active/.env")" = 600
runtime_project="$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' cnz-weknora-app)"
if [[ "$runtime_project" =~ ^$root/releases/[0-9a-f]{40}/source/WeKnora-0\.9\.1$ ]]; then :; else exit 33; fi
runtime_sha="$(printf '%s' "$runtime_project" | sed -nE 's|.*/releases/([0-9a-f]{40})/source/.*|\1|p')"
runtime_release="$root/releases/$runtime_sha"
test -f "$runtime_project/.env" && test ! -L "$runtime_project/.env"
marker_ok "$runtime_sha" "$runtime_release"
grep -Fxq "runtime_source_sha=$runtime_sha" "$backup/METADATA.txt"
test "$(stat -c %a "$runtime_project/.env")" = 600
cmp -s "$active/.env" "$runtime_project/.env"
runtime_config="$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/app/config/config.yaml"}}{{.Source}}{{end}}{{end}}' cnz-weknora-app)"
test "$runtime_config" = "$runtime_project/config/config.yaml" && test -f "$runtime_config" && test ! -L "$runtime_config"
expected_containers="$(printf '%s\n' cnz-weknora-app cnz-weknora-frontend cnz-weknora-docreader cnz-weknora-postgres cnz-weknora-redis cnz-weknora-ollama | sort)"
if docker inspect cnz-weknora-bootstrap >/dev/null 2>&1; then
  echo BACKEND_PERSISTENT_BOOTSTRAP_CONTAINER_FORBIDDEN; exit 34
fi
test "$(docker ps -a --filter name='^cnz-weknora-' --format '{{.Names}}' | sort)" = "$expected_containers"
for c in cnz-weknora-app cnz-weknora-frontend cnz-weknora-docreader cnz-weknora-postgres cnz-weknora-redis cnz-weknora-ollama; do
  test "$(docker inspect -f '{{index .Config.Labels "com.docker.compose.project"}}' "$c")" = cnz-weknora
  docker inspect -f '{{json .NetworkSettings.Networks}}' "$c" | python3 -c 'import json,sys; assert set(json.load(sys.stdin))=={"cnz-weknora_WeKnora-network"}'
done
docker inspect -f '{{json .Mounts}}' cnz-weknora-app | python3 -c 'import json,sys; got=sorted([[m.get("Type"),m.get("Destination"),m.get("Name") if m.get("Type")=="volume" else m.get("Source"),m.get("RW")] for m in json.load(sys.stdin)]); expected=sorted([["volume","/data/files","cnz-weknora_data-files",True],["volume","/tmp/docreader","cnz-weknora_docreader-tmp",False],["bind","/app/config/config.yaml",sys.argv[1],True]]); assert got==expected,got' "$runtime_config"
docker inspect -f '{{json .Mounts}}' cnz-weknora-ollama | python3 -c 'import json,sys; got=[[m.get("Type"),m.get("Destination"),m.get("Name")] for m in json.load(sys.stdin)]; assert got==[["volume","/root/.ollama","cnz-weknora_ollama-data"]],got'
for c in cnz-weknora-app cnz-weknora-postgres cnz-weknora-redis cnz-weknora-ollama; do test "$(docker inspect -f '{{.State.Health.Status}}' "$c")" = healthy; done
for c in cnz-weknora-frontend cnz-weknora-docreader; do test "$(docker inspect -f '{{.State.Status}}' "$c")" = running; done
test "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 4 http://127.0.0.1:39301/health)" = 200
test "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 4 http://127.0.0.1:18082/)" = 200
expected_volumes="$(printf '%s\n' cnz-weknora_data-files cnz-weknora_docreader-tmp cnz-weknora_postgres-data cnz-weknora_redis-data cnz-weknora_ollama-data | sort)"
test "$(docker volume ls -q --filter name=cnz-weknora | sort)" = "$expected_volumes"
for volume in $expected_volumes; do
  logical="$(printf '%s' "$volume" | sed 's/^cnz-weknora_//')"
  test "$(docker volume inspect -f '{{ index .Labels "com.docker.compose.project" }}' "$volume")" = cnz-weknora
  test "$(docker volume inspect -f '{{ index .Labels "com.docker.compose.volume" }}' "$volume")" = "$logical"
done
test "$(docker ps --filter name=yunan-persist --format '{{.Status}}' | grep -c '(healthy)' || true)" -eq 5
test "$(df -Pk /opt | awk 'NR==2 {print $4}')" -ge 10485760
schema="$(docker exec cnz-weknora-postgres sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atqc "select version,dirty from schema_migrations order by version desc limit 1"')"
test "$schema" = 138\|f
grep -Fxq 'database_schema=138|f' "$backup/METADATA.txt"
workspace_state="not_ready"
workspace_ready="$(docker exec cnz-weknora-postgres sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" PGOPTIONS="-c default_transaction_read_only=on -c statement_timeout=5000" psql -X -U "$POSTGRES_USER" -d "$POSTGRES_DB" -v ON_ERROR_STOP=1 -Atqc "$1"' sh ''' + shlex.quote(WORKSPACE_QUERY) + r''')"
if [ "$workspace_ready" = ready ]; then
 workspace_state=ready
elif [ -n "$bootstrap_email" ]; then
 empty_ready="$(bootstrap_state_query "$bootstrap_email" ''' + shlex.quote(EMPTY_BOOTSTRAP_QUERY) + r''')"
 case "$empty_ready" in
  bootstrap_ready) workspace_state=bootstrap_required ;;
  bootstrap_resume_ready) workspace_state=bootstrap_resume_required ;;
  *) echo BACKEND_BOOTSTRAP_EMPTY_STATE_REJECTED; exit 35 ;;
 esac
else echo BACKEND_WORKSPACE_NOT_READY; exit 35; fi
old_image="$(docker inspect -f '{{.Image}}' cnz-weknora-app)"
test "$(docker inspect -f '{{.Config.Image}}' cnz-weknora-app)" = cnz-weknora-app:dev
printf 'BACKEND_PREFLIGHT_OK\nACTIVE_SHA=%s\nRUNTIME_SHA=%s\nOLD_IMAGE=%s\nWORKSPACE_STATE=%s\nRELEASE_STATE=%s\n' "$active_sha" "$runtime_sha" "$old_image" "$workspace_state" "$release_state"
'''

CONFIGURE=r'''set -euo pipefail
sha="$1"; root=/opt/cnz-weknora; incoming="$root/.incoming-$sha"; release="$root/releases/$sha"
active="$(readlink -f "$root/active-release")"; project="$incoming/source/WeKnora-0.9.1"
test -f "$project/docker-compose.yml" && test -f "$incoming/docker-compose.testkb.override.yml"
test -f "$incoming/cnz_oidc_contract.py" && test -f "$incoming/CNZ_OIDC_CONTRACT_SHA256"
(cd "$incoming" && sha256sum -c CNZ_OIDC_CONTRACT_SHA256 >/dev/null)
grep -Fxq "$sha" "$incoming/DEPLOYED_FROM_CODE"
test ! -e "$release" && test ! -L "$release"
cp -- "$active/.env" "$project/.env"; chmod 0600 "$project/.env"
test "$(stat -c %a "$project/.env")" = 600
mv -T "$incoming" "$release"
echo BACKEND_RELEASE_READY
'''

UPGRADE=r'''set -Eeuo pipefail
''' + WORKSPACE_GUARD + BOOTSTRAP_STATE_GUARD + r'''sha="$1"; runtime_sha="$2"; active_sha="$3"; old_image="$4"; fingerprint="$5"; backup="$6"; workspace_state="$7"; bootstrap_email="$8"; root=/opt/cnz-weknora
exec 9>"$root/.deploy.lock"
flock -n 9 || { echo BACKEND_DEPLOY_LOCKED; exit 40; }
require_bootstrap_state() {
 bootstrap_email_check="$1"
 expected_bootstrap_state="$2"
 empty_ready="$(bootstrap_state_query "$bootstrap_email_check" ''' + shlex.quote(EMPTY_BOOTSTRAP_QUERY) + r''')"
 test "$empty_ready" = "$expected_bootstrap_state" || { echo BACKEND_BOOTSTRAP_EMPTY_STATE_CHANGED; return 35; }
}
case "$workspace_state" in
 ready) require_cnz_workspace ;;
 bootstrap_required|bootstrap_resume_required)
  test -n "$bootstrap_email"
  if [ "$workspace_state" = bootstrap_required ]; then
   require_bootstrap_state "$bootstrap_email" bootstrap_ready
  else
   require_bootstrap_state "$bootstrap_email" bootstrap_resume_ready
  fi
  ;;
 *) echo BACKEND_WORKSPACE_STATE_UNKNOWN; exit 35 ;;
esac
new_release="$root/releases/$sha"; new_project="$new_release/source/WeKnora-0.9.1"
old_release="$root/releases/$runtime_sha"; old_project="$old_release/source/WeKnora-0.9.1"
active_release="$root/releases/$active_sha"; active_project="$active_release/source/WeKnora-0.9.1"
old_active="$active_project"
rollback_tag="cnz-weknora-app:rollback-$sha"
fingerprint_source() {
 python3 - "$1" <<'PY'
import hashlib, os, stat, sys
from pathlib import Path
root=Path(sys.argv[1]); h=hashlib.sha256()
for p in sorted(root.rglob("*"),key=lambda x:x.relative_to(root).as_posix()):
 rel=p.relative_to(root).as_posix()
 if rel==".env" or ".git" in p.relative_to(root).parts: continue
 mode=stat.S_IMODE(p.lstat().st_mode)
 if p.is_symlink(): kind,data=b"L",os.readlink(p).encode()
 elif p.is_dir(): kind,data=b"D",b""
 elif p.is_file(): kind,data=b"F",p.read_bytes()
 else: raise SystemExit("unsupported source entry")
 h.update(kind+mode.to_bytes(4,"big")+rel.encode()+b"\0")
 h.update(len(data).to_bytes(8,"big")); h.update(data)
print(h.hexdigest())
PY
}
compose_new() { docker compose -p cnz-weknora --project-directory "$new_project" --env-file "$new_project/.env" -f "$new_project/docker-compose.yml" -f "$new_release/docker-compose.testkb.override.yml" "$@"; }
compose_old() { docker compose -p cnz-weknora --project-directory "$old_project" --env-file "$old_project/.env" -f "$old_project/docker-compose.yml" -f "$active_release/docker-compose.testkb.override.yml" "$@"; }
compose_bootstrap_new() { docker compose -p cnz-weknora --project-directory "$new_project" --env-file "$new_project/.env" -f "$new_project/docker-compose.yml" -f "$new_release/docker-compose.testkb.override.yml" -f "$new_release/docker-compose.testkb.bootstrap.override.yml" "$@"; }
check_compose() {
 project_config="$1"; expected_profile="$2"; expected_pkce="$3"; oidc_contract="$4"; shift 4
 "$@" config --format json | python3 -c '
import json, os, sys
c=json.load(sys.stdin); s=c["services"]
names={"app":"cnz-weknora-app","frontend":"cnz-weknora-frontend","docreader":"cnz-weknora-docreader","postgres":"cnz-weknora-postgres","redis":"cnz-weknora-redis","ollama":"cnz-weknora-ollama"}
assert set(s)==set(names) and all(s[k]["container_name"]==v for k,v in names.items())
assert set(c["volumes"])=={"data-files","docreader-tmp","postgres-data","redis-data","ollama-data"}
for logical, definition in c["volumes"].items():
    assert not definition.get("external",False), (logical,definition)
    assert definition.get("driver","local")=="local", (logical,definition)
    assert not definition.get("driver_opts"), (logical,definition)
    assert definition.get("name") in (None,"cnz-weknora_"+logical), (logical,definition)
assert set(c["networks"])=={"WeKnora-network"}
network=c["networks"]["WeKnora-network"]
assert network.get("driver","bridge")=="bridge" and not network.get("external",False)
assert all(set(v.get("networks",{}))=={"WeKnora-network"} for v in s.values())
assert all("/var/run/docker.sock" not in str(m) for x in s.values() for m in x.get("volumes",[]))
assert s["ollama"]["image"]=="ollama/ollama@sha256:b2f0122c476bc9fe7ce679d8bb4bd555351e25e2554eefb156f61cb0a89cf429"
assert not s["ollama"].get("ports")
assert s["ollama"]["environment"]["OLLAMA_HOST"]=="0.0.0.0:11434"
assert s["ollama"]["healthcheck"]["test"]==["CMD","ollama","list"]
ollama_mounts={(m["type"],m["source"],m["target"],bool(m.get("read_only",False))) for m in s["ollama"]["volumes"]}
assert ollama_mounts=={("volume","ollama-data","/root/.ollama",False)},ollama_mounts
app_mounts={(m["type"],m["source"],m["target"],bool(m.get("read_only",False))) for m in s["app"]["volumes"]}
expected={("volume","data-files","/data/files",False),("volume","docreader-tmp","/tmp/docreader",True),("bind",os.path.abspath(sys.argv[1]),"/app/config/config.yaml",False)}
assert app_mounts==expected,(app_mounts,expected)
assert s["app"]["environment"]["DISABLE_REGISTRATION"]=="true"
if sys.argv[3] != "any":
    assert s["app"]["environment"].get("OIDC_AUTH_PKCE_ENABLED")==sys.argv[3]
assert s["app"]["environment"].get("WEKNORA_FEATURE_PROFILE","")==sys.argv[2]
assert any(p.get("host_ip")=="127.0.0.1" and p.get("target")==80 and p.get("published")=="18082" for p in s["frontend"].get("ports",[]))
assert any(p.get("host_ip")=="127.0.0.1" and p.get("target")==8080 and p.get("published")=="39301" for p in s["app"].get("ports",[]))
 ' "$project_config" "$expected_profile" "$expected_pkce"
 "$@" config --format json | python3 "$oidc_contract" --oidc-only >/dev/null
}
wait_app() {
 expected="$1"; expected_profile="$2"; oidc_contract="$3"; ready=0
 for _ in $(seq 1 60); do
  image="$(docker inspect -f '{{.Image}}' cnz-weknora-app 2>/dev/null || true)"
  health="$(docker inspect -f '{{.State.Health.Status}}' cnz-weknora-app 2>/dev/null || true)"
  api="$(curl -sS -o /dev/null -w '%{http_code}' --max-time 3 http://127.0.0.1:39301/health 2>/dev/null || true)"
  runtime_state="$(docker inspect -f '{{json .Config.Env}}' cnz-weknora-app 2>/dev/null | python3 "$oidc_contract" --runtime-json 2>/dev/null || true)"
  if [ "$image" = "$expected" ] && [ "$health" = healthy ] && [ "$api" = 200 ] && runtime_state_matches "$runtime_state" "$expected_profile"; then ready=1; break; fi
  sleep 2
 done
 test "$ready" -eq 1
}
runtime_state_matches() {
 case "$1" in
  'CNZ_RUNTIME_CONFIG_VALID enabled=true profile='|'CNZ_RUNTIME_CONFIG_VALID enabled=false profile='|'CNZ_RUNTIME_CONFIG_VALID enabled=true profile=cnz-knowledge-admin'|'CNZ_RUNTIME_CONFIG_VALID enabled=false profile=cnz-knowledge-admin') ;;
  *) return 1 ;;
 esac
 profile="${1#* profile=}"
 [ "$profile" = "$2" ]
}
frontend_id="$(docker inspect -f '{{.Id}}' cnz-weknora-frontend)"
docreader_id="$(docker inspect -f '{{.Id}}' cnz-weknora-docreader)"
postgres_id="$(docker inspect -f '{{.Id}}' cnz-weknora-postgres)"
redis_id="$(docker inspect -f '{{.Id}}' cnz-weknora-redis)"
ollama_id="$(docker inspect -f '{{.Id}}' cnz-weknora-ollama)"
runtime_state="$(docker inspect -f '{{json .Config.Env}}' cnz-weknora-app | python3 "$new_release/cnz_oidc_contract.py" --runtime-json)"
runtime_profile="$(sed -n 's/^CNZ_RUNTIME_CONFIG_VALID enabled=[^ ]* profile=//p' <<<"$runtime_state")"
runtime_oidc_mode="$(sed -n 's/^CNZ_RUNTIME_CONFIG_VALID enabled=\([^ ]*\) profile=.*$/\1/p' <<<"$runtime_state")"
test -n "$runtime_oidc_mode"
case "$runtime_profile" in ""|cnz-knowledge-admin) ;; *) echo BACKEND_RUNTIME_PROFILE_UNKNOWN; exit 34 ;; esac
volumes_before="$(docker volume ls -q --filter name=cnz-weknora | sort)"
test "$(readlink -f "$root/active-release")" = "$old_active"
schema_before="$(docker exec cnz-weknora-postgres sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atqc "select version,dirty from schema_migrations order by version desc limit 1"')"
test "$schema_before" = 138\|f && grep -Fxq "database_schema=$schema_before" "$backup/METADATA.txt"
test "$(fingerprint_source "$new_project")" = "$fingerprint"
test "$(sha256sum "$new_release/docker-compose.testkb.bootstrap.override.yml" | cut -d' ' -f1)" = "$(cat "$new_release/BOOTSTRAP_OVERRIDE_SHA256")"
check_compose "$new_project/config/config.yaml" cnz-knowledge-admin true "$new_release/cnz_oidc_contract.py" compose_new
check_compose "$old_project/config/config.yaml" "$runtime_profile" any "$new_release/cnz_oidc_contract.py" compose_old

if docker image inspect "$rollback_tag" >/dev/null 2>&1; then
 test "$(docker image inspect -f '{{.Id}}' "$rollback_tag")" = "$old_image"
else docker image tag "$old_image" "$rollback_tag"; fi
phase=app_build; switch_started=1; app_replace_started=0
app_quiesce_started=0
rollback() {
 code=$?; trap - EXIT; set +e
 if [ "$code" -ne 0 ]; then echo "BACKEND_UPGRADE_FAILED_PHASE=$phase"; fi
 if [ "$code" -ne 0 ] && [ "$switch_started" -eq 1 ]; then
  docker image tag "$old_image" cnz-weknora-app:dev || { echo BACKEND_ROLLBACK_IMAGE_TAG_FAILED; exit 90; }
  if [ "$app_replace_started" -eq 1 ] || [ "$app_quiesce_started" -eq 1 ]; then
  compose_old up -d --no-deps app || { echo BACKEND_ROLLBACK_RECREATE_FAILED; exit 90; }
  wait_app "$old_image" "$runtime_profile" "$new_release/cnz_oidc_contract.py" || { echo BACKEND_ROLLBACK_HEALTH_FAILED; exit 90; }
  fi
  current_active="$(readlink -f "$root/active-release" 2>/dev/null || true)"
  if [ "$current_active" = "$new_project" ]; then
   ln -s "$old_active" "$root/active-release.rollback.$sha" || { echo BACKEND_ROLLBACK_POINTER_LINK_FAILED; exit 90; }
   mv -Tf "$root/active-release.rollback.$sha" "$root/active-release" || { echo BACKEND_ROLLBACK_POINTER_SWITCH_FAILED; exit 90; }
  elif [ "$current_active" != "$old_active" ]; then echo BACKEND_ROLLBACK_POINTER_DRIFT; exit 90; fi
  test "$(readlink -f "$root/active-release")" = "$old_active" || { echo BACKEND_ROLLBACK_POINTER_VERIFY_FAILED; exit 90; }
  echo BACKEND_ROLLBACK_OK_NON_APP_CONTAINERS_UNTOUCHED
 fi
 exit "$code"
}
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
trap rollback EXIT
check_compose "$new_project/config/config.yaml" cnz-knowledge-admin true "$new_release/cnz_oidc_contract.py" compose_new
if [[ "$workspace_state" = bootstrap_required || "$workspace_state" = bootstrap_resume_required ]]; then
 compose_bootstrap_new config --format json | python3 -c 'import json,sys; c=json.load(sys.stdin); s=c["services"]["bootstrap-app"]; e=s["environment"]; assert s.get("container_name") is None and s["restart"]=="no" and s.get("ports",[])==[]; assert e["DISABLE_REGISTRATION"]=="true" and e["OIDC_AUTH_ENABLE"]=="false"; assert e["WEKNORA_TENANT_SELF_SERVICE_CREATION_ENABLED"]=="false" and e["WEKNORA_TENANT_ENABLE_CROSS_TENANT_ACCESS"]=="false" and e["WEKNORA_AUTH_DEFAULT_TENANT_MODE"]=="tenantless"; assert e.get("WEKNORA_FEATURE_PROFILE","")==""; assert set(s.get("networks",{}))=={"WeKnora-network"}'
 compose_bootstrap_new config --format json | python3 -c 'import json,sys; s=json.load(sys.stdin)["services"]["bootstrap-app"]; assert s["environment"]["OLLAMA_BASE_URL"]=="http://ollama:11434"'
fi
compose_new build app
new_image="$(docker image inspect -f '{{.Id}}' cnz-weknora-app:dev)"
test -n "$new_image" && test "$new_image" != "$old_image"
phase=workspace_quiesce
app_quiesce_started=1
docker stop --time 60 cnz-weknora-app >/dev/null
if [[ "$workspace_state" = bootstrap_required || "$workspace_state" = bootstrap_resume_required ]]; then
 phase=workspace_bootstrap
 if [ "$workspace_state" = bootstrap_required ]; then
  require_bootstrap_state "$bootstrap_email" bootstrap_ready
 else
  require_bootstrap_state "$bootstrap_email" bootstrap_resume_ready
 fi
 WEKNORA_BOOTSTRAP_SYSTEM_ADMIN_EMAIL="$bootstrap_email" WEKNORA_BOOTSTRAP_TENANT_NAME='中汽零部件' compose_bootstrap_new run --rm --no-deps bootstrap-app
 echo WORKSPACE_BOOTSTRAP_CREATED=1
else
 echo WORKSPACE_BOOTSTRAP_CREATED=0
fi
require_cnz_workspace
phase=app_replace; app_replace_started=1
compose_new up -d --no-deps app
phase=app_health; wait_app "$new_image" cnz-knowledge-admin "$new_release/cnz_oidc_contract.py"
schema_after="$(docker exec cnz-weknora-postgres sh -c 'PGPASSWORD="$POSTGRES_PASSWORD" psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atqc "select version,dirty from schema_migrations order by version desc limit 1"')"
test "$schema_after" = "$schema_before"
test "$(docker inspect -f '{{.Id}}' cnz-weknora-frontend)" = "$frontend_id"
test "$(docker inspect -f '{{.Id}}' cnz-weknora-docreader)" = "$docreader_id"
test "$(docker inspect -f '{{.Id}}' cnz-weknora-postgres)" = "$postgres_id"
test "$(docker inspect -f '{{.Id}}' cnz-weknora-redis)" = "$redis_id"
test "$(docker inspect -f '{{.Id}}' cnz-weknora-ollama)" = "$ollama_id"
test "$(docker volume ls -q --filter name=cnz-weknora | sort)" = "$volumes_before"
runtime_state="$(docker inspect -f '{{json .Config.Env}}' cnz-weknora-app | python3 "$new_release/cnz_oidc_contract.py" --runtime-json)"
oidc_mode="$(sed -n 's/^CNZ_RUNTIME_CONFIG_VALID enabled=\([^ ]*\) profile=.*$/\1/p' <<<"$runtime_state")"
test "$oidc_mode" = true -o "$oidc_mode" = false
docker inspect -f '{{json .Mounts}}' cnz-weknora-app | python3 -c 'import json,sys; got=sorted([[m.get("Type"),m.get("Destination"),m.get("Name") if m.get("Type")=="volume" else m.get("Source"),m.get("RW")] for m in json.load(sys.stdin)]); expected=sorted([["volume","/data/files","cnz-weknora_data-files",True],["volume","/tmp/docreader","cnz-weknora_docreader-tmp",False],["bind","/app/config/config.yaml",sys.argv[1],True]]); assert got==expected,got' "$new_project/config/config.yaml"
for c in cnz-weknora-app cnz-weknora-frontend cnz-weknora-docreader cnz-weknora-postgres cnz-weknora-redis; do
  docker inspect -f '{{json .NetworkSettings.Networks}}' "$c" | python3 -c 'import json,sys; assert set(json.load(sys.stdin))=={"cnz-weknora_WeKnora-network"}'
done
test "$(curl -sS -o /dev/null -w '%{http_code}' --max-time 4 http://127.0.0.1:18082/)" = 200
test "$(docker ps --filter name=yunan-persist --format '{{.Status}}' | grep -c '(healthy)' || true)" -eq 5
test "$(readlink -f "$root/active-release")" = "$old_active" || { echo BACKEND_ACTIVE_POINTER_CHANGED; exit 1; }
test ! -e "$root/active-release.new.$sha" && test ! -L "$root/active-release.new.$sha"
ln -s "$new_project" "$root/active-release.new.$sha"
mv -Tf "$root/active-release.new.$sha" "$root/active-release"
test "$(readlink -f "$root/active-release")" = "$new_project"
echo BACKEND_UPGRADE_OK_APP_ONLY
echo "ACTIVE_RELEASE=$sha"
echo "APP_IMAGE=$new_image"
echo "DATABASE_SCHEMA=$schema_after"
echo "OIDC_AUTH_ENABLE=$oidc_mode"
trap - EXIT
'''

def remote(target, script, *args, timeout=300):
 remote_command=shlex.join(["bash","-s","--",*(str(arg) for arg in args)])
 cmd=["ssh","-o","BatchMode=yes","-o","ConnectTimeout=10",target,remote_command]
 return subprocess.run(cmd,input=script.encode(),capture_output=True,timeout=timeout,check=False)

def make_bundle(commit, archive, work):
 prepared=work/"prepared"
 res=base.run([sys.executable,str(ROOT/"scripts/prepare_weknora_source.py"),str(archive),str(prepared)],600)
 if res.returncode: raise RuntimeError("F2: pinned archive, manifest, or patch verification failed")
 source=prepared/"WeKnora-0.9.1"
 versions=[int(m.group(1)) for p in (source/"migrations/versioned").glob("*.up.sql") if (m:=re.match(r"^(\d+)_",p.name))]
 if not versions or max(versions)!=138: raise RuntimeError("F2: source SQL migrations exceed schema 138")
 marker=work/"DEPLOYED_FROM_CODE"; marker.write_text(commit+"\n",encoding="ascii")
 oidc_contract=ROOT/"scripts/cnz_oidc_contract.py"
 oidc_hash=work/"CNZ_OIDC_CONTRACT_SHA256"
 oidc_hash.write_text(hashlib.sha256(oidc_contract.read_bytes()).hexdigest()+"  cnz_oidc_contract.py\n",encoding="ascii")
 upstream=json.loads((ROOT/"ci/upstream-v0.9.1.json").read_text())["commit"]
 uf=work/"UPSTREAM_COMMIT"; uf.write_text(upstream+"\n",encoding="ascii")
 packed=work/"release.tar.gz"
 with tarfile.open(packed,"w:gz") as tar:
  tar.add(source,arcname="source/WeKnora-0.9.1",filter=lambda item: None if ".git" in Path(item.name).parts else item)
  tar.add(ROOT/"weknora/docker-compose.testkb.override.yml",arcname="docker-compose.testkb.override.yml")
  tar.add(oidc_contract,arcname="cnz_oidc_contract.py")
  tar.add(oidc_hash,arcname="CNZ_OIDC_CONTRACT_SHA256")
  bootstrap_override=ROOT/"weknora/docker-compose.testkb.bootstrap.override.yml"
  bootstrap_hash=hashlib.sha256(bootstrap_override.read_bytes()).hexdigest()
  bootstrap_marker=work/"BOOTSTRAP_OVERRIDE_SHA256"; bootstrap_marker.write_text(bootstrap_hash+"\n",encoding="ascii")
  tar.add(bootstrap_override,arcname="docker-compose.testkb.bootstrap.override.yml")
  tar.add(bootstrap_marker,arcname="BOOTSTRAP_OVERRIDE_SHA256")
  tar.add(marker,arcname="DEPLOYED_FROM_CODE"); tar.add(uf,arcname="UPSTREAM_COMMIT")
 return packed,base.source_fingerprint(source)

def release_state_from_preflight(output):
 match=re.search(rb"RELEASE_STATE=(new|ready)",output)
 if not match: raise RuntimeError("F3: source-release state missing")
 return match.group(1).decode()

def missing_completion_markers(output, commit):
 expected=(b"BACKEND_UPGRADE_OK_APP_ONLY",f"ACTIVE_RELEASE={commit}".encode(),b"DATABASE_SCHEMA=138|f")
 missing=[marker.split(b"=",1)[0].decode() for marker in expected if marker not in output]
 if not re.search(rb"(?m)^OIDC_AUTH_ENABLE=(?:true|false)$",output): missing.append("OIDC_AUTH_ENABLE")
 return tuple(missing)

def upgrade(target, archive, backup, bootstrap_admin_email=""):
 if target not in TARGETS: raise ValueError("F1: only yunan-101 is authorized")
 if not archive.is_file(): raise ValueError("F2: pinned upstream archive is missing")
 if bootstrap_admin_email and not EMAIL_RE.fullmatch(bootstrap_admin_email): raise ValueError("F1: bootstrap admin email is malformed")
 branch=base.run(["git","branch","--show-current"],10)
 if branch.returncode or branch.stdout.strip()!="main": raise RuntimeError("F1: deployment must run from main")
 fetched=base.run(["git","fetch","--no-tags","origin","main"],120)
 if fetched.returncode: raise RuntimeError("F1: cannot verify origin/main; deployment stopped")
 resolved=base.run(["git","rev-parse","HEAD"],10)
 if resolved.returncode: raise RuntimeError("F1: local commit cannot be resolved")
 commit=resolved.stdout.strip()
 remote_main=base.run(["git","rev-parse","refs/remotes/origin/main"],10)
 if remote_main.returncode or remote_main.stdout.strip()!=commit:
  raise RuntimeError("F1: local HEAD is not the verified origin/main commit")
 if not SHA_RE.fullmatch(commit): raise RuntimeError("F1: invalid local commit")
 state=base.run(["git","status","--porcelain"],10)
 if state.returncode or state.stdout.strip(): raise RuntimeError("F1: commit intended changes before deployment")
 backup_match=re.fullmatch(r"/var/backups/cnz-weknora/([A-Za-z0-9_.-]+)",backup)
 if not backup_match or backup_match.group(1) in {".",".."}:
  raise ValueError("F3: backup must be a direct child of CNZ backup root")
 with tempfile.TemporaryDirectory(prefix="cnz-weknora-backend-") as tmp:
  work=Path(tmp); packed,fingerprint=make_bundle(commit,archive,work)
  checked=remote(target,PREFLIGHT,commit,fingerprint,backup,bootstrap_admin_email,timeout=90)
  if checked.returncode or b"BACKEND_PREFLIGHT_OK" not in checked.stdout: raise RuntimeError("F3: backend preflight rejected target")
  r=re.search(rb"RUNTIME_SHA=([0-9a-f]{40})",checked.stdout)
  a=re.search(rb"ACTIVE_SHA=([0-9a-f]{40})",checked.stdout)
  i=re.search(rb"OLD_IMAGE=(sha256:[0-9a-f]{64})",checked.stdout)
  w=re.search(rb"WORKSPACE_STATE=(ready|bootstrap_required|bootstrap_resume_required)",checked.stdout)
  if not r or not a or not i or not w: raise RuntimeError("F3: active/runtime release, image, or workspace state missing")
  release_state=release_state_from_preflight(checked.stdout)
  runtime_sha,active_sha,old_image=r.group(1).decode(),a.group(1).decode(),i.group(1).decode()
  workspace_state=w.group(1).decode()
  if release_state=="new":
   incoming=f"{REMOTE_ROOT}/.incoming-{commit}"
   create=f"set -euo pipefail; test ! -e {incoming!r} && test ! -L {incoming!r}; install -d -m 0755 {incoming!r}"
   if remote(target,create,commit,timeout=60).returncode: raise RuntimeError("F4: incoming release exists")
   if base.stream_bundle(target,commit,packed).returncode:
    base.cleanup_incoming(target,commit); raise RuntimeError("F4: source transfer failed")
   ready=remote(target,CONFIGURE,commit,timeout=60)
   if ready.returncode or b"BACKEND_RELEASE_READY" not in ready.stdout:
    base.cleanup_incoming(target,commit); raise RuntimeError("F4: source release staging failed")
  result=remote(target,UPGRADE,commit,runtime_sha,active_sha,old_image,fingerprint,backup,workspace_state,bootstrap_admin_email,timeout=3600)
  if result.returncode:
   match=re.search(rb"BACKEND_UPGRADE_FAILED_PHASE=([a-z_]+)",result.stdout+result.stderr)
   phase=match.group(1).decode() if match else "unknown"
   if b"BACKEND_ROLLBACK_" in result.stdout+result.stderr: phase += "; rollback attention required"
   raise RuntimeError(f"F5: app-only upgrade failed at {phase}")
  missing=missing_completion_markers(result.stdout,commit)
  if missing: raise RuntimeError("F6: completion marker missing: "+", ".join(missing))
  if workspace_state == "bootstrap_required" and b"WORKSPACE_BOOTSTRAP_CREATED=1" not in result.stdout: raise RuntimeError("F6: workspace bootstrap completion marker missing")
  print(f"CNZ WeKnora app upgraded at {commit}; schema 138 unchanged; OIDC stays disabled; workspace bootstrap={workspace_state}")

def main():
 parser=argparse.ArgumentParser(description=__doc__)
 parser.add_argument("--target",required=True)
 parser.add_argument("--upstream-archive",type=Path,required=True)
 parser.add_argument("--backup-path",required=True)
 parser.add_argument("--bootstrap-admin-email",default="",help="explicitly bind the existing sole system admin to a new CNZ workspace")
 args=parser.parse_args()
 try: upgrade(args.target,args.upstream_archive,args.backup_path,args.bootstrap_admin_email)
 except (OSError,RuntimeError,ValueError,subprocess.TimeoutExpired,tarfile.TarError) as exc:
  print(f"CNZ backend upgrade stopped safely: {exc}",file=sys.stderr); return 1
 return 0

if __name__=="__main__": raise SystemExit(main())
