"""SQL parsing, statement splitting, read/write classification and Iceberg View DDL helpers."""

from dataclasses import dataclass

import sqlglot
from sqlglot import exp
from sqlglot.errors import ParseError
from sqlglot.tokens import TokenType

# Statements guaranteed not to mutate catalog state in DuckDB.
READ_ONLY_TYPES = (
    exp.Select,
    exp.Union,
    exp.Subquery,
    exp.Describe,
    exp.Show,
    exp.Use,
    exp.Values,
    exp.Table,
    exp.Summarize,
    exp.Pivot,
)

# Keywords that indicate non-mutating DuckDB inspection commands sqlglot parses as Command.
READ_ONLY_COMMANDS = ("DESCRIBE", "SHOW", "SUMMARIZE", "USE")

# Explicitly blocked statements that could attempt to escape DuckDB sandbox settings or touch files.
BLOCKED_TYPES = tuple(
    t for t in (
        getattr(exp, "Attach", None),
        getattr(exp, "Detach", None),
        getattr(exp, "Copy", None),
        getattr(exp, "LoadData", None),
        getattr(exp, "Export", None),
        getattr(exp, "Install", None),
        getattr(exp, "Pragma", None),
        getattr(exp, "Set", None),
    )
    if t is not None
)
BLOCKED_COMMANDS = ("ATTACH", "DETACH", "INSTALL", "LOAD", "COPY", "EXPORT", "IMPORT", "PRAGMA", "CALL", "SET", "RESET")


@dataclass(frozen=True)
class ViewCreateSpec:
    catalog: str | None
    namespace: list[str]
    name: str
    replace: bool
    user_select_sql: str
    portable_select_sql: str


@dataclass(frozen=True)
class ViewDropSpec:
    catalog: str | None
    namespace: list[str]
    name: str
    if_exists: bool


@dataclass(frozen=True)
class ParsedStatement:
    sql: str
    kind: str  # "read" | "write" | "create_view" | "drop_view" | "use"
    is_write: bool
    view_create: ViewCreateSpec | None = None
    view_drop: ViewDropSpec | None = None
    use_target: str | None = None


def _namespace_parts(db_name: str) -> list[str]:
    if not db_name:
        return []
    # DuckDB represents nested Iceberg namespaces as a single dotted schema name ("a.b").
    return [p for p in db_name.split(".") if p]


def strip_catalog_prefix(select_expr: exp.Expression, catalog_alias: str | None) -> str:
    """Strip the view's own catalog alias so Polaris stores portable namespace.table SQL."""
    cloned = select_expr.copy()
    if catalog_alias:
        target = catalog_alias.lower()
        for table in cloned.find_all(exp.Table):
            if table.catalog and table.catalog.lower() == target:
                table.set("catalog", None)
    return cloned.sql(dialect="duckdb")


def _extract_view_target(table: exp.Table) -> tuple[str | None, list[str], str]:
    catalog = table.catalog or None
    namespace = _namespace_parts(table.db)
    name = table.name
    return catalog, namespace, name


def _explained_statement(stmt_sql: str) -> str | None:
    """The statement an EXPLAIN wraps, after its options; None when this is not an EXPLAIN.

    DuckDB runs the wrapped statement under EXPLAIN ANALYZE, in any spelling, so every EXPLAIN is checked as the
    statement it wraps.
    """
    tokens = sqlglot.tokenize(stmt_sql, read="duckdb")
    if not tokens or tokens[0].text.upper() != "EXPLAIN":
        return None
    # The tokenizer keeps everything after EXPLAIN as one string, so the rest is tokenized on its own.
    rest = stmt_sql[tokens[0].end + 1 :]
    while tokens := sqlglot.tokenize(rest, read="duckdb"):
        if tokens[0].text.upper() in ("ANALYZE", "ANALYSE"):
            rest = rest[tokens[0].end + 1 :]
        elif tokens[0].token_type == TokenType.L_PAREN:
            depth = 0
            for token in tokens:
                depth += {TokenType.L_PAREN: 1, TokenType.R_PAREN: -1}.get(token.token_type, 0)
                if depth == 0:
                    rest = rest[token.end + 1 :]
                    break
            else:
                raise ValueError("EXPLAIN options are not closed.")
        else:
            return rest[tokens[0].start :]
    raise ValueError("EXPLAIN must be followed by a statement.")


def parse_statements(sql_text: str) -> list[ParsedStatement]:
    """Split a SQL script into individual classified statements.

    Raises ValueError on empty input, syntax errors, or blocked DuckDB commands.
    """
    cleaned = (sql_text or "").strip()
    if not cleaned:
        raise ValueError("SQL cannot be empty.")
    try:
        expressions = [e for e in sqlglot.parse(cleaned, read="duckdb") if e is not None]
    except ParseError as exc:
        raise ValueError(f"SQL syntax error: {exc}") from None
    if not expressions:
        raise ValueError("SQL contains no executable statements.")

    results: list[ParsedStatement] = []
    for expr in expressions:
        stmt_sql = expr.sql(dialect="duckdb")
        upper_head = stmt_sql.lstrip().split(None, 1)[0].upper() if stmt_sql.strip() else ""

        if isinstance(expr, BLOCKED_TYPES):
            raise ValueError(f"Statement type '{upper_head}' is not permitted in SQL Workbench.")  # noqa: TRY004

        if (explained := _explained_statement(stmt_sql)) is not None:
            inner = parse_statements(explained)
            if len(inner) != 1 or inner[0].kind not in ("read", "write"):
                raise ValueError("EXPLAIN supports one query or data change.")
            results.append(ParsedStatement(sql=stmt_sql, kind=inner[0].kind, is_write=inner[0].is_write))
            continue

        if isinstance(expr, exp.Command):
            cmd = (expr.this or upper_head).upper()
            if cmd in BLOCKED_COMMANDS:
                raise ValueError(f"Command '{cmd}' is not permitted in SQL Workbench.")
            if cmd in ("CREATE", "DROP") and "SECRET" in stmt_sql.upper().split()[:5]:
                # The worker holds the only secrets it needs; user secrets could carry credentials elsewhere.
                raise ValueError("Secrets cannot be created or dropped in SQL Workbench.")
            if cmd in READ_ONLY_COMMANDS:
                results.append(ParsedStatement(sql=stmt_sql, kind="read", is_write=False))
                continue
            # Unknown DuckDB command: treat conservatively as write
            results.append(ParsedStatement(sql=stmt_sql, kind="write", is_write=True))
            continue

        if isinstance(expr, exp.Set):
            raise ValueError("SET statements are not permitted in SQL Workbench.")  # noqa: TRY004

        if isinstance(expr, exp.Use):
            target = expr.this.sql(dialect="duckdb") if expr.this else None
            results.append(ParsedStatement(sql=stmt_sql, kind="use", is_write=False, use_target=target))
            continue

        if isinstance(expr, exp.Create) and (expr.args.get("kind") or "").upper() == "VIEW":
            props = expr.args.get("properties")
            is_temp = bool(
                props and any(isinstance(p, exp.TemporaryProperty) for p in props.expressions)
            )
            if is_temp:
                results.append(ParsedStatement(sql=stmt_sql, kind="read", is_write=False))
                continue
            target_node = expr.this
            if isinstance(target_node, exp.Schema):
                target_node = target_node.this
            if not isinstance(target_node, exp.Table) or not target_node.name:
                raise ValueError("CREATE VIEW must name a target view (e.g. database.schema.view_name).")
            if expr.expression is None:
                raise ValueError("CREATE VIEW must include an AS SELECT query.")
            catalog, namespace, name = _extract_view_target(target_node)
            spec = ViewCreateSpec(
                catalog=catalog,
                namespace=namespace,
                name=name,
                replace=bool(expr.args.get("replace")),
                user_select_sql=expr.expression.sql(dialect="duckdb"),
                portable_select_sql=strip_catalog_prefix(expr.expression, catalog),
            )
            results.append(ParsedStatement(sql=stmt_sql, kind="create_view", is_write=True, view_create=spec))
            continue

        if isinstance(expr, exp.Drop) and (expr.args.get("kind") or "").upper() == "VIEW":
            tables = expr.args.get("tables") or ([] if expr.this is None else [expr.this])
            target_node = tables[0] if tables else None
            if not isinstance(target_node, exp.Table) or not target_node.name:
                raise ValueError("DROP VIEW must name a target view.")
            catalog, namespace, name = _extract_view_target(target_node)
            spec = ViewDropSpec(
                catalog=catalog,
                namespace=namespace,
                name=name,
                if_exists=bool(expr.args.get("exists")),
            )
            results.append(ParsedStatement(sql=stmt_sql, kind="drop_view", is_write=True, view_drop=spec))
            continue

        if isinstance(expr, READ_ONLY_TYPES):
            results.append(ParsedStatement(sql=stmt_sql, kind="read", is_write=False))
        else:
            results.append(ParsedStatement(sql=stmt_sql, kind="write", is_write=True))

    return results
