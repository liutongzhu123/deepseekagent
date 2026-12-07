# CNZ WeKnora OIDC opt-in contract

OIDC remains disabled in the current CNZ runtime at `https://zqkb.yunanht.com`. This contract only permits a future backend upgrade to carry an explicit, fully configured OIDC mode; it does not provision an IdP, bind users, enable OIDC, or perform deployment.

## Gate

The rendered app environment must satisfy all of the following before an enabled upgrade is accepted:

- `OIDC_AUTH_ENABLE` is exactly `true` or `false`; unknown values fail closed.
- `OIDC_AUTH_PKCE_ENABLED=true`; enabled OIDC without PKCE is rejected.
- Issuer and discovery URLs, plus any explicitly configured authorization, token, UserInfo, and JWKS endpoints, use HTTPS and contain no credentials, query, or fragment.
- Client ID, client secret, and the `openid` scope are present.
- `FRONTEND_BASE_URL` is exactly `https://zqkb.yunanht.com`.

The locked WeKnora v0.9.1 handler uses `frontendBaseURLFor` when deriving the OIDC callback, then appends `/api/v1/auth/oidc/callback`; the CNZ overlay fixes `FRONTEND_BASE_URL` to the approved origin. The [handler implementation](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/handler/auth.go#L364-L372) and [base URL lookup](https://github.com/Tencent/WeKnora/blob/v0.9.1/internal/handler/tenant_invite_link.go#L28-L36) establish that contract. The live `zqkb` Nginx TLS vhost was also read-only checked to forward `Host` and `X-Forwarded-Proto`. Register `https://zqkb.yunanht.com/api/v1/auth/oidc/callback` with the IdP. These checks do not prove provider metadata, TLS trust chain, callback registration, issuer match, account binding, or end-to-end SSO.

## Lifecycle behavior

- First install and the transient bootstrap service keep OIDC disabled.
- Backend upgrades validate both the old and new rendered Compose configurations before replacing only the app container. The new runtime is validated again after restart; logs report only `enabled=true|false`.
- Runtime checks read Docker `Config.Env` as a JSON string array, split each entry only at its first `=`, and reject malformed or duplicate keys. A newline inside a secret value remains part of that value and cannot impersonate another setting; diagnostics contain only the validated mode/profile marker.
- The backup script's compatibility path for an older release without the shared validator applies the same registration/profile restrictions and also requires `OIDC_AUTH_PKCE_ENABLED=true`; malformed or failed reads stop the backup. Backend rollback requires a complete validated runtime marker, while Ollama rollback requires a successful JSON read before comparing even an optional empty URL; neither accepts a failed inspection as proof of recovery.
- Frontend-only upgrades validate the current and proposed configurations and do not change the app container.
- Backup accepts an older release only when runtime OIDC is disabled. A release containing the validator may be backed up with OIDC enabled only if the same runtime contract passes.
- The restore contract currently rejects an OIDC-enabled snapshot; it does not rewrite the snapshot into an OIDC-disabled restore configuration.

Never put client secrets in chat, PRs, command arguments, diagnostics, or deployment output. Configure credentials through the protected runtime environment, then run the reviewed backend upgrade path. User bindings remain explicit `(issuer, subject)` mappings; matching email addresses do not grant access.

## Current CNZ runtime baseline

Read-only container inspection on 2026-12-07 at SSH alias `yunan-101` confirmed `OIDC_AUTH_ENABLE=false`, `OIDC_AUTH_PKCE_ENABLED=true`, and `FRONTEND_BASE_URL=https://zqkb.yunanht.com`. The six `cnz-weknora-*` containers were running; five configured healthchecks were healthy. The `yunan-persist` stack was independently observed at 5/5 healthy. An unauthenticated request to `/api/v1/auth/providers` returned HTTP 401; this is an authentication gate, not evidence of OIDC configuration or overall service health. No IdP credentials or customer data were used. Earlier `testkb` observations in this document are historical and do not select the current deployment target.
