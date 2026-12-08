# Keycloak identity and access

Keycloak handles sign-in for both portals, the extensions and MCP clients. Polaris handles teams and data permissions. Startup runs `keycloak-bootstrap` (on Kubernetes a post-install and post-upgrade hook Job), which provisions the `iceberg` realm, its clients and the `platform-admin` account. It creates no demo users, teams or databases. To manage accounts, see the [administration guide](../admin-guide.md#teams-databases-and-users).

## Configuration

`scripts.setup` derives `PORTAL_ORIGIN`, `USER_ORIGIN`, `KEYCLOAK_ORIGIN` and `OIDC_ISSUER` from `PORT`, `USER_PORT` and `KEYCLOAK_PORT`. Set the ports before the first setup. If you change a port later, you must also update the origins and the client redirect and logout URIs in Keycloak, because an existing realm is never re-imported. Issuer and redirect origins must match exactly, so use `localhost`.

Keycloak access beyond localhost needs HTTPS and matching issuer and redirect URLs; see [deploying beyond localhost](../security.md#deploying-beyond-localhost). For a class or demo, the [quick-share skill](../agent-skills.md) sets this up.

On Kubernetes, the chart derives the origins from `baseDomain` and `hosts` and imports the realm once, with an init container that runs `scripts.setup --realm-json`; set them before the first install. Keycloak's administration console and the `master` realm are never routed: the master realm's front-end address is `keycloak.adminOrigin` (`http://localhost:8080`), reached through `kubectl port-forward`, and because nothing outside the cluster reaches that realm it accepts plain HTTP.

To run a portal directly from source, see [contributing](contributing.md).

## Authentication and data access

```mermaid
sequenceDiagram
    participant B as Browser
    participant P as Portal
    participant K as Keycloak
    participant C as Polaris
    B->>P: Sign in
    P->>K: Authorization code with PKCE, state and nonce
    K->>B: Login or existing SSO session
    B->>P: Authorization callback
    P->>K: Code exchange (server side)
    P->>P: Verify signatures, issuer, audiences, nonce and subject
    P->>C: Check explicit user mapping and data token
    P->>B: Opaque HttpOnly session cookie
    opt Access token close to expiry
        P->>K: Refresh token exchange (server side)
        P->>P: Revalidate identity and required roles
    end
    P->>C: Catalog browsing and previews with the user's bearer token
    C->>P: Authorized metadata and scoped storage credentials
```

- **Portals** use confidential clients with the authorization code flow and PKCE. Tokens are verified against JWKS (RS256). The browser only receives an opaque session cookie. Refresh tokens stay in server memory and never reach browsers or notebooks.
- **Extensions** sign in through their own confidential client `ext-<id>`, with the authorization code flow and PKCE, and ask for the `offline_access` scope. This follows Snowflake's OAuth refresh tokens: access tokens stay short and renew silently, and the refresh token lasts as long as Keycloak's offline session, not the browser's SSO session. The browser gets an opaque session cookie; the refresh token stays in the extension's memory. Keycloak refusing a refresh (`400` or `401`) ends the session; Keycloak being unreachable or answering `5xx` keeps it, and the extension answers `503` until Keycloak is back.
- **Portal administration** requires the `iceberg-admin` client role `platform-admin`. A role with a similar name in another client doesn't count. An account without it whose linked user is Administrator of at least one team gets a read-only session instead: the portal reads the team roles from Polaris at sign-in and again at most a minute later.
- **Polaris** runs in mixed mode. User tokens carry a `polaris.principal_name` claim naming the linked `portal-…` principal. Only realm administrators can edit that attribute. The gateway also checks the Keycloak issuer and subject stored on the principal. `PRINCIPAL_ROLE:ALL` activates only the roles Polaris already granted. Client-secret authentication remains for service identities and data shares.
- **MCP clients** such as Codex, GitHub Copilot and Claude Code use one public client per MCP server, named after the server as agents register it: `iceberg-user-mcp`, `iceberg-admin-mcp` and `iceberg-<id>-mcp` for each extension. They use PKCE and no secret, so the extension ids `user` and `admin` are reserved. Their redirects are `http://localhost/*` and `http://127.0.0.1/*`. For an http loopback address, Keycloak ignores the port, so agents can use their own callback port and path (RFC 8252). The only remote hosts are the exact `https` callbacks in `MCP_REDIRECT_URIS`, for hosted clients such as claude.ai; `scripts.setup` refuses wildcards there, and the bootstrap sets the same list on every `iceberg-*-mcp` client. Each portal accepts on `/mcp` only tokens with its own client as `azp`, so browser tokens and tokens for the other portal's server are refused, and it authorizes every call. The admin endpoint also needs `platform-admin`, which comes from the client's `roles` default scope. The bootstrap disables `iceberg-*-mcp` and `ext-*` clients that belong to no portal or registered extension. Keep token exchange disabled.
- **Tools on the user's computer** use the public `iceberg-cli` client with the device authorization grant: no secret and no redirect. The user approves a code in the browser, and the downloadable `iceberg_connect.py` helper then calls Polaris and RustFS directly with the user's token. Only Polaris grants apply on that path. The gateway's issuer and subject check doesn't. Access tokens of this client last one hour, so DuckDB and DBeaver sessions don't expire after 15 minutes.

## Deployment boundaries

- Access tokens last 15 minutes and renew automatically. Portal sessions last at most eight hours, or less if Keycloak refuses renewal.
- Sign-ins with a refresh token (extension web pages, MCP clients and `iceberg_connect.py`) are Keycloak offline sessions. They end `OFFLINE_SESSION_DAYS` days after sign-in (1 to 90, default 90; chart value `keycloak.offlineSessionDays`), or sooner after 30 days without use. `keycloak-bootstrap` applies the setting to the realm on every start. Signing out, disabling the user or removing the session in Keycloak ends one at once.
- The Notebooks extension renews each running notebook's catalog token with its owner's credentials; see [Notebooks](../notebooks.md#how-sessions-work). A native DuckDB attachment reaches Polaris through a loopback proxy in the notebook kernel, which adds the current token to each request; DuckDB itself holds only a random per-process secret for that proxy.
- Signing out of a portal ends that portal's session, then signs out of Keycloak with the session's ID token as `id_token_hint`, so Keycloak asks for no confirmation. When Keycloak signs in an account a portal refuses, the portal names the account and the reason and offers **Sign in with another account**, which signs out of Keycloak the same way. Signing out of an extension ends that extension's session, revokes its refresh token at Keycloak and signs out of Keycloak. Extension sign-ins are offline sessions, so signing out of the user portal or of one extension does not sign you out of the other extensions. There is no back-channel logout. A session in the other portal, a copied token or vended S3 credentials stay valid until they expire. Disabling an account or removing its admin role doesn't invalidate tokens that were already issued.
- MCP clients and `iceberg_connect.py` keep their offline refresh token on the user's machine. Revoke it in Keycloak under the user's offline **Sessions**, or with `uv run iceberg_connect.py logout`.
- Sessions are in memory, in the portals and in every extension, so each needs a single replica, and a restart or upgrade ends its sessions. A restarted extension signs you in again without asking while your Keycloak sign-in in the browser lasts. The refresh tokens of the ended extension sessions are not revoked; they stay in Keycloak as offline sessions until 30 days without use end them.
- With Compose, Keycloak runs in `start-dev` mode with a local database. The Kubernetes chart runs `keycloak start` on Postgres behind HTTPS. Production still needs backups, MFA, key rotation and audit events.

## Demo fixtures

The Keycloak browser tests need optional demo accounts on a development stack:

```bash
uv run python -m scripts.setup --demo
docker compose run --build --rm keycloak-bootstrap --demo
```

On Kubernetes, `--set demo=true` does the same; the passwords are `DEMO_*_PASSWORD` in the Secret `iceberg-platform`.

This creates `demo-admin`, `demo-writer`, `demo-reader` and `demo-outsider`, with their `DEMO_*_PASSWORD` credentials in `.env`. Writers and readers can access `demo-demo`. `demo-private` belongs to another team, and the outsider has no platform identity. See [Contributing](contributing.md#tests) for the tests that use them.

## References

- [Keycloak server administration](https://www.keycloak.org/docs/latest/server_admin/index.html)
- [Polaris external identity providers](https://polaris.apache.org/releases/1.9.1/managing-security/external-idp/)
