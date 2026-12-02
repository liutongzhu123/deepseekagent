from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import cnz_oidc_contract as contract


def enabled_environment() -> dict[str, str]:
    return {
        "OIDC_AUTH_ENABLE": "true",
        "OIDC_AUTH_PKCE_ENABLED": "true",
        "OIDC_AUTH_ISSUER_URL": "https://sso.example.test/issuer",
        "OIDC_AUTH_DISCOVERY_URL": "https://sso.example.test/issuer/.well-known/openid-configuration",
        "OIDC_AUTH_CLIENT_ID": "cnz-weknora-test-client",
        "OIDC_AUTH_CLIENT_SECRET": "synthetic-secret-value",
        "OIDC_AUTH_SCOPES": "openid profile email",
        "FRONTEND_BASE_URL": "https://zqkb.yunanht.com",
    }


def runtime_entries(environment: dict[str, str]) -> list[str]:
    return [f"{key}={value}" for key, value in environment.items()]


def runtime_cli(entries: list[object]) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        [sys.executable, str(ROOT / "scripts/cnz_oidc_contract.py"), "--runtime-json"],
        input=json.dumps(entries).encode(),
        capture_output=True,
        check=False,
    )


def test_disabled_is_opt_in_and_compose_still_requires_pkce():
    assert contract.validate_oidc_environment({"OIDC_AUTH_ENABLE": "false"}) is False
    assert contract.validate_compose_environment({
        "OIDC_AUTH_ENABLE": "false", "OIDC_AUTH_PKCE_ENABLED": "true"
    }) is False
    with pytest.raises(contract.OIDCContractError, match="F2"):
        contract.validate_compose_environment({"OIDC_AUTH_ENABLE": "false"})


def test_enabled_synthetic_oidc_configuration_passes_without_disclosing_secret():
    assert contract.validate_compose_environment(enabled_environment()) is True


@pytest.mark.parametrize("value", ["yes", "1", "", "enabled"])
def test_f1_invalid_enable_values_fail_closed(value):
    env = enabled_environment()
    env["OIDC_AUTH_ENABLE"] = value
    with pytest.raises(contract.OIDCContractError, match="F1"):
        contract.validate_oidc_environment(env)


def test_f2_enabled_without_pkce_is_rejected():
    env = enabled_environment()
    env["OIDC_AUTH_PKCE_ENABLED"] = "false"
    with pytest.raises(contract.OIDCContractError, match="F2"):
        contract.validate_oidc_environment(env)


@pytest.mark.parametrize("key,value", [
    ("OIDC_AUTH_ISSUER_URL", "http://sso.example.test/issuer"),
    ("OIDC_AUTH_DISCOVERY_URL", "https://sso.example.test/discovery?debug=1"),
    ("OIDC_AUTH_JWKS_URI", "http://sso.example.test/keys"),
])
def test_f3_insecure_or_malformed_provider_urls_are_rejected(key, value):
    env = enabled_environment()
    env[key] = value
    with pytest.raises(contract.OIDCContractError, match="F3"):
        contract.validate_oidc_environment(env)


@pytest.mark.parametrize("key,value", [
    ("OIDC_AUTH_CLIENT_ID", ""),
    ("OIDC_AUTH_CLIENT_SECRET", ""),
    ("OIDC_AUTH_SCOPES", "profile email"),
])
def test_f4_missing_client_material_or_openid_scope_is_rejected(key, value):
    env = enabled_environment()
    env[key] = value
    with pytest.raises(contract.OIDCContractError, match="F4"):
        contract.validate_oidc_environment(env)


def test_f5_nonapproved_callback_origin_is_rejected():
    env = enabled_environment()
    env["FRONTEND_BASE_URL"] = "https://attacker.example.test"
    with pytest.raises(contract.OIDCContractError, match="F5"):
        contract.validate_oidc_environment(env)


def test_f6_cli_diagnostics_never_echo_client_secret():
    env = enabled_environment()
    env["OIDC_AUTH_ISSUER_URL"] = "http://invalid.example.test"
    env["DISABLE_REGISTRATION"] = "true"
    result = runtime_cli(runtime_entries(env))
    assert result.returncode == 1
    diagnostic = result.stdout + result.stderr
    assert b"F3" in diagnostic
    assert env["OIDC_AUTH_CLIENT_SECRET"].encode() not in diagnostic


def test_compose_cli_emits_only_mode_marker():
    config = {"services": {"app": {"environment": {
        "OIDC_AUTH_ENABLE": "false", "OIDC_AUTH_PKCE_ENABLED": "true"
    }}}}
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/cnz_oidc_contract.py")],
        input=json.dumps(config).encode(),
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == b"CNZ_OIDC_CONFIG_VALID enabled=false\n"
    assert result.stderr == b""


def test_oidc_only_cli_accepts_complete_synthetic_config_without_echoing_secret():
    config = {"services": {"app": {"environment": enabled_environment()}}}
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/cnz_oidc_contract.py"), "--oidc-only"],
        input=json.dumps(config).encode(),
        capture_output=True,
        check=False,
    )
    assert result.returncode == 0
    assert result.stdout == b"CNZ_OIDC_CONFIG_VALID enabled=true\n"
    assert result.stderr == b""
    assert b"synthetic-secret-value" not in result.stdout + result.stderr


def test_runtime_environment_cli_requires_pkce_even_when_oidc_is_disabled():
    env = {"OIDC_AUTH_ENABLE": "false", "OIDC_AUTH_PKCE_ENABLED": "false", "DISABLE_REGISTRATION": "true"}
    result = runtime_cli(runtime_entries(env))
    assert result.returncode == 1
    assert b"F2" in result.stderr


@pytest.mark.parametrize("key,second_value", [
    ("OIDC_AUTH_ENABLE", "false"),
    ("OIDC_AUTH_PKCE_ENABLED", "false"),
    ("FRONTEND_BASE_URL", "https://attacker.example.test"),
])
def test_f7_runtime_rejects_duplicate_security_keys_without_echoing_values(key, second_value):
    env = enabled_environment()
    env["DISABLE_REGISTRATION"] = "true"
    entries = runtime_entries(env) + [f"{key}={second_value}"]
    result = runtime_cli(entries)
    diagnostic = result.stdout + result.stderr
    assert result.returncode == 1
    assert b"F7" in diagnostic
    assert second_value.encode() not in diagnostic
    assert env["OIDC_AUTH_CLIENT_SECRET"].encode() not in diagnostic


@pytest.mark.parametrize("payload", [
    {"OIDC_AUTH_ENABLE": "true"},
    ["OIDC_AUTH_ENABLE"],
    ["=true"],
])
def test_f7_runtime_rejects_nonarray_or_malformed_environment(payload):
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts/cnz_oidc_contract.py"), "--runtime-json"],
        input=json.dumps(payload).encode(),
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1
    assert b"F7" in result.stderr


def test_f7_runtime_json_keeps_newlines_inside_values_and_cannot_forge_flags():
    env = enabled_environment()
    env["DISABLE_REGISTRATION"] = "true"
    env["OIDC_AUTH_CLIENT_SECRET"] = "synthetic-secret\nOIDC_AUTH_ENABLE=false\nOIDC_AUTH_PKCE_ENABLED=false\nFRONTEND_BASE_URL=https://attacker.example.test"
    result = runtime_cli(runtime_entries(env))
    assert result.returncode == 0
    assert result.stdout == b"CNZ_RUNTIME_CONFIG_VALID enabled=true profile=\n"
    assert b"synthetic-secret" not in result.stdout + result.stderr


@pytest.mark.parametrize("key,value", [
    ("DISABLE_REGISTRATION", "false"),
    ("WEKNORA_FEATURE_PROFILE", "upstream"),
])
def test_f8_runtime_rejects_open_registration_or_unapproved_profile(key, value):
    env = enabled_environment()
    env["DISABLE_REGISTRATION"] = "true"
    env[key] = value
    result = runtime_cli(runtime_entries(env))
    assert result.returncode == 1
    assert b"F8" in result.stderr
    assert value.encode() not in result.stdout + result.stderr
