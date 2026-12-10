---
name: notebooks
description: Start isolated marimo sessions and manage the team's Python notebooks (PyIceberg, DuckDB, Polars, Iceberg v3, dlt) on the Iceberg Data Platform through the Notebooks extension.
metadata:
  audience: user
---

# Notebooks (marimo)

Use the Notebooks extension MCP server (`/mcp`) when the user wants interactive Python notebooks, PyIceberg table/branch operations, Iceberg v3 experiments, Polars/Altair/Matplotlib exploration, or to run the platform's workshop example notebooks.

A **notebook** is a marimo file in the team's shared folder. A **session** is a running, isolated marimo instance in which the user opens notebooks for one database. Tools that work on notebooks go through a session, so start one first.

For quick ad-hoc SQL queries or saved SQL queries, prefer the core user portal's SQL tools (`query_sql`, `execute_sql`) rather than starting a session.

## Workflow

1. Call `whoami` to see the user's teams, roles, owned and shared databases, and which environments have Notebooks enabled.
2. If Notebooks is not enabled for the target team and environment, ask a team administrator before calling `enable_environment`.
3. Call `start_session(team, database, environment)` to start an isolated marimo session. Every session signs in as the user with a short-lived personal Polaris token scoped to that single team and environment (read-only for readers and shared databases; read/write for writers and administrators on owned databases). `list_sessions` shows the user's running sessions.
4. Use `list_notebooks(session)`, `create_notebook(session, name)`, `list_examples` and `copy_example(session, example)` to work with the team's notebooks.
5. Call `stop_session(session)` when the user is done; the notebooks stay in the team's folder. A person can run at most a few sessions at once (`busy` when the limit is reached), and a session started from this client keeps running only while the user is signed in to Notebooks in a browser or this client's token is still valid.
