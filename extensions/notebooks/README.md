# Notebooks Extension

Interactive **marimo** notebooks for the Iceberg Data Platform, running in isolated per-user containers or Kubernetes pods with **scoped personal Polaris tokens** issued through Extension Bridge v1 (`user-tokens`).

- Each team and environment shares one `/work` filespace across its databases.
- Each open database runs in its own hardened container/pod with your own identity, scoped strictly to that team, environment, and role (`read` or `write`, plus read-only received team shares).
- Only `nb-launcher` holds the Docker socket (or Kubernetes pod RBAC in the dedicated notebooks namespace).
