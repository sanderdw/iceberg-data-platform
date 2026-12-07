# Changelog

## 0.1.0 - unreleased

- Extracted marimo notebooks from the core User Portal into a standalone Bridge 1.1.0 extension (`extensions/notebooks`).
- Uses Bridge `user-tokens` so every notebook session authenticates to Polaris as the signed-in user (`portal-...`), scoped strictly to one team, environment, and access level.
- Isolates container creation into a dedicated `nb-launcher` service so the web gateway never holds the Docker socket.
- Browser sessions use Keycloak `offline_access` and last until Keycloak refuses a refresh or the browser leaves them unused for 30 days; sign-out revokes the refresh token. Notebooks belong to their owner, not to one session, and stop when the owner has no credential left.
- At most `NOTEBOOKS_MAX_PER_USER` (3) running notebooks per person (429 `busy`); starts are serialized per notebook, and the gateway reconciles with the launcher every minute.
- The REST API follows the platform conventions: `GET /me`, `{notebook}` path parameters, `{"deleted": true, "notebook": ...}` on stop, and the convention's error codes.
- The notebook proxy refuses foreign origins on writes, sends `frame-ancestors 'self'` and builds upstream paths from the validated route path.
- Notebook containers no longer receive a catalog token in their environment.
- Starting a notebook where a team administrator has not enabled Notebooks fails with `409 extension_not_enabled`, which the Bridge now answers for `POST /teams/{team}/tokens` (it was 403).
- A removed team member or lowered role reaches running notebooks at their next token renewal. Disabling an environment stops its notebooks.
- Running notebooks live in the gateway's memory: restarting `nb-gateway` stops them. Files in the team volumes stay.
- On Docker, a notebook's network does not block private address ranges; that would need an egress proxy. On Kubernetes the NetworkPolicy blocks `networkPolicy.privateRanges`.

### Upgrade notes

- Notebook files now live in the volumes `iceberg-notebooks-work-*` (on Kubernetes the PVCs of the same names in `<namespace>-notebooks`). The volumes `iceberg-workspaces-work-*` of the notebooks in the core user portal are not picked up. Copy files you want to keep from the old volume to the new one yourself, for example with a temporary container that mounts both.
- On Kubernetes, the 0.x platform chart created the namespace `<namespace>-notebooks` and kept it on upgrade. This chart creates a namespace of the same name, so `helm install` fails Helm's ownership check. Before installing, delete the old namespace (`kubectl delete namespace <namespace>-notebooks`, which also deletes the old notebook volumes), or hand it to this release:

  ```bash
  kubectl annotate namespace <namespace>-notebooks meta.helm.sh/release-name=<notebooks release> meta.helm.sh/release-namespace=<namespace> --overwrite
  kubectl label namespace <namespace>-notebooks app.kubernetes.io/managed-by=Helm --overwrite
  ```
