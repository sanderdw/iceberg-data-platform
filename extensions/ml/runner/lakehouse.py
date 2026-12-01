"""What a training run leaves in the team's database, namespace `ml`, written as the team's service account.

| Table | One row per |
| --- | --- |
| `ml.runs` | training run: plan version, source table and snapshot, verdict, who approved |
| `ml.metrics` | metric per run, candidate and data part (cv, train, test) |
| `ml.findings` | finding per run |
| `ml.feature_importance` | table column per model |
| `ml.models` | model: the model file as a binary column, with its plan, threshold and verdict |

All are append-only. Next to them the run publishes the semantic model `ml.ml_results`, so people ask
Conversational BI about their models like about any other data.
"""

import json
import urllib.error
import urllib.request
from datetime import UTC, datetime
from urllib.parse import quote

import pyarrow as pa

from runner.iceberg_io import commit_with_retry

NAMESPACE = "ml"
MODEL = "ml_results"
SPEC_VERSION = "0.3.0.dev0"
PREFIX = "iceberg-data-platform."
UTC_TS = pa.timestamp("us", tz="UTC")

RUNS = pa.schema([
    ("run_id", pa.string()), ("model_id", pa.string()), ("plan_id", pa.string()), ("plan_name", pa.string()),
    ("plan_version", pa.int32()), ("team", pa.string()), ("environment", pa.string()), ("problem", pa.string()),
    ("target", pa.string()), ("source_database", pa.string()), ("source_table", pa.string()),
    ("source_snapshot", pa.string()), ("rows_in_source", pa.int64()), ("rows_used", pa.int64()),
    ("sampled", pa.bool_()), ("train_rows", pa.int64()), ("test_rows", pa.int64()), ("split", pa.string()),
    ("metric", pa.string()), ("chosen", pa.string()), ("test_score", pa.float64()), ("baseline_score", pa.float64()),
    ("skill", pa.float64()), ("verdict", pa.string()), ("approved_by", pa.string()), ("triggered_by", pa.string()),
    ("started_at", UTC_TS), ("finished_at", UTC_TS), ("plan", pa.string()), ("extension_version", pa.string()),
    ("test_low", pa.float64()), ("test_high", pa.float64()), ("current_practice_score", pa.float64()),
])
METRICS = pa.schema([
    ("run_id", pa.string()), ("model_id", pa.string()), ("candidate", pa.string()), ("part", pa.string()),
    ("metric", pa.string()), ("value", pa.float64()), ("std", pa.float64()), ("finished_at", UTC_TS),
    ("low", pa.float64()), ("high", pa.float64()),
])
FINDINGS = pa.schema([
    ("run_id", pa.string()), ("finding_id", pa.string()), ("stage", pa.string()), ("code", pa.string()),
    ("severity", pa.string()), ("column_name", pa.string()), ("evidence", pa.string()), ("suggestion", pa.string()),
    ("finished_at", UTC_TS), ("reading", pa.string()),
])
IMPORTANCE = pa.schema([
    ("run_id", pa.string()), ("model_id", pa.string()), ("column_name", pa.string()), ("importance", pa.float64()),
    ("rank", pa.int32()),
])
MODELS = pa.schema([
    ("model_id", pa.string()), ("run_id", pa.string()), ("plan_id", pa.string()), ("plan_version", pa.int32()),
    ("name", pa.string()), ("problem", pa.string()), ("target", pa.string()), ("candidate", pa.string()),
    ("format", pa.string()), ("file", pa.binary()), ("threshold", pa.float64()), ("verdict", pa.string()),
    ("created_at", UTC_TS),
])
COMMENTS = {
    "runs": "Training runs of the Machine Learning extension: one row per run, with its verdict. test_low and "
            "test_high are the range the test score would likely land in with other test rows of the same kind.",
    "metrics": "Model metrics of the Machine Learning extension: per run, candidate (baseline, linear, xgboost) and "
               "data part (cv: cross-validation on the training part, train, test: the held-out part, used once). "
               "low and high are the likely range of the chosen model's test score.",
    "findings": "What the Machine Learning extension's code found in a run: a stable code, a severity, the "
                "evidence as JSON and its reading in plain words.",
    "feature_importance": "How much each table column matters to a model, as shares that add up to 1.",
    "models": "Models of the Machine Learning extension. `file` is the model as JSON data (XGBoost's own format or "
              "linear coefficients, with the preprocessing); loading it never runs code.",
}
SCHEMAS = {"runs": RUNS, "metrics": METRICS, "findings": FINDINGS, "feature_importance": IMPORTANCE,
           "models": MODELS}


def properties(job, now):
    return {PREFIX + "producer": "ml", PREFIX + "producer.version": f"ml {job['extensionVersion']}",
            PREFIX + "producer.run-id": job["runId"], PREFIX + "producer.run-at": now,
            PREFIX + "producer.url": job["url"]}


def append(catalog, name, rows, job, now):
    schema = SCHEMAS[name]
    table = catalog.create_table_if_not_exists((NAMESPACE, name), schema=schema)
    with table.update_schema() as update:
        update.union_by_name(schema)
    table = catalog.load_table((NAMESPACE, name))
    table.append(pa.Table.from_pylist(rows, schema=schema))

    def stamp(loaded):
        with loaded.transaction() as transaction:
            transaction.set_properties({"comment": COMMENTS[name], **properties(job, now)})

    commit_with_retry(lambda: catalog.load_table((NAMESPACE, name)), stamp)


def field(name, description=""):
    return {"name": name, **({"description": description} if description else {}), "expression": {"sql": name}}


def semantic_model():
    """An Apache Ossie 0.3.0.dev0 document over ml.runs, ml.metrics and ml.findings."""
    return {
        "version": SPEC_VERSION,
        "name": "Machine learning results",
        "description": "The team's models: one row in RUN per training run, with its test score and verdict, the "
                       "metrics per candidate in METRIC and what the code found in FINDING.",
        "ai_context": {"instructions": (
            "Grain: RUN has one row per training run; METRIC one row per run, candidate, data part and metric; "
            "FINDING one row per finding.\n"
            "Verdict: usable, weak, suspicious (too good to be true, usually leakage), not_better_than_baseline "
            "(not shown to be better than always guessing) or not_better_than_current_practice (not shown to be "
            "better than what the team does today).\n"
            "Scores: test_score is the chosen model's score on the held-out test part, in the run's metric; "
            "compare it with baseline_score, never across metrics. With other test rows it would likely land "
            "between test_low and test_high. skill is 0 for no better than the baseline and 1 for perfect.\n"
            "Owner: the Machine Learning extension writes these tables after every training run.")},
        "datasets": [
            {"name": "RUN", "source": f"{NAMESPACE}.runs", "primary_key": ["run_id"], "description": COMMENTS["runs"],
             "fields": [field("run_id"), field("model_id"), field("plan_name", "The plan's name."),
                        field("plan_version"), field("environment"), field("problem"), field("target"),
                        field("source_table"), field("rows_used"), field("metric", "The metric the plan judges by."),
                        field("chosen", "The candidate the rule chose."), field("test_score"),
                        field("test_low", "The low end of the range the test score would likely land in with "
                                          "other test rows."),
                        field("test_high", "The high end of that range."),
                        field("baseline_score"),
                        field("current_practice_score", "What the team does today, scored on the same test rows; "
                                                        "empty when the plan names no such column."),
                        field("skill"), field("verdict"), field("approved_by"),
                        field("finished_at", "When the run finished (UTC).")]},
            {"name": "METRIC", "source": f"{NAMESPACE}.metrics", "primary_key": ["run_id", "candidate", "part",
                                                                                  "metric"],
             "description": COMMENTS["metrics"],
             "fields": [field("run_id"), field("candidate"), field("part"), field("metric"), field("value"),
                        field("std")]},
            {"name": "FINDING", "source": f"{NAMESPACE}.findings", "primary_key": ["run_id", "finding_id"],
             "description": COMMENTS["findings"],
             "fields": [field("run_id"), field("finding_id"), field("stage"), field("code"), field("severity"),
                        field("column_name"), field("reading", "What was found and what follows, in plain words.")]},
        ],
        "relationships": [
            {"name": "metric_run", "from": "METRIC", "to": "RUN", "from_columns": ["run_id"], "to_columns": ["run_id"]},
            {"name": "finding_run", "from": "FINDING", "to": "RUN", "from_columns": ["run_id"],
             "to_columns": ["run_id"]},
        ],
        "metrics": [
            {"name": "training_runs", "description": "Training runs.", "expression": {"sql": "count(*)"},
             "dataset": "RUN"},
            {"name": "usable_share", "description": "Share of training runs with a usable model. Unit: percent.",
             "expression": {"sql": "100.0 * count(*) FILTER (WHERE RUN.verdict = 'usable') / nullif(count(*), 0)"},
             "dataset": "RUN"},
            {"name": "average_skill", "description": "Average skill of the chosen models: 0 is no better than the "
                                                     "baseline, 1 perfect.",
             "expression": {"sql": "avg(RUN.skill)"}, "dataset": "RUN"},
            {"name": "high_findings", "description": "Findings of high severity.",
             "expression": {"sql": "count(*) FILTER (WHERE FINDING.severity = 'high')"}, "dataset": "FINDING"},
        ],
    }


def publish_model(job, warehouse, token):
    """'created', 'updated', 'unchanged', 'off' (semantic models switched off in Polaris) or 'skipped'."""
    if not job.get("catalogUri") or not token:
        return "skipped"
    url = f"{job['catalogUri']}/polaris/v1/{quote(warehouse, safe='')}/namespaces/{NAMESPACE}/semantic-models"
    document = {"version": SPEC_VERSION, "semantic_model": json.dumps(semantic_model())}

    def call(method, target, body=None):
        request = urllib.request.Request(target, method=method, data=json.dumps(body).encode() if body else None,
                                         headers={"Authorization": f"Bearer {token}",
                                                  "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                return response.status, json.loads(response.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, {}

    try:
        status, found = call("GET", f"{url}/{MODEL}")
    except (urllib.error.URLError, OSError):
        return "unreachable"
    if status == 404:
        status, _ = call("POST", url, {"name": MODEL, "document": document})
        return "created" if status < 300 else f"refused ({status})"
    if status == 406:
        return "off"
    if status >= 300:
        return f"refused ({status})"
    if found.get("document", {}).get("semantic_model") == document["semantic_model"]:
        return "unchanged"
    status, _ = call("PUT", f"{url}/{MODEL}", {"document": document, "entity-version": found.get("entity-version")})
    return "updated" if status < 300 else f"refused ({status})"


def write(catalog, job, token, *, run_row, metrics, findings, importance, model_row):
    """Every table of one training run; returns where they went and the semantic model's state."""
    now = datetime.now(UTC)
    stamp = now.isoformat(timespec="seconds")
    catalog.create_namespace_if_not_exists((NAMESPACE,))
    append(catalog, "models", [model_row], job, stamp)
    append(catalog, "runs", [run_row], job, stamp)
    append(catalog, "metrics", [{**m, "finished_at": now} for m in metrics], job, stamp)
    append(catalog, "findings", [{"run_id": job["runId"], "finding_id": f["id"], "stage": f["stage"],
                                  "code": f["code"], "severity": f["severity"], "column_name": f["column"],
                                  "evidence": json.dumps(f["evidence"]),
                                  "suggestion": json.dumps(f["suggestion"]) if f["suggestion"] else None,
                                  "finished_at": now, "reading": f.get("reading") or ""} for f in findings], job,
           stamp)
    if importance:
        append(catalog, "feature_importance", importance, job, stamp)
    return {"namespace": NAMESPACE, "tables": sorted(SCHEMAS), "semanticModel": publish_model(
        job, job["output"]["database"], token)}


def read_model(catalog, model_id):
    """The model file of one model, from ml.models."""
    from pyiceberg.expressions import EqualTo

    table = catalog.load_table((NAMESPACE, "models"))
    found = table.scan(row_filter=EqualTo("model_id", model_id), selected_fields=("file",)).to_arrow()
    if found.num_rows != 1:
        raise LookupError("The model is not in ml.models of this database.")
    return found.column("file")[0].as_py()


def delete_model(catalog, model_id):
    """Remove one model's row from ml.models; its runs, metrics and findings stay as history."""
    from pyiceberg.exceptions import NoSuchTableError
    from pyiceberg.expressions import EqualTo

    try:
        table = catalog.load_table((NAMESPACE, "models"))
    except NoSuchTableError:
        return 0
    before = table.scan(row_filter=EqualTo("model_id", model_id), selected_fields=("model_id",)).to_arrow().num_rows
    if before:
        table.delete(EqualTo("model_id", model_id))
    return before
