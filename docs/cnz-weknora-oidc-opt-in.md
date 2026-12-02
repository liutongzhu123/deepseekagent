# CNZ WeKnora OIDC opt-in contract

OIDC remains disabled in the current testkb runtime. This contract only permits a future backend upgrade to carry an explicit, fully configured OIDC mode; it does not provision an IdP, bind users, enable OIDC, or perform deployment.

## Gate

The rendered app environment must satisfy all of the following before an enabled upgrade is accepted:

- `OIDC_AUTH_ENABLE` is exactly `true` or `false`; unknown values fail closed.
- `OIDC_AUTH_PKCE_ENABLED=true`; enabled OIDC without PKCE is rejected.
- Issuer and discovery URLs, plus any explicitly configured authorization, token, UserInfo, and JWKS endpoints, use HTTPS and contain no credentials, query, or fragment.
- Client ID, client secret, and the `openid` scope are present.
- `FRONTEND_BASE_URL` is exactly `https://zqkb.yunanht.com`.

`FRONTEND_BASE_URL` is only a declared expected public origin checked by this deployment contract. WeKnora builds the OIDC callback from the incoming request origin, so this check does not pin the effective callback. Before enabling login, verify the reverse proxy preserves the intended HTTPS host and register the observed exact callback path (for v0.9.1, `/api/v1/auth/oidc/callback`) with the IdP. A valid config contract does not prove provider metadata, TLS trust chain, callback registration, issuer match, account binding, or end-to-end SSO.

## Lifecycle behavior

- First install and the transient bootstrap service keep OIDC disabled.
- Backend upgrades validate both the old and new rendered Compose configurations before replacing only the app container. The new runtime is validated again after restart; logs report only `enabled=true|false`.
- Frontend-only upgrades validate the current and proposed configurations and do not change the app container.
- Backup accepts an older release only when runtime OIDC is disabled. A release containing the validator may be backed up with OIDC enabled only if the same runtime contract passes.
- The restore contract currently rejects an OIDC-enabled snapshot; it does not rewrite the snapshot into an OIDC-disabled restore configuration.

Never put client secrets in chat, PRs, command arguments, diagnostics, or deployment output. Configure credentials through the protected runtime environment, then run the reviewed backend upgrade path. User bindings remain explicit `(issuer, subject)` mappings; matching email addresses do not grant access.
