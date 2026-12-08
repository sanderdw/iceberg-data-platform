---
name: notebooks
description: Launch and manage isolated marimo Python notebooks (PyIceberg, DuckDB, Polars, Iceberg v3, dlt) on the Iceberg Data Platform through the Notebooks extension.
metadata:
  audience: user
---

# Notebooks (marimo)

Use the Notebooks extension MCP server (`/mcp`) when the user wants interactive Python notebooks, PyIceberg table/branch operations, Iceberg v3 experiments, Polars/Altair/Matplotlib exploration, or to run the platform's workshop example notebooks.

For quick ad-hoc SQL queries or saved SQL queries, prefer the core user portal's SQL tools (`run_sql_read`, `run_sql_write`) rather than launching a notebook container.

## Workflow

1. Call `whoami` to see the user's teams, roles, owned and shared databases, and which environments have Notebooks enabled.
2. If Notebooks is not enabled for the target team and environment, ask a team administrator before calling `enable_environment`.
3. Call `start_notebook(team, database, environment)` to launch an isolated marimo session. Every notebook signs in as the user with a short-lived personal Polaris token scoped to that single team and environment (read-only for readers and shared databases; read/write for writers and administrators on owned databases).
4. Use `list_notebook_files(notebook)`, `create_notebook_file`, `list_examples`, and `copy_example_notebook` to work with the team's shared notebook files.
5. Call `stop_notebook(notebook)` when the user is done with a session. A person can run at most a few notebooks at once (`busy` when the limit is reached), and a notebook started from this client keeps running only while the user is signed in to Notebooks in a browser or this client's token is still valid.
