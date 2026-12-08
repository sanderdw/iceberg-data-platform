# Machine Learning for the Iceberg Data Platform

From a question to a trained, evaluated model and its predictions, for analysts who are new to machine
learning. An agent interviews the person, investigates one of their team's tables, proposes a plan, and
after one approval trains a baseline, a linear model and XGBoost in an isolated run. It explains how the data
looks to machine learning, why it chose the model, and how to read the results. Predictions land in an
Apache Iceberg table. People use the chat; AI agents and scripts use the same capabilities through MCP and a
REST API.

Two rules hold everywhere: the LLM never writes the code that profiles, trains or scores (it fills in a plan
the extension checks against an allowlist), and it never supplies a fact (the extension's code computes the
findings and figures, and the agent cites them).

This is an extension: its own Compose project (`iceberg-ml`) and Helm chart (`deploy/helm/iceberg-ml`,
published as `oci://ghcr.io/sanderdw/charts/iceberg-ml`), dependencies, images, version and releases. It uses
the platform only through the **Extension Bridge v1** (`contracts/bridge` in the platform repository), Iceberg
REST and S3, so the platform and this extension upgrade independently.

## Documentation

- [Machine Learning](https://sanderdw.github.io/iceberg-data-platform/machine-learning/): install, use, connect an AI agent and limits.
- [Machine Learning internals](https://sanderdw.github.io/iceberg-data-platform/develop/machine-learning/): architecture, the agent evaluation, install from source and development.
- [Decisions](DECISIONS.md) and the [changelog](CHANGELOG.md)

## License

Apache-2.0. See [NOTICE](NOTICE) and [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md).
