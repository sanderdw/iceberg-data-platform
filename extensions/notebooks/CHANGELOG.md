# Changelog

## 0.1.0 - 2026-12-08

- **Serves its agent skill** at `/workspace/SKILL.md`, without sign-in, so `iceberg_connect.py init` and `update`
  put it in a workspace on people's computers, next to the platform's skills.
- A launcher refusal other than a conflict answers 503 `unavailable` and is logged; it never signs you out.
  Sign-out waits at most 5 seconds for Keycloak to revoke the refresh token.
- Extracted marimo notebooks from the core User Portal into a standalone Bridge 1.1.0 extension (`extensions/notebooks`).
- Uses Bridge `user-tokens` so every notebook session authenticates to Polaris as the signed-in user (`portal-...`), scoped strictly to one team, environment, and access level.
- Isolates container creation into a dedicated `nb-launcher` service so the web gateway never holds the Docker socket.
- Browser sessions use Keycloak `offline_access` and last until Keycloak refuses a refresh or the browser leaves them unused for 30 days; sign-out revokes the refresh token. Notebooks belong to their owner, not to one session, and stop when the owner has no credential left.
- At most `NOTEBOOKS_MAX_PER_USER` (3) running notebooks per person (429 `busy`); starts are serialized per notebook, and the gateway reconciles with the launcher every minute.
- The REST API follows the platform conventions: `GET /me`, `{notebook}` path parameters, `{"deleted": true, "notebook": ...}` on stop, and the convention's error codes.
- The notebook proxy refuses foreign origins on writes, sends `frame-ancestors 'self'` and builds upstream paths from the validated route path.
- Notebook containers receive no catalog token in their environment; they fetch it from the gateway.
- Starting a notebook where a team administrator has not enabled Notebooks fails with `409 extension_not_enabled`.
- A removed team member or lowered role reaches running notebooks at their next token renewal. Disabling an environment stops its notebooks.
- Running notebooks live in the gateway's memory: restarting `nb-gateway` stops them. Files in the team volumes stay.
- On Docker, a notebook's network does not block private address ranges; that would need an egress proxy. On Kubernetes the NetworkPolicy blocks `networkPolicy.privateRanges`.
