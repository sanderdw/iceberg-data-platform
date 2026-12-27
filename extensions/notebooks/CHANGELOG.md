# Changelog

## 0.1.2 - 2026-12-27

- **Faster catalog requests in sessions.** The session's catalog proxy no longer waits about 40 ms on most requests.
- Updated dlt to 1.34.0. It uses `meteorjson`, a fork of `orjson` with the fixes for PYSEC-2026-4403 through
  PYSEC-2026-4406, instead of the `simplejson` fallback.
- Updated FastAPI to 0.168.5, the MCP SDK to 2.4.1 and PyArrow to 27.0.0.

## 0.1.1 - 2026-12-16

- Updated marimo to 0.26.1 and dlt to 1.33.0. Sessions use dlt’s `simplejson` fallback while the
  published versions of `orjson` are affected by PYSEC-2026-4403 through PYSEC-2026-4406.
- **A notebook is a file, a session runs it.** A notebook is a marimo file in the team's shared folder; the running,
  isolated marimo instance in which you open notebooks for one database is a **session**. The names now say so,
  without aliases. MCP tools: `list_sessions`, `start_session` and `stop_session(session)` (were `list_notebooks`,
  `start_notebook` and `stop_notebook(notebook)`), and `list_notebooks(session)`, `create_notebook(session, name)`
  and `copy_example(session, example)` (were `list_notebook_files`, `create_notebook_file` and
  `copy_example_notebook`). REST: `GET`/`POST /api/v1/sessions`, `DELETE /sessions/{session}`,
  `GET`/`POST /sessions/{session}/notebooks` and `POST /sessions/{session}/examples/{example}`, operationIds
  `listSessions` … `copyExample`, the list envelope `{"sessions": [...]}`, `{"deleted": true, "session": ...}` on
  stop and the error code `unknown_session`. The page says sessions. Team folders, volumes, PVCs and the
  `MAX_NOTEBOOKS`, `NOTEBOOKS_MAX_PER_USER` and `NOTEBOOK_*` settings stay as they are: update scripts and agent
  instructions, nothing else.
- **Catalogs attach with `URI`.** DuckDB 2.0 deprecates `ENDPOINT` on an Iceberg `ATTACH`, so notebooks use `URI`.
  `ENDPOINT` on an S3 secret is unchanged.
- **Images without pip.** The service image has neither pip nor uv. The session image keeps uv, with which marimo
  installs a notebook's packages; `pip` is gone there too. Base images are pinned by digest.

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
