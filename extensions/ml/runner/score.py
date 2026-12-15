"""A scoring run: a model's predictions for every row of a table, in an Iceberg table the person names.

The model file comes from `ml.models` in the model's database and is read as JSON only. The scored
table is read in pieces and the predictions are written piece by piece in one transaction, so a
table of any size fits in memory and a failed run changes nothing. Each prediction carries the three
table columns that pushed it most, and how much.

The scored table is compared with what the model learned from: columns it lacks (COLUMN_MISSING),
category values it never saw (UNSEEN_CATEGORY) and numbers that moved (DISTRIBUTION_SHIFTED).
"""

import json
from datetime import UTC, datetime

import numpy as np
import pyarrow as pa

from runner import lakehouse, models
from runner.findings import Findings
from runner.iceberg_io import commit_with_retry
from runner.source import SourceError, quoted

PIECE = 100_000
REASONS = 3
SHIFT = 0.5
UNSEEN = 0.05
MAX_PREVIEW_POINTS = 400
PREFIX = "iceberg-data-platform."


class ScoreError(SourceError):
    pass


def pieces(catalog, job, token):
    """The scored source as record batches of at most PIECE rows, with its snapshot."""
    from pyiceberg.exceptions import NoSuchTableError

    source = job["source"]
    identifier = (*source["namespace"], source["table"])
    try:
        table = catalog.load_table(identifier)
    except NoSuchTableError:
        return view_pieces(catalog, job, token, identifier)
    snapshot = table.current_snapshot()
    if snapshot is None:
        return iter(()), None, table.schema().as_arrow()
    reader = table.scan(snapshot_id=snapshot.snapshot_id).to_arrow_batch_reader()
    return reader, str(snapshot.snapshot_id), reader.schema


def view_pieces(catalog, job, token, identifier):
    import duckdb

    from runner import source as sources

    connection = duckdb.connect(config={"threads": 2, "memory_limit": "1GB"})
    connection.execute("LOAD httpfs; LOAD iceberg; SET TimeZone = 'UTC'")
    connection.execute(f"CREATE SECRET polaris (TYPE iceberg, TOKEN {quoted(token)})")
    connection.execute(f"ATTACH {quoted(job['source']['database'])} AS lakehouse (TYPE iceberg, "
                       f"URI {quoted(job['catalogUri'])}, SECRET polaris, ACCESS_DELEGATION_MODE 'none', "
                       "SUPPORT_NESTED_NAMESPACES true, READ_ONLY)")
    sql, default, version, _ = sources.view_definition(catalog, identifier)
    for i, (schema, name) in enumerate(sources.view_tables(connection, sql)):
        parts = tuple(schema.split(".")) if schema else tuple(default)
        table = catalog.load_table((*parts, name))
        sources.storage_secret(connection, f"t{i}", table.io.properties, table.metadata.location.rstrip("/") + "/",
                               job["storageEndpoint"])
    name = "lakehouse." + sources.ident(".".join(identifier[:-1]), identifier[-1])
    reader = connection.execute(f"SELECT * FROM {name}").fetch_record_batch(PIECE)
    return reader, version, reader.schema


def by_column(values, origin, columns):
    """Matrix-column contributions summed per table column (n × columns)."""
    index = {c: i for i, c in enumerate(columns)}
    totals = np.zeros((values.shape[0], len(columns)))
    for j, column in enumerate(origin):
        totals[:, index[column]] += values[:, j]
    return totals


def schema_for(bundle, source_schema, keys):
    prediction = pa.string() if bundle["problem"] == "classification" else pa.float64()
    fields = [pa.field("prediction", prediction), pa.field("probability", pa.float64())]
    for i in range(1, REASONS + 1):
        fields += [pa.field(f"reason_{i}", pa.string()), pa.field(f"reason_{i}_effect", pa.float64())]
    fields += [pa.field("model_id", pa.string()), pa.field("scored_at", pa.timestamp("us", tz="UTC"))]
    # Keep generated names stable and leave room for keys already named source_<name>.
    used = {field.name.casefold() for field in fields}
    original = {key.casefold() for key in keys}
    carried = []
    for key in keys:
        name = key
        while name.casefold() in used or (name != key and name.casefold() in original):
            name = "source_" + name
        used.add(name.casefold())
        carried.append(source_schema.field(key).with_name(name))
    return pa.schema([*carried, *fields])


def predict_piece(bundle, preprocessing, batch, keys, schema, threshold, now, booster):
    table = pa.Table.from_batches([batch]) if isinstance(batch, pa.RecordBatch) else batch
    X = preprocessing.transform(table)
    problem, classes, candidate = bundle["problem"], bundle["classes"], bundle["candidate"]
    predicted = models.predict(candidate, bundle["fitted"], X, problem, classes, booster)
    if problem == "classification":
        if len(classes) == 2:
            probability = predicted[:, 1]
            chosen = (probability >= threshold).astype(int)
        else:
            chosen = predicted.argmax(axis=1)
            probability = predicted[np.arange(len(chosen)), chosen]
        labels = np.array(classes, dtype=object)[chosen]
    else:
        chosen, probability, labels = None, np.full(len(predicted), np.nan), predicted
    columns = preprocessing.columns()
    effects = by_column(models.contributions(candidate, bundle["fitted"], X, problem, classes, chosen, booster),
                        preprocessing.origin, columns)
    top = np.argsort(-np.abs(effects), axis=1)[:, :REASONS]
    out = {schema.field(i).name: table.column(key) for i, key in enumerate(keys)}
    out["prediction"] = pa.array(labels.tolist() if problem == "classification" else labels.astype(float),
                                 schema.field("prediction").type)
    out["probability"] = pa.array(np.where(np.isnan(probability), None, probability).tolist(), pa.float64())
    names = np.array(columns, dtype=object)
    for i in range(REASONS):
        if i < len(columns):
            out[f"reason_{i + 1}"] = pa.array(names[top[:, i]].tolist(), pa.string())
            out[f"reason_{i + 1}_effect"] = pa.array(effects[np.arange(len(top)), top[:, i]].round(4), pa.float64())
        else:
            out[f"reason_{i + 1}"] = pa.nulls(table.num_rows, pa.string())
            out[f"reason_{i + 1}_effect"] = pa.nulls(table.num_rows, pa.float64())
    out["model_id"] = pa.array([bundle["model"]] * table.num_rows, pa.string())
    out["scored_at"] = pa.array([now] * table.num_rows, pa.timestamp("us", tz="UTC"))
    return pa.table(out, schema=schema), table


class Drift:
    """Running means of the numeric inputs and unseen category values, compared with training at the end."""

    def __init__(self, preprocessing):
        self.preprocessing = preprocessing
        self.sums, self.counts, self.unseen, self.rows = {}, {}, {}, 0

    def add(self, table):
        from runner.columns import as_float

        self.rows += table.num_rows
        for step in self.preprocessing.steps:
            name = step["column"]
            if name not in table.column_names:
                continue
            if step["kind"] == "number":
                values = as_float(table.column(name))
                present = values[~np.isnan(values)]
                self.sums[name] = self.sums.get(name, 0.0) + float(present.sum())
                self.counts[name] = self.counts.get(name, 0) + int(present.size)
        for name, found in self.preprocessing.unseen(table).items():
            seen = self.unseen.setdefault(name, {"outside": 0.0, "rows": 0, "trainingShare": found["trainingShare"]})
            present = table.num_rows - table.column(name).null_count
            seen["outside"] += found["share"] * present
            seen["rows"] += present

    def findings(self, findings, importance):
        ranked = [i["column"] for i in importance][:5] or [s["column"] for s in self.preprocessing.steps]
        for step in self.preprocessing.steps:
            name = step["column"]
            if step["kind"] == "number" and self.counts.get(name) and name in ranked:
                mean = self.sums[name] / self.counts[name]
                moved = abs(mean - step["mean"]) / (step["std"] or 1.0)
                if moved > SHIFT:
                    findings.add("DISTRIBUTION_SHIFTED", column=name, evidence={
                        "trainingMean": step["mean"], "scoredMean": mean, "standardDeviations": moved},
                        suggestion={"action": "retrain"})
        for name, seen in self.unseen.items():
            share = seen["outside"] / seen["rows"] if seen["rows"] else 0.0
            if share - seen["trainingShare"] > UNSEEN:
                findings.add("UNSEEN_CATEGORY", column=name, evidence={"share": share,
                                                                       "trainingShare": seen["trainingShare"]},
                             suggestion={"action": "retrain"})


class ScorePreview:
    """Bounded series and distributions of scored predictions for human inspection."""

    def __init__(self, bundle, source_schema, keys, time_column=None, target_column=None, residual_quantiles=None):
        self.problem = bundle["problem"]
        self.classes = bundle.get("classes") or []
        self.target = target_column or bundle.get("target")
        self.has_target_col = bool(self.target and self.target in source_schema.names)
        self.quantiles = residual_quantiles if isinstance(residual_quantiles, dict) else None
        self.x_col = None
        self.is_time = False
        if time_column and time_column in source_schema.names:
            self.x_col, self.is_time = time_column, True
        else:
            for col in keys:
                if col in source_schema.names:
                    t = source_schema.field(col).type
                    if pa.types.is_timestamp(t) or pa.types.is_date(t):
                        self.x_col, self.is_time = col, True
                        break
            if self.x_col is None and keys:
                self.x_col = keys[0]
        self.rows = 0
        self.samples = []  # tuples of (sort_key, point_dict)
        self.reason_counts = {}
        self.class_counts = {}
        self.pred_values = []
        self.prob_values = []

    @staticmethod
    def _fmt(value):
        if value is None:
            return ""
        return value.isoformat() if hasattr(value, "isoformat") else str(value)

    def add(self, predicted_table, original_table):
        n = predicted_table.num_rows
        if n == 0:
            return
        preds = predicted_table.column("prediction").to_pylist()
        probs = predicted_table.column("probability").to_pylist()
        r1 = predicted_table.column("reason_1").to_pylist()
        for name in r1:
            if name is not None:
                self.reason_counts[name] = self.reason_counts.get(name, 0) + 1
        x_vals = (original_table.column(self.x_col).to_pylist()
                  if self.x_col and self.x_col in original_table.column_names else None)
        actual_vals = None
        if self.has_target_col and self.target in original_table.column_names:
            actual_vals = original_table.column(self.target).to_pylist()
        q10 = self.quantiles.get("q10") if self.quantiles else None
        q90 = self.quantiles.get("q90") if self.quantiles else None
        if self.problem == "classification":
            for p, pr in zip(preds, probs, strict=False):
                if p is not None:
                    self.class_counts[str(p)] = self.class_counts.get(str(p), 0) + 1
                if pr is not None and np.isfinite(pr):
                    self.prob_values.append(float(pr))
        else:
            for p in preds:
                if p is not None and np.isfinite(p):
                    self.pred_values.append(float(p))
        # Keep bounded evenly spaced points across batches (cap internal buffer at 2000 before final downsample).
        stride = max(1, n // max(1, MAX_PREVIEW_POINTS))
        for i in range(0, n, stride):
            row_num = self.rows + i
            x_raw = x_vals[i] if x_vals is not None else None
            x_text = self._fmt(x_raw) if x_raw is not None else f"Row {row_num + 1}"
            point = {"x": x_text}
            if self.problem == "regression":
                p = preds[i]
                if p is None or not np.isfinite(p):
                    continue
                pf = float(p)
                point["predicted"] = round(pf, 6)
                if q10 is not None and q90 is not None:
                    point["low"] = round(pf + float(q10), 6)
                    point["high"] = round(pf + float(q90), 6)
                if actual_vals is not None and actual_vals[i] is not None:
                    try:
                        af = float(actual_vals[i])
                        if np.isfinite(af):
                            point["actual"] = round(af, 6)
                    except (TypeError, ValueError):
                        pass
            else:
                point["predicted"] = str(preds[i]) if preds[i] is not None else ""
                if probs[i] is not None and np.isfinite(probs[i]):
                    point["probability"] = round(float(probs[i]), 4)
                if actual_vals is not None and actual_vals[i] is not None:
                    point["actual"] = str(actual_vals[i])
            if r1[i] is not None:
                point["topDriver"] = r1[i]
            self.samples.append((x_text if self.is_time else row_num, point))
        if len(self.samples) > MAX_PREVIEW_POINTS * 4:
            idx = np.unique(np.round(np.linspace(0, len(self.samples) - 1, MAX_PREVIEW_POINTS * 2)).astype(int))
            self.samples = [self.samples[int(j)] for j in idx]
        self.rows += n

    def build(self):
        ordered = sorted(self.samples, key=lambda item: item[0]) if self.is_time else self.samples
        if len(ordered) > MAX_PREVIEW_POINTS:
            idx = np.unique(np.round(np.linspace(0, len(ordered) - 1, MAX_PREVIEW_POINTS)).astype(int))
            ordered = [ordered[int(j)] for j in idx]
        series = [pt for _, pt in ordered]
        top_drivers = [{"column": c, "count": cnt, "share": round(cnt / self.rows, 4) if self.rows else 0.0}
                       for c, cnt in sorted(self.reason_counts.items(), key=lambda kv: -kv[1])[:8]]
        out = {
            "kind": self.problem,
            "xLabel": self.x_col or "Scored row",
            "isTime": self.is_time,
            "yLabel": self.target or "prediction",
            "totalPoints": self.rows,
            "hasActual": any("actual" in pt for pt in series),
            "hasBand": any("low" in pt and "high" in pt for pt in series),
            "series": series,
            "topDrivers": top_drivers,
        }
        if self.problem == "regression" and self.pred_values:
            arr = np.asarray(self.pred_values, dtype=float)
            counts, edges = np.histogram(arr, bins=min(12, max(1, len(np.unique(arr)))))
            out["predictionHistogram"] = [
                {"from": round(float(edges[i]), 6), "to": round(float(edges[i + 1]), 6), "count": int(counts[i])}
                for i in range(len(counts))
            ]
            out["stats"] = {
                "min": round(float(np.min(arr)), 6), "mean": round(float(np.mean(arr)), 6),
                "median": round(float(np.median(arr)), 6), "max": round(float(np.max(arr)), 6),
            }
            if out["hasBand"]:
                out["bandLabel"] = "10%–90% prediction band"
        elif self.problem == "classification":
            out["classCounts"] = [{"class": k, "count": v, "share": round(v / self.rows, 4) if self.rows else 0.0}
                                  for k, v in sorted(self.class_counts.items(), key=lambda kv: -kv[1])]
            if self.prob_values:
                arr = np.asarray(self.prob_values, dtype=float)
                edges = np.linspace(0.0, 1.0, 11)
                out["probabilityHistogram"] = [
                    {"from": round(float(edges[i]), 2), "to": round(float(edges[i + 1]), 2),
                     "label": f"{int(edges[i] * 100)}–{int(edges[i + 1] * 100)}%",
                     "count": int((
                         (arr >= edges[i]) & (arr <= edges[i + 1] if i == len(edges) - 2 else arr < edges[i + 1])
                     ).sum())}
                    for i in range(len(edges) - 1)
                ]
        return out


def score(job, token, catalogs, log):
    findings = Findings(job["runId"])
    model = job["model"]
    log(f"Reading model {model['id']} from ml.models")
    try:
        data = lakehouse.read_model(catalogs(model["database"]), model["id"])
    except LookupError as exc:
        raise ScoreError(str(exc), "model_missing") from None
    bundle, preprocessing = models.load(data)
    booster = models.booster_of(bundle["fitted"]) if bundle["candidate"] == "xgboost" else None
    threshold = model.get("threshold") if model.get("threshold") is not None else (bundle.get("threshold") or 0.5)
    reader, snapshot, source_schema = pieces(catalogs(job["source"]["database"]), job, token)
    # A time-split model's predictions keep their moment, so each one can be joined back to its day.
    keys = list(dict.fromkeys([*(job.get("keys") or []), *([job["timeColumn"]] if job.get("timeColumn") else [])]))
    keys = [k for k in keys if k in source_schema.names]
    missing = [c for c in preprocessing.columns() if c not in source_schema.names]
    for column in missing:
        findings.add("COLUMN_MISSING", column=column, evidence={"columns": len(preprocessing.columns())},
                     suggestion={"action": "add_column", "column": column})
    if missing and len(missing) * 2 > len(preprocessing.columns()):
        raise ScoreError(f"The table lacks {len(missing)} of the model's {len(preprocessing.columns())} columns "
                         f"({', '.join(missing[:5])}). Score a table with the columns it was trained on.",
                         "columns_missing")
    schema = schema_for(bundle, source_schema, keys)
    output = job["output"]
    catalog = catalogs(output["database"])
    catalog.create_namespace_if_not_exists(tuple(output["namespace"]))
    identifier = (*output["namespace"], output["table"])
    target = catalog.create_table_if_not_exists(identifier, schema=schema)
    if target.properties.get(PREFIX + "producer") not in (None, "ml") or (
            target.current_snapshot() is not None and target.properties.get(PREFIX + "producer") != "ml"):
        raise ScoreError("That table exists and was not written by Machine Learning. Choose another name.",
                         "output_taken")
    with target.update_schema() as update:
        update.union_by_name(schema)
    target = catalog.load_table(identifier)
    now = datetime.now(UTC)
    drift = Drift(preprocessing)
    preview = ScorePreview(
        bundle, source_schema, keys, time_column=job.get("timeColumn"),
        target_column=model.get("target"), residual_quantiles=model.get("residualQuantiles"))
    rows, first, buffered = 0, True, []
    empty = target.current_snapshot() is None

    def flush(transaction, parts):
        nonlocal first, rows
        table = pa.concat_tables(parts)
        predicted, original = predict_piece(bundle, preprocessing, table, keys, schema, threshold, now, booster)
        drift.add(original)
        preview.add(predicted, original)
        if first and not empty:
            transaction.overwrite(predicted)
            first = False
        elif first:
            transaction.append(predicted)
            first = False
        else:
            transaction.append(predicted)
        rows += predicted.num_rows
        log(f"Scored {rows:,} rows")

    with target.transaction() as transaction:
        size = 0
        for batch in reader:
            buffered.append(pa.Table.from_batches([batch]))
            size += batch.num_rows
            if size >= PIECE:
                flush(transaction, buffered)
                buffered, size = [], 0
        if buffered:
            flush(transaction, buffered)
        if first and not empty:  # an empty source: the predictions table is emptied too
            transaction.overwrite(schema.empty_table())
    importance = job.get("importance") or []
    drift.findings(findings, importance)
    verdict, accepted = model.get("verdict"), model.get("accepted")
    status = "pass" if verdict == "usable" else "warn"
    summary_text = (f"{rows:,} rows scored by a {verdict} model" if verdict == "usable" else
                    f"{rows:,} rows scored by a {verdict.replace('_', ' ')} model, used anyway by {accepted}")[:200]
    stamp = now.isoformat(timespec="seconds")
    inputs = [{"database": job["source"]["database"], "namespace": job["source"]["namespace"],
               "name": job["source"]["table"]}]
    if job.get("trainingTable"):
        inputs.append(job["trainingTable"])
    values = {
        "comment": f"Predictions of model {model['name']} ({model['id']}) for "
                   f"{'.'.join(job['source']['namespace'])}.{job['source']['table']}, by the Machine Learning "
                   "extension. reason_1 to reason_3 name the columns that pushed each prediction most.",
        PREFIX + "producer": "ml", PREFIX + "producer.version": f"ml {job['extensionVersion']}",
        PREFIX + "producer.url": job["url"], PREFIX + "producer.run-id": job["runId"],
        PREFIX + "producer.run-at": stamp, PREFIX + "producer.node": model["id"],
        PREFIX + "lineage.inputs": json.dumps(inputs), PREFIX + "quality.status": status,
        PREFIX + "quality.summary": summary_text, PREFIX + "quality.checked-at": stamp,
    }
    if snapshot:
        values[PREFIX + "producer.source-revision"] = snapshot

    def stamp_properties(loaded):
        with loaded.transaction() as transaction:
            transaction.set_properties(values)

    commit_with_retry(lambda: catalog.load_table(identifier), stamp_properties)
    log(f"Done: {rows:,} predictions in {'.'.join(identifier)}")
    return {"summary": {"rows": rows, "output": ".".join(identifier), "threshold": threshold, "verdict": verdict,
                        "findings": len(findings.items)},
            "findings": findings.read(),
            "inspection": preview.build()}
