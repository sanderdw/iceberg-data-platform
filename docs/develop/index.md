# Develop

These pages are for people who build the platform or its extensions from source, or who want to know how it works inside. To install and use the platform, start at [installation](../install.md).

## Principles

Five principles behind every choice. Check a change against all five.

1. **Clean UX.** One design system, the [Iceberg Data Platform Design System](design-system.md), in both portals, every extension and this documentation. From sign-in to a SQL query in a few clicks, and a Getting started page in each portal.
2. **API first.** The portal is just a client. Every button is a documented route with an OpenAPI schema, so a script can do everything a person can.
3. **AI native.** Agents are first-class users. Both portals serve MCP with the user's own identity, data products carry their meaning in a semantic model, and agent skills ship with the installer.
4. **Open source.** No licences. Every building block is Apache-2.0 or MIT, and so is the platform. No vendor account and no trial clock.
5. **Loosely coupled.** Open interfaces between the components: Iceberg REST, S3, OIDC and MCP, so you can replace one block without touching the others. Bigger capabilities come as extensions behind one contract, so the core stays small.

## Pages

How-to guides:

- [Run from source](run-from-source.md): build and start both stacks from a checkout.
- [Contributing](contributing.md): development setup, tests and pull requests.
- [Kubernetes](kubernetes.md): the Helm charts, the Kubernetes backends and testing on kind.
- [Publishing a release](releasing.md).

Reference:

- [Resource model](resource-model.md): how users, teams, roles, databases and shares are stored in Polaris.
- [Form validation](form-validation.md): the rules both portals and the API enforce.
- [Extension Bridge](extension-bridge.md): the contract between the core and its extensions.
- [API and MCP conventions](api-conventions.md): the rules every extension's API and MCP server follow.
- [Iceberg Data Platform Design System](design-system.md): the tokens, components, chart palette and writing rules of every screen.

Concepts:

- [Architecture](architecture.md): components, authorization boundaries and the repository layout.
- [Keycloak](keycloak.md): realm, clients, configuration and deployment boundaries.

Extension internals: [Notebooks](notebooks.md), [Conversational BI](conversational-bi.md), [dbt pipelines](dbt.md), [Ingestion (dlt)](ingestion.md), [Replication (OLake)](replication.md), [Maintenance](maintenance.md), [OpenMetadata](openmetadata.md), [Evaluations](evaluations.md) and [Machine Learning](machine-learning.md).
