# Notebooks Extension

Interactive **marimo** notebooks for the Iceberg Data Platform, running in isolated per-user containers or Kubernetes pods with **scoped personal Polaris tokens** issued through Extension Bridge v1 (`user-tokens`).

- Each team and environment shares one `/work` filespace across its databases.
- Each open database runs in its own hardened container/pod with your own identity, scoped strictly to that team, environment, and role (`read` or `write`, plus read-only received team shares).
- Only `nb-launcher` holds the Docker socket (or Kubernetes pod RBAC in the dedicated notebooks namespace).
- A notebook belongs to its owner and renews its token while the owner has a credential at the gateway: a browser session (Keycloak `offline_access`, up to 90 days, ended after 30 days unused), or a bearer token used with the API or MCP within the last few minutes. Signing out stops the owner's notebooks when no credential is left.
- At most `NOTEBOOKS_MAX_PER_USER` (3) running notebooks per person and `MAX_NOTEBOOKS` (8) in all; chart values `notebooks.maxPerUser` and `notebooks.maxConcurrent`. A start beyond either answers `429 busy`.
- Running notebooks are kept in the gateway's memory: restarting it stops them. Team files stay in the `iceberg-notebooks-work-*` volumes.

See the [Notebooks documentation](https://sanderdw.github.io/iceberg-data-platform/notebooks/) and the [OpenAPI contract](contracts/notebooks-api/v1/openapi.yaml).
