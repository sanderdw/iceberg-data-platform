# Notebooks (marimo) for the Iceberg Data Platform

Interactive [marimo](https://marimo.io/) Python notebooks on a team's Iceberg databases and received shares,
with eleven worked examples. A person opens notebooks in a session: an isolated container (a Pod on Kubernetes)
for one database that signs in as the person who started it, with a short-lived Polaris token scoped to one team and environment.

This is an extension: its own Compose project (`iceberg-notebooks`) and Helm chart (`deploy/helm/iceberg-notebooks`,
published as `oci://ghcr.io/sanderdw/charts/iceberg-notebooks`), dependencies, images, version and releases. It uses
the platform only through the **Extension Bridge v1** (`contracts/bridge` in the platform repository, capability
`user-tokens`), Iceberg REST and S3, so the platform and this extension upgrade independently.

## Documentation

- [Notebooks (marimo)](https://sanderdw.github.io/iceberg-data-platform/notebooks/): install, how sessions work, the examples, and the API and MCP server.
- [Notebooks internals](https://sanderdw.github.io/iceberg-data-platform/develop/notebooks/): architecture, install from source and development.
- The [OpenAPI contract](contracts/notebooks-api/v1/openapi.yaml)
- [Decisions](DECISIONS.md) and the [changelog](CHANGELOG.md)

## License

Apache-2.0; see [LICENSE](LICENSE), [NOTICE](NOTICE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
