"""The fixed preprocessing: one rule per kind of column, fitted on the training part only, kept as plain JSON.

- number, integer: the value with gaps filled by the training median, scaled to mean 0 and standard
  deviation 1, plus a 0/1 column "is missing" when the training part had gaps.
- boolean: 0 or 1; a gap is 0.5, with an "is missing" column.
- string (a category): one 0/1 column per level that occurs at least 5 times in training, at most 20
  levels. Every other value, also one never seen, counts as "other"; a gap is a level of its own.
- date, timestamp: year, month, day of the week, and the hour for timestamps, each scaled like a number.

The LLM never chooses any of this. A fitted `Preprocessing` turns rows into a numeric matrix with
named columns; `origin` maps each matrix column back to the table column it came from, so the
contributions of a prediction add up per table column.
"""

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

from runner.columns import as_float, as_text, kind

MAX_LEVELS = 20
MIN_LEVEL_COUNT = 5
DATE_PARTS = ("year", "month", "weekday")


def date_parts(column):
    column = column.combine_chunks() if isinstance(column, pa.ChunkedArray) else column
    parts = {"year": pc.year(column), "month": pc.month(column), "weekday": pc.day_of_week(column)}
    if kind(column.type) == "timestamp":
        parts["hour"] = pc.hour(column)
    return {name: np.asarray(values.to_numpy(zero_copy_only=False), dtype="float64")
            for name, values in parts.items()}


def scale(values):
    present = values[~np.isnan(values)]
    if not present.size:
        return 0.0, 0.0, 1.0
    median = float(np.median(present))
    mean, std = float(present.mean()), float(present.std())
    return median, mean, std if std > 1e-12 else 1.0


class Preprocessing:
    def __init__(self, steps):
        self.steps = steps

    @classmethod
    def fit(cls, table, columns):
        steps = []
        for name in columns:
            column = table.column(name)
            k = kind(column.type)
            if k in ("number", "integer"):
                values = as_float(column)
                median, mean, std = scale(values)
                steps.append({"column": name, "kind": "number", "median": median, "mean": mean, "std": std,
                              "missing": bool(np.isnan(values).any())})
            elif k == "boolean":
                values = as_float(column)
                steps.append({"column": name, "kind": "boolean", "missing": bool(np.isnan(values).any())})
            elif k == "string":
                values = as_text(column)
                present = [str(v) for v in values if v is not None]
                levels, counts = np.unique(np.array(present, dtype=object), return_counts=True) if present \
                    else (np.array([]), np.array([]))
                order = [i for i in np.argsort(-counts, kind="stable") if counts[i] >= MIN_LEVEL_COUNT][:MAX_LEVELS]
                kept = {str(levels[i]) for i in order}
                other = sum(1 for v in present if v not in kept) / len(present) if present else 0.0
                steps.append({"column": name, "kind": "category", "levels": [str(levels[i]) for i in order],
                              "otherShare": other, "missing": len(present) < len(values)})
            elif k in ("date", "timestamp"):
                parts = date_parts(column)
                steps.append({"column": name, "kind": k, "parts": {
                    part: dict(zip(("median", "mean", "std"), scale(values), strict=True))
                    for part, values in parts.items()},
                    "missing": bool(np.isnan(next(iter(parts.values()))).any())})
        return cls(steps)

    def to_json(self):
        return {"version": 1, "steps": self.steps}

    @classmethod
    def from_json(cls, document):
        if document.get("version") != 1:
            raise ValueError("Unknown preprocessing version.")
        for step in document["steps"]:
            if step["kind"] not in ("number", "boolean", "category", "date", "timestamp"):
                raise ValueError("Unknown preprocessing step.")
        return cls(document["steps"])

    def layout(self):
        """(matrix column name, table column) for every column of the matrix, in order."""
        found = []
        for step in self.steps:
            column = step["column"]
            if step["kind"] in ("number", "boolean"):
                found.append((column, column))
            elif step["kind"] == "category":
                found += [(f"{column}={level}", column) for level in step["levels"]] + [(f"{column}=(other)", column)]
                if step["missing"]:
                    found.append((f"{column}=(missing)", column))
                continue
            else:
                found += [(f"{column}.{part}", column) for part in step["parts"]]
            if step["missing"]:
                found.append((f"{column} is missing", column))
        return found

    @property
    def names(self):
        return [name for name, _ in self.layout()]

    @property
    def origin(self):
        """The table column each matrix column comes from."""
        return [column for _, column in self.layout()]

    def columns(self):
        return [step["column"] for step in self.steps]

    def transform(self, table):
        """The numeric matrix of `table`; a column the table lacks counts as missing everywhere."""
        n = table.num_rows
        blocks = []
        present_columns = set(table.column_names)
        for step in self.steps:
            name = step["column"]
            column = table.column(name) if name in present_columns else pa.nulls(n)
            if step["kind"] == "number":
                values = as_float(column) if name in present_columns else np.full(n, np.nan)
                gaps = np.isnan(values)
                values = (np.where(gaps, step["median"], values) - step["mean"]) / step["std"]
                blocks.append(values[:, None])
                if step["missing"]:
                    blocks.append(gaps.astype(float)[:, None])
            elif step["kind"] == "boolean":
                values = as_float(column) if name in present_columns else np.full(n, np.nan)
                gaps = np.isnan(values)
                blocks.append(np.where(gaps, 0.5, values)[:, None])
                if step["missing"]:
                    blocks.append(gaps.astype(float)[:, None])
            elif step["kind"] == "category":
                levels = len(step["levels"])
                width = levels + 1 + int(step["missing"])
                if name in present_columns:
                    column = column.combine_chunks() if isinstance(column, pa.ChunkedArray) else column
                    column = pc.cast(column, pa.string())
                    found = pc.index_in(column, value_set=pa.array(step["levels"], pa.string()))
                    position = np.asarray(pc.fill_null(found, levels).to_numpy(zero_copy_only=False), dtype="int64")
                    gaps = column.is_null().to_numpy(zero_copy_only=False)
                else:
                    position, gaps = np.full(n, levels, dtype="int64"), np.ones(n, dtype=bool)
                if step["missing"]:
                    position = np.where(gaps, width - 1, position)
                block = np.zeros((n, width))
                block[np.arange(n), position] = 1
                blocks.append(block)
            else:
                parts = date_parts(column) if name in present_columns else {
                    p: np.full(n, np.nan) for p in step["parts"]}
                gaps = None
                for part, fitted in step["parts"].items():
                    values = parts.get(part, np.full(n, np.nan))
                    gaps = np.isnan(values) if gaps is None else gaps
                    blocks.append(((np.where(np.isnan(values), fitted["median"], values) - fitted["mean"])
                                   / fitted["std"])[:, None])
                if step["missing"]:
                    blocks.append(gaps.astype(float)[:, None])
        return np.hstack(blocks) if blocks else np.zeros((n, 0))

    def unseen(self, table):
        """Per category column: the share of values outside the levels the model knows, now and in training."""
        found = {}
        for step in self.steps:
            if step["kind"] != "category" or step["column"] not in table.column_names:
                continue
            values = [v for v in as_text(table.column(step["column"])) if v is not None]
            if values:
                known = set(step["levels"])
                found[step["column"]] = {"share": sum(1 for v in values if str(v) not in known) / len(values),
                                         "trainingShare": step.get("otherShare", 0.0)}
        return found
