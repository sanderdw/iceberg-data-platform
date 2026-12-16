"""Versioned visual worksheet metadata. Execution still uses the normal read-only SQL route."""
from typing import Literal

from pydantic import Field

from server.models import DatabaseId, Input


class Relation(Input):
    database: DatabaseId
    namespace: list[str]
    name: str
    kind: Literal["table", "view"]


class Join(Input):
    table: Relation
    kind: Literal["left", "inner"]
    left: str
    right: str


class Calculation(Input):
    name: str
    left: str
    op: Literal["+", "-", "*", "/", "percent", "hour", "day", "month"]
    right: str | None = None
    constant: str | None = None


class Condition(Input):
    key: str
    op: Literal["eq", "ne", "gt", "ge", "lt", "le", "present", "nil", "contains", "starts"]
    value: str | None = None


class Measure(Input):
    fn: Literal["count", "avg", "max", "min", "sum", "distinct"]
    field: str | None = None


class Ordering(Input):
    key: str
    desc: bool


class VisualQuery(Input):
    version: Literal[1]
    source: Relation
    fields: list[str] = Field(min_length=1)
    join: Join | None = None
    calculation: Calculation | None = None
    filters: list[Condition]
    measures: list[Measure]
    groups: list[str]
    having: list[Condition]
    sort: Ordering | None = None
    limit: int | None = Field(default=None, ge=1, le=100_000)
