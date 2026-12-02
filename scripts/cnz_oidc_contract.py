"""Fail-closed configuration contract for the testkb CNZ WeKnora OIDC RP.

Failure cases:
F1 invalid enable flag: reject unknown values instead of guessing the mode.
F2 enabled without PKCE S256: reject downgrade.
F3 enabled with a malformed/non-HTTPS issuer, discovery URL, or endpoint: reject.
F4 enabled without client ID/secret or the openid scope: reject.
F5 enabled with a callback base other than the approved HTTPS CNZ origin: reject.
F6 diagnostics must never include client secret or other environment values.
F7 runtime environment input is not a JSON string array or contains a malformed
   entry or duplicate key: reject rather than guessing which value the app uses.
F8 runtime registration is enabled or the feature profile is outside the CNZ
   allowlist: reject the live runtime state.

OIDC remains opt-in. This module validates configuration only; it never enables
OIDC, mutates a release, or prints secret values.
"""
from __future__ import annotations

from collections.abc import Mapping
from urllib.parse import urlsplit


CNZ_PUBLIC_ORIGIN = "https://zqkb.yunanht.com"
ENDPOINT_KEYS = (
    "OIDC_AUTH_AUTHORIZATION_ENDPOINT",
    "OIDC_AUTH_TOKEN_ENDPOINT",
    "OIDC_AUTH_USER_INFO_ENDPOINT",
    "OIDC_AUTH_JWKS_URI",
)


class OIDCContractError(ValueError):
    """Safe-to-display OIDC configuration error with no supplied values."""


def _https_url(value: str, label: str) -> None:
    try:
        parsed = urlsplit(value)
        host = parsed.hostname
        _ = parsed.port
    except ValueError as exc:
        raise OIDCContractError(f"F3: invalid {label} URL") from exc
    if (
        parsed.scheme.lower() != "https"
        or not host
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise OIDCContractError(f"F3: {label} must be an HTTPS URL without credentials, query, or fragment")


def validate_oidc_environment(
    environment: Mapping[str, object], *, require_pkce: bool = False
) -> bool:
    """Validate an app environment; return whether OIDC is enabled.

    Error messages are deliberately value-free so callers may safely surface
    them while the mapping contains the confidential client secret.
    """
    raw_enabled = str(environment.get("OIDC_AUTH_ENABLE", "false")).strip().lower()
    if raw_enabled not in {"true", "false"}:
        raise OIDCContractError("F1: OIDC enable flag must be true or false")
    enabled = raw_enabled == "true"
    pkce = str(environment.get("OIDC_AUTH_PKCE_ENABLED", "")).strip().lower()
    if require_pkce and pkce != "true":
        raise OIDCContractError("F2: CNZ Compose must keep OIDC PKCE enabled")
    if not enabled:
        return False
    if pkce != "true":
        raise OIDCContractError("F2: enabled CNZ OIDC requires PKCE S256")

    issuer = str(environment.get("OIDC_AUTH_ISSUER_URL", "")).strip()
    discovery = str(environment.get("OIDC_AUTH_DISCOVERY_URL", "")).strip()
    client_id = str(environment.get("OIDC_AUTH_CLIENT_ID", "")).strip()
    client_secret = str(environment.get("OIDC_AUTH_CLIENT_SECRET", "")).strip()
    if not issuer:
        raise OIDCContractError("F3: OIDC issuer is required")
    if not discovery:
        raise OIDCContractError("F3: OIDC discovery URL is required")
    _https_url(issuer, "issuer")
    _https_url(discovery, "discovery")

    for key in ENDPOINT_KEYS:
        endpoint = str(environment.get(key, "")).strip()
        if endpoint:
            _https_url(endpoint, "OIDC endpoint")

    if not client_id or not client_secret:
        raise OIDCContractError("F4: OIDC client credentials are required")
    scopes = set(str(environment.get("OIDC_AUTH_SCOPES", "openid profile email")).replace(",", " ").split())
    if "openid" not in scopes:
        raise OIDCContractError("F4: OIDC scopes must include openid")

    public_origin = str(environment.get("FRONTEND_BASE_URL", "")).strip().rstrip("/")
    if public_origin != CNZ_PUBLIC_ORIGIN:
        raise OIDCContractError("F5: declared public origin must match the approved CNZ HTTPS origin")
    _https_url(public_origin, "frontend base")
    return True


def validate_compose_environment(environment: Mapping[str, object]) -> bool:
    """Validate CNZ rendered Compose settings, retaining the PKCE invariant."""
    return validate_oidc_environment(environment, require_pkce=True)


def parse_runtime_environment(payload: object) -> dict[str, str]:
    """Parse Docker's JSON Config.Env array without losing value boundaries."""
    if not isinstance(payload, list):
        raise OIDCContractError("F7: runtime environment must be a JSON string array")
    environment: dict[str, str] = {}
    for entry in payload:
        if not isinstance(entry, str) or "=" not in entry:
            raise OIDCContractError("F7: runtime environment entry is malformed")
        key, value = entry.split("=", 1)
        if not key or key in environment:
            raise OIDCContractError("F7: runtime environment keys must be unique")
        environment[key] = value
    return environment


def validate_runtime_environment(payload: object) -> tuple[bool, str]:
    """Validate runtime OIDC, registration, and CNZ profile from Docker JSON."""
    environment = parse_runtime_environment(payload)
    enabled = validate_compose_environment(environment)
    if environment.get("DISABLE_REGISTRATION") != "true":
        raise OIDCContractError("F8: runtime registration must remain disabled")
    profile = str(environment.get("WEKNORA_FEATURE_PROFILE", "")).strip()
    if profile not in {"", "cnz-knowledge-admin"}:
        raise OIDCContractError("F8: runtime feature profile is not approved")
    return enabled, profile


if __name__ == "__main__":
    import json
    import sys

    try:
        if sys.argv[1:] == ["--runtime-json"]:
            enabled, profile = validate_runtime_environment(json.load(sys.stdin))
            print(f"CNZ_RUNTIME_CONFIG_VALID enabled={str(enabled).lower()} profile={profile}")
            raise SystemExit(0)
        elif sys.argv[1:] == ["--oidc-only"]:
            payload = json.load(sys.stdin)
            app = payload["services"]["app"]
            env = app["environment"]
            enabled = validate_oidc_environment(env)
        else:
            payload = json.load(sys.stdin)
            app = payload["services"]["app"]
            env = app["environment"]
            enabled = validate_compose_environment(env)
    except (KeyError, TypeError, json.JSONDecodeError, OIDCContractError) as exc:
        # Only fixed, value-free validation messages are emitted.
        print(str(exc) if isinstance(exc, OIDCContractError) else "CNZ OIDC configuration is malformed", file=sys.stderr)
        raise SystemExit(1)
    print(f"CNZ_OIDC_CONFIG_VALID enabled={str(enabled).lower()}")
