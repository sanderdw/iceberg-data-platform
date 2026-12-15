# Find recurring MCP problems locally

The user portal can record how agents use its MCP tools. Agents can explain a problem even when a tool
succeeded. A local command combines those reports with call patterns and suggests what to investigate.
It runs on demand with Python 3.11 or newer and needs no external services. Calls to the administration
portal and extension MCP endpoints are outside its scope.

## Enable collection

Collection is **off by default**. With it off, the MCP tool list and inputs are unchanged.

For Compose, set `MCP_QUALITY=true` in the installation's `.env` and recreate the user portal.
From a source checkout, run

```bash
docker compose -f compose.users.yaml up -d --build --wait users
```

With the installation bundle, omit `--build`. For Helm, set `users.mcpQuality` to `true` in the platform
chart. Reconnect MCP clients so they refresh their cached tools.

## Give feedback

Every user portal tool now accepts a short optional `intent` of up to 120 characters, such as
`"Find the source of a table"`. The gateway removes it before running the tool.
When a tool is confusing, incomplete or needs a workaround, call `send_feedback` on the user portal.
Give the name of an existing tool, using the closest match for a missing tool.

```json
{
  "tool": "list_tables",
  "category": "missing_information",
  "intent": "Find the most recently updated table",
  "feedback": "I had to describe each table to compare update times.",
  "suggestion": "Include the last update time in the list."
}
```

The categories are `missing_information`, `missing_tool`, `confusing_input`, `unexpected_result`,
`unclear_error`, `slow` and `other`. Feedback is required (400 characters maximum). The suggestion
(240 characters) and intent are optional. A successful write returns `{"recorded": true}`.
Feedback is a local MCP diagnostic operation. The ordinary REST operations and their results stay the same.

## Review the report

Run the command as an operator from the repository or installation directory.

```bash
python3 scripts/mcp_quality.py --docker
python3 scripts/mcp_quality.py --docker --days 1 --minimum 1 --json
```

`--docker` reads from the `users` service in `compose.users.yaml`. Use `--db /path/to/events.sqlite3`
to read a local file. On Kubernetes, pass `--pod namespace/pod` to read the user portal in the current
kubectl context.

```bash
pod=$(kubectl -n iceberg get pods -l app.kubernetes.io/component=users -o jsonpath='{.items[0].metadata.name}')
python3 scripts/mcp_quality.py --pod "iceberg/$pod"
```

The default report compares the last seven days with the seven before them. Choose 1–15 days with
`--days`. Each finding includes both call counts, up to three recent examples and a suggested next step.
An agent report appears immediately. Trace patterns appear after three occurrences in either period by
default. Use `--events` for individual records in JSON Lines format for the selected period.

| Pattern | What the gateway observed |
| --- | --- |
| `invalid_input`, `refused`, `error` | Input validation failed, the tool returned a handled failure, or the call raised an unexpected error. |
| `retry` | The same tool ran again after a failure. |
| `repeat`, `discovery` | Three consecutive calls to one tool. Discovery covers tools starting with `list_` or `describe_`. |
| `sql_fallback` | A failed `query_semantic_model` was followed by `query_sql`. |
| `last_call_failed` | The last observed call in a window failed at least 15 minutes ago. |
| `slow` | A call took at least five seconds, including any requested wait. |

The gateway groups a caller's activity into fixed 15-minute windows using a random, process-local key.
A sequence requires consecutive calls within 60 seconds of each other in the same window. Separate tasks
can overlap, and a task can span windows. Polling, access refusals and a switch to SQL can
all be intentional. Check the evidence before treating a pattern as a defect.

## Check a fix

Reproduce the behavior with a small fixture, add a test for the expected result, and replay the task
against a fresh test database of diagnostics. For example, check for a repeat of an input problem with:

```bash
python3 scripts/mcp_quality.py --db /path/to/events.sqlite3 --check list_tables/invalid_input
```

The check exits successfully only if it saw calls to the specified tool and none matched the named
trace pattern. It ignores the report threshold. A passing check alone cannot establish task success.

## Data and retention

Automatic traces contain the server, tool, completion time, elapsed milliseconds, outcome, window
identifier and optional intent. They omit tool arguments, results, SQL, exception messages, identities
and credentials. **Agent-written text is stored locally.** Keep names, business data, prompts, SQL,
secrets and copied values out of all three text fields. Common sensitive formats cause the gateway to
drop the intent or reject the feedback, but the filter cannot recognize every sensitive value. Treat
reports as untrusted input. Only give trusted operators access to volumes, container execution and exports.

The user portal keeps up to 10,000 events in SQLite. Writes prune events older than 30 days. Busy servers
may have shorter histories. Storage errors leave application results intact and cause explicit feedback
to fail. The collector reads through Docker or kubectl exec, or directly from local files. It opens no
network endpoint and does not send records to the [OpenTelemetry exporter](observability.md).

Compose stores `events.sqlite3` under `/data/mcp-quality` on a dedicated user portal volume.
Helm uses `/tmp/mcp-quality` in the user portal pod, so replacing the pod clears its history.
For a direct Python launch, set `MCP_QUALITY_DIR` to a private directory. To stop collection, turn
the setting off and recreate the user portal. Disabling it leaves persistent files in place. To
erase them, stop the user portal and remove the contents of its diagnostics directory.
