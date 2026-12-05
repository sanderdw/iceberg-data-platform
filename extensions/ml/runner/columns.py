"""What kind of values a column holds, from its Arrow type and its values. Shared by profiling and training."""

import re

import numpy as np
import pyarrow as pa
import pyarrow.compute as pc

ID_NAME = re.compile(r"(^|_)(id|uuid|guid|key|nr|number|no|code|ref|reference)$", re.IGNORECASE)
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")


def kind(arrow_type):
    """number, integer, boolean, string, date, timestamp or unsupported."""
    if pa.types.is_boolean(arrow_type):
        return "boolean"
    if pa.types.is_integer(arrow_type):
        return "integer"
    if pa.types.is_floating(arrow_type) or pa.types.is_decimal(arrow_type):
        return "number"
    if pa.types.is_string(arrow_type) or pa.types.is_large_string(arrow_type):
        return "string"
    if pa.types.is_date(arrow_type):
        return "date"
    if pa.types.is_timestamp(arrow_type):
        return "timestamp"
    return "unsupported"


def as_float(column):
    """A numeric, boolean or temporal column as float64 with NaN for missing; dates as days since 1970."""
    column = column.combine_chunks() if isinstance(column, pa.ChunkedArray) else column
    k = kind(column.type)
    if k in ("date", "timestamp"):
        if k == "date":
            column, per_day = pc.cast(column, pa.date32()), 1.0
        else:
            per_day = 86400.0 * {"s": 1, "ms": 1e3, "us": 1e6, "ns": 1e9}[column.type.unit]
        raw = pc.cast(column, pa.int32() if k == "date" else pa.int64())
        values = raw.to_numpy(zero_copy_only=False).astype("float64") / per_day
        mask = column.is_null().to_numpy(zero_copy_only=False)
        values[mask] = np.nan
        return values
    if k == "boolean":
        column = pc.cast(column, pa.int8())
    if k == "number" and pa.types.is_decimal(column.type):
        column = pc.cast(column, pa.float64())
    values = column.to_numpy(zero_copy_only=False)
    return np.asarray(values, dtype="float64")


def as_text(column):
    """A string column as a numpy object array with None for missing."""
    column = column.combine_chunks() if isinstance(column, pa.ChunkedArray) else column
    return np.array(column.to_pylist(), dtype=object)


def looks_like_email(values):
    present = [v for v in values[:500] if v is not None]
    return bool(present) and sum(1 for v in present if EMAIL.match(str(v))) >= 0.8 * len(present)


def looks_like_text(values):
    present = [str(v) for v in values[:2000] if v is not None]
    if not present:
        return False
    mean_length = sum(len(v) for v in present) / len(present)
    spaced = sum(1 for v in present if " " in v.strip()) / len(present)
    return mean_length > 30 and spaced >= 0.5
