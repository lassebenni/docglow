"""Parse compiled SQL to extract column-level lineage using SQLGlot."""

from __future__ import annotations

import logging
from dataclasses import dataclass, replace
from typing import Any, cast

from docglow.lineage.sql_ast import expression_sql as _expression_sql

logger = logging.getLogger(__name__)

# {database: {schema: {table: {column: type}}}} — nested schema shape used by
# SQLGlot's qualify() to expand qualified star expressions.
NestedSchema = dict[str, dict[str, dict[str, dict[str, str]]]]

# Adapter type -> SQLGlot dialect mapping
_DIALECT_MAP: dict[str, str] = {
    "bigquery": "bigquery",
    "snowflake": "snowflake",
    "postgres": "postgres",
    "postgresql": "postgres",
    "redshift": "redshift",
    "duckdb": "duckdb",
    "databricks": "databricks",
    "spark": "spark",
    "trino": "trino",
    "clickhouse": "clickhouse",
    "athena": "presto",
    "sqlserver": "tsql",
    "fabric": "tsql",
    "oracle": "oracle",
    "starburst": "trino",
}


@dataclass(frozen=True)
class ColumnDependency:
    """A single column-level dependency.

    For ``constant`` / ``untraced`` columns there is no upstream table; use empty
    ``source_table`` / ``source_column`` and rely on ``transformation`` (+ optional
    ``expression`` for literals).
    """

    source_table: str  # Table name as parsed from SQL (e.g. "schema.table"); "" if none
    source_column: str  # Column name in the source table; "" if none
    transformation: str  # passthrough|rename|aggregated|derived|constant|untraced|unknown
    expression: str | None = None  # Defining SQL expr for derived/aggregated/constant


def detect_dialect(adapter_type: str | None) -> str | None:
    """Map a dbt adapter type to a SQLGlot dialect string.

    Returns None if the adapter type is unknown, which lets SQLGlot
    attempt auto-detection.
    """
    if adapter_type is None:
        return None
    return _DIALECT_MAP.get(adapter_type.lower())


def parse_column_lineage(
    compiled_sql: str,
    schema: NestedSchema | None = None,
    dialect: str | None = None,
    known_columns: list[str] | None = None,
) -> dict[str, list[ColumnDependency]]:
    """Parse compiled SQL and extract column-level dependencies.

    Args:
        compiled_sql: The compiled SQL string (Jinja already resolved).
        schema: Optional schema mapping of {table_name: {col_name: col_type}}.
            Required for resolving SELECT * expressions.
        dialect: SQL dialect for parsing (e.g. "snowflake", "bigquery").
        known_columns: Optional list of known output column names (e.g. from
            catalog). Used as fallback when the outermost SELECT uses *.

    Returns:
        Dict mapping output column name -> list of upstream ColumnDependency.
        Returns empty dict if SQL cannot be parsed.
    """
    if not compiled_sql or not compiled_sql.strip():
        return {}

    try:
        import sqlglot
        from sqlglot import exp
    except ImportError:
        logger.warning(
            "sqlglot is not installed. Install with: pip install docglow[column-lineage]"
        )
        return {}

    # Parse the SQL to find output column names
    try:
        parsed = sqlglot.parse(compiled_sql, dialect=dialect)
    except Exception:  # noqa: BLE001
        logger.debug("Failed to parse SQL for column lineage")
        return {}

    if not parsed:
        return {}

    # Get the outermost SELECT statement
    select_stmt = None
    root_statement = None
    for statement in parsed:
        if statement is None:
            continue
        select_stmt = statement.find(exp.Select)
        if select_stmt:
            root_statement = statement
            break

    if select_stmt is None or root_statement is None:
        return {}

    # Expand qualified stars (e.g. renamed.*) into their real columns using
    # the nested schema, before we look at the SELECT clause. On any failure
    # (schema too sparse, unresolvable ref, etc.) fall back to the unqualified
    # tree — the existing star-handling below still applies to it. Attempted
    # even with no external schema: qualify()'s infer_schema resolves
    # `SELECT * FROM cte` structurally from the CTE's own definition.
    effective_schema: NestedSchema = schema or {}
    sqlglot_schema = _quote_capitalised_columns(effective_schema, dialect)
    try:
        from sqlglot.optimizer.qualify import qualify

        qualified = qualify(
            root_statement, schema=cast(dict[str, object], sqlglot_schema), infer_schema=True
        )
        qualified_select = qualified.find(exp.Select)
        if qualified_select is not None:
            select_stmt = qualified_select
    except Exception as e:  # noqa: BLE001
        logger.debug("qualify() failed, falling back to unqualified tree: %s", e)

    # qualify() gives up on expanding *any* star in the SELECT list if
    # even one referenced table can't be resolved from schema (e.g. one
    # side of a join points at a table missing from both schema and
    # known_columns). Manually expand what qualify() left behind so a
    # partially-resolvable join still reports the resolvable side's
    # columns instead of degrading to nothing.
    if any(_is_star_expr(e) for e in select_stmt.expressions):
        select_stmt = _expand_resolvable_qualified_stars(select_stmt, effective_schema)

    # Extract output column names from the SELECT clause
    output_columns = _extract_output_columns(select_stmt)

    # Check for SELECT * EXCLUDE(...) pattern
    excluded_cols = _get_excluded_columns(select_stmt)

    # Detect if outermost SELECT uses * or * EXCLUDE (bare star or a qualified
    # star like `a.*`, which sqlglot represents as Column(this=Star)).
    has_star = any(_is_star_expr(expr) for expr in select_stmt.expressions)
    # UNION ALL of SELECT * — also treat as star (first arm already detected).
    if not has_star and parsed[0] is not None and parsed[0].find(exp.Union) is not None:
        has_star = any(
            _is_star_expr(expr)
            for sel in parsed[0].find_all(exp.Select)
            for expr in (sel.expressions or [])
        )

    schema_star = _star_columns_from_schema(parsed[0], schema, excluded_cols) if has_star else []
    star_source = list(known_columns or [])
    # Prefer schema-derived columns when richer (e.g. thin YAML on union_relations).
    if schema_star and len(schema_star) > len(star_source):
        star_source = schema_star

    # If SELECT * (with or without EXCLUDE) and we have known columns, use those
    if has_star and star_source:
        # Start with known columns, remove excluded ones
        star_columns = [c for c in star_source if c.lower() not in excluded_cols]
        # Remove columns that are already explicitly listed (e.g. aliased CASE exprs)
        explicit_names = {c.lower() for c in output_columns}
        star_columns = [c for c in star_columns if c.lower() not in explicit_names]
        # Prepend star columns before explicit columns
        output_columns = star_columns + output_columns
    elif not output_columns and known_columns:
        output_columns = list(known_columns)

    if not output_columns:
        return {}

    # Star expansion across a join can produce the same output name from
    # multiple sources (e.g. both sides of a join have an `id` column).
    # Keep only the first occurrence so we trace and report it once.
    seen: set[str] = set()
    deduped_columns = []
    for name in output_columns:
        if name in seen:
            logger.debug(
                "Collapsing duplicate star output column '%s' to its first source",
                name,
            )
            continue
        seen.add(name)
        deduped_columns.append(name)
    output_columns = deduped_columns

    # If the outermost SELECT uses *, rewrite it to explicit columns
    # so SQLGlot's lineage() can trace through
    trace_sql = compiled_sql
    if has_star and output_columns:
        trace_sql = _rewrite_star_to_columns(compiled_sql, output_columns, dialect)

    # Trace lineage for each output column with a per-column timeout.
    # Reuse a single executor across all columns to avoid the overhead of
    # creating/destroying a ThreadPoolExecutor for every column.
    from concurrent.futures import ThreadPoolExecutor
    from concurrent.futures import TimeoutError as FuturesTimeout

    result: dict[str, list[ColumnDependency]] = {}
    failures: list[str] = []

    with ThreadPoolExecutor(max_workers=1) as executor:
        for col_name in output_columns:
            try:
                deps = _trace_column_in_executor(
                    executor,
                    col_name,
                    trace_sql,
                    sqlglot_schema,
                    dialect,
                )
                if deps:
                    result[col_name] = deps
            except FuturesTimeout:
                logger.debug("Timeout tracing lineage for column '%s'", col_name)
                failures.append(col_name)
            except Exception as e:  # noqa: BLE001
                logger.debug("Failed to trace lineage for column '%s': %s", col_name, e)
                failures.append(col_name)

    if failures:
        logger.debug(
            "Column lineage: %d/%d columns could not be traced",
            len(failures),
            len(output_columns),
        )

    return result


def _quote_capitalised_columns(schema: NestedSchema, dialect: str | None) -> NestedSchema:
    """Return a copy of ``schema`` for SQLGlot with capitalised Postgres columns quoted.

    SQLGlot lowercases unquoted schema columns, so a column stored as ``Code`` would never
    match ``"Code"`` in the SQL. In Postgres such a column can only be read with quotes.
    Other dialects are left alone: their catalogs may differ in case from the SQL.
    """
    if dialect != "postgres":
        return schema
    return {
        database: {
            schema_name: {
                table: {
                    (f'"{col}"' if col != col.lower() else col): dtype
                    for col, dtype in columns.items()
                }
                for table, columns in tables.items()
            }
            for schema_name, tables in schemas.items()
        }
        for database, schemas in schema.items()
    }


def _trace_column_in_executor(
    executor: Any,
    col_name: str,
    sql: str,
    schema: NestedSchema,
    dialect: str | None,
    timeout_seconds: int = 2,
) -> list[ColumnDependency]:
    """Trace lineage for a single column using a shared executor for timeout."""
    from concurrent.futures import TimeoutError as FuturesTimeout

    from sqlglot.lineage import lineage

    def _trace() -> list[ColumnDependency]:
        # Try with schema first (enables SELECT * expansion through CTEs).
        # If it fails, retry without schema (handles cases where schema
        # keys don't match SQL table references or columns are missing).
        try:
            node = lineage(
                column=col_name,
                sql=sql,
                schema=schema or {},
                dialect=dialect,
            )
            deps = _collect_dependencies(node, output_column=col_name)
            if deps:
                return deps
        except Exception:  # noqa: BLE001
            pass  # Fall through to retry without schema

        # Retry without schema (more lenient — won't resolve SELECT * but
        # won't blow up on unknown columns or variant access syntax)
        try:
            node = lineage(
                column=col_name,
                sql=sql,
                schema={},
                dialect=dialect,
            )
            return _collect_dependencies(node, output_column=col_name)
        except Exception:  # noqa: BLE001
            return []

    future = executor.submit(_trace)
    try:
        result: list[ColumnDependency] = future.result(timeout=timeout_seconds)
        return result
    except FuturesTimeout:
        # Best-effort cancel — the thread may still be running since Python
        # threads can't be forcibly interrupted, but this prevents the result
        # from being collected if it finishes later.
        future.cancel()
        raise


def _rewrite_star_to_columns(
    sql: str,
    columns: list[str],
    dialect: str | None,
) -> str:
    """Rewrite the outermost SELECT * while preserving explicit expressions.

    SQLGlot's lineage() cannot trace columns through SELECT * from a CTE.
    By replacing `SELECT * FROM cte` with `SELECT col1, col2 FROM cte`,
    lineage() can resolve each column through the CTE definitions. Any
    non-star expressions in the SELECT list are retained unchanged.
    """
    import sqlglot
    from sqlglot import exp

    try:
        parsed = sqlglot.parse(sql, dialect=dialect)
    except Exception:  # noqa: BLE001
        return sql

    if not parsed or parsed[0] is None:
        return sql

    tree = parsed[0]
    outermost = tree.find(exp.Select)
    if outermost is None:
        return sql

    # Only rewrite if the outermost SELECT contains a star (bare or qualified)
    has_star = any(_is_star_expr(expr) for expr in outermost.expressions)
    if not has_star:
        return sql

    # Do not add a star-expanded column when an explicit expression already
    # produces that name (for example, ``SELECT expr AS id, *``).
    explicit_names = {
        expression.alias_or_name.lower()
        for expression in outermost.expressions
        if not isinstance(expression, exp.Star) and expression.alias_or_name
    }
    star_exprs = [
        exp.Column(this=exp.to_identifier(column))
        for column in columns
        if column.lower() not in explicit_names
    ]

    # Preserve explicit expressions and replace only the Star, at its original
    # position in the projection list.
    new_exprs = []
    for expression in outermost.expressions:
        if _is_star_expr(expression):
            new_exprs.extend(star_exprs)
        else:
            new_exprs.append(expression)

    outermost.set("expressions", new_exprs)

    result: str = tree.sql(dialect=dialect)
    return result


def _expand_resolvable_qualified_stars(select: Any, schema: NestedSchema) -> Any:
    """Expand qualified stars (``a.*``) whose table is present in ``schema``,
    leaving stars for unresolvable tables untouched.

    ``qualify()`` bails on expanding every star in the SELECT list if even one
    referenced table can't be found in schema — this resolves what it can
    directly against the flat schema mapping so a half-resolvable join still
    reports the resolvable side's columns rather than nothing at all.
    """
    from sqlglot import exp

    alias_to_table: dict[str, Any] = {}
    for table in select.find_all(exp.Table):
        alias = table.alias_or_name
        if alias:
            alias_to_table[alias.lower()] = table

    new_expressions: list[Any] = []
    changed = False
    for expression in select.expressions:
        if not (isinstance(expression, exp.Column) and _is_star_expr(expression)):
            new_expressions.append(expression)
            continue

        table_id = expression.args.get("table")
        alias = table_id.this if table_id is not None else None
        table = alias_to_table.get(str(alias).lower()) if alias else None
        columns = _lookup_schema_columns(schema, table) if table is not None else None

        if not columns:
            new_expressions.append(expression)
            continue

        excluded = _star_expr_excluded_columns(expression)
        column_names = [name for name in columns if name.lower() not in excluded]

        changed = True
        new_expressions.extend(exp.column(column_name, table=alias) for column_name in column_names)

    if changed:
        select.set("expressions", new_expressions)
    return select


def _lookup_schema_columns(schema: NestedSchema, table: Any) -> dict[str, str] | None:
    """Look up a table's column mapping in the nested schema dict.

    The schema built by ``build_schema_mapping()`` is always three levels
    deep (database -> schema -> table -> column), regardless of how many
    identifier parts the compiled SQL's table reference carries. A two-part
    reference (``schema.table``, no database prefix) is a normal shape for
    some warehouses, so this searches for a table-name match at any depth
    rather than only at a depth matching the reference's own part count, and
    confirms whatever qualifiers the reference does carry (catalog, db)
    against that match's immediate parent chain.
    """
    name = table.name
    if not name:
        return None
    required = [p.lower() for p in (table.catalog, table.db) if p]

    def _search(node: Any, path: list[str]) -> dict[str, str] | None:
        if not isinstance(node, dict):
            return None
        for key, value in node.items():
            if (
                key.lower() == name.lower()
                and isinstance(value, dict)
                and value
                and all(not isinstance(v, dict) for v in value.values())
            ):
                suffix = [p.lower() for p in path[len(path) - len(required) :]]
                if not required or suffix == required:
                    return value
            found = _search(value, [*path, key])
            if found is not None:
                return found
        return None

    return _search(schema, [])


def _is_star_expr(expression: Any) -> bool:
    """True for a bare star (``*``) or a qualified star (``a.*``).

    SQLGlot represents a bare star as ``exp.Star`` but a qualified star as
    ``exp.Column(this=exp.Star())`` — callers that only check ``isinstance(x,
    exp.Star)`` silently miss the qualified form (e.g. when ``qualify()``
    can't resolve the referenced table and leaves it in place).
    """
    from sqlglot import exp

    if isinstance(expression, exp.Star):
        return True
    return isinstance(expression, exp.Column) and isinstance(expression.this, exp.Star)


def _extract_output_columns(select: Any) -> list[str]:
    """Extract output column names from a SELECT expression."""
    from sqlglot import exp

    columns: list[str] = []
    for expression in select.expressions:
        if isinstance(expression, exp.Alias):
            columns.append(expression.alias)
        elif isinstance(expression, exp.Column) and isinstance(expression.this, exp.Star):
            # Qualified star (e.g. renamed.* or a.*) — never emit a literal "*"
            # as an output column name.
            continue
        elif isinstance(expression, exp.Column):
            columns.append(expression.name)
        elif isinstance(expression, exp.Star):
            continue
        else:
            alias = expression.alias_or_name
            if alias:
                columns.append(alias)
    return columns


def _star_columns_from_schema(
    tree: Any,
    schema: NestedSchema | None,
    excluded_cols: set[str],
) -> list[str]:
    """Column names for ``SELECT *`` / ``UNION ALL`` arms from the schema map.

    For multi-arm unions, return the intersection of arm schemas so name-aligned
    ``union_relations`` shells expand to a shared column list.
    """
    if not schema or tree is None:
        return []
    from sqlglot import exp

    per_arm: list[set[str]] = []
    for sel in tree.find_all(exp.Select):
        if not any(isinstance(e, exp.Star) for e in (sel.expressions or [])):
            continue
        arm: set[str] = set()
        for table in sel.find_all(exp.Table):
            col_map = _lookup_schema_columns(schema, table) or {}
            for col in col_map:
                if col.lower() not in excluded_cols:
                    arm.add(col)
        if arm:
            per_arm.append(arm)
    if not per_arm:
        return []
    shared = set.intersection(*per_arm) if len(per_arm) > 1 else per_arm[0]
    return sorted(shared)


def _star_expr_excluded_columns(expression: Any) -> set[str]:
    """Extract EXCLUDE/EXCEPT column names from a star expression.

    Handles both the bare-star form (``exp.Star``) and the qualified-star form
    (``exp.Column(this=exp.Star())``, e.g. ``a.* EXCLUDE (x)``) — the EXCLUDE
    clause hangs off the inner ``Star`` node either way.
    """
    from sqlglot import exp

    star = expression.this if isinstance(expression, exp.Column) else expression
    if not isinstance(star, exp.Star):
        return set()

    excluded: set[str] = set()
    for child in star.walk():
        if isinstance(child, exp.Column):
            excluded.add(child.name.lower())
    return excluded


def _get_excluded_columns(select: Any) -> set[str]:
    """Extract column names from EXCLUDE/EXCEPT clause in SELECT * EXCLUDE(...)."""
    excluded: set[str] = set()
    for expression in select.expressions:
        excluded |= _star_expr_excluded_columns(expression)
    return excluded


def _collect_dependencies(
    root_node: Any,
    output_column: str | None = None,
) -> list[ColumnDependency]:
    """Walk a SQLGlot lineage node tree and collect leaf dependencies.

    The lineage tree has:
    - root_node: the target column (its .expression shows the full expr)
    - downstream nodes: each has .name like "table.column" and .source

    For nodes with Table sources (true leaves), we extract the table and column.
    When a leaf is a '*' (from SELECT *), we look at the parent node for the
    actual column name.

    Transformation is classified across the whole lineage tree (not just the
    outermost SELECT), so CTE-defining expressions like
    ``coalesce(type = 'jaffle', false)`` stay ``derived`` even when the outer
    query is ``SELECT * FROM cte``.

    Columns SQLGlot could not tie to a table (e.g. unqualified names in a join
    without schema) are attributed to the source table when there is only one.
    """
    from sqlglot import exp

    deps: list[ColumnDependency] = []
    seen: set[tuple[str, str]] = set()

    transformation, expression = _classify_lineage_tree(root_node)

    # Collect all nodes with their parent context
    all_nodes: list[tuple[Any, Any | None]] = []
    _walk_with_parent(root_node, None, all_nodes)

    for lineage_node, parent_node in all_nodes:
        if lineage_node is root_node:
            continue

        node_name = lineage_node.name if isinstance(lineage_node.name, str) else ""
        source_column = _extract_column_from_node_name(node_name)

        if isinstance(lineage_node.source, exp.Table):
            source_table = _table_to_string(lineage_node.source)

            # If the leaf is a '*', use the parent's column name instead
            if source_column == "*" and parent_node is not None:
                parent_name = parent_node.name if isinstance(parent_node.name, str) else ""
                parent_col = _extract_column_from_node_name(parent_name)
                if parent_col and parent_col != "*":
                    source_column = parent_col

            if not source_table or not source_column or source_column == "*":
                continue

            key = (source_table.lower(), source_column.lower())
            if key in seen:
                continue
            seen.add(key)

            dep_transformation = transformation
            if (
                dep_transformation == "passthrough"
                and output_column
                and output_column.lower() != source_column.lower()
            ):
                dep_transformation = "rename"

            deps.append(
                ColumnDependency(
                    source_table=source_table,
                    source_column=source_column,
                    transformation=dep_transformation,
                    expression=(
                        expression
                        if dep_transformation in ("derived", "aggregated", "constant")
                        else None
                    ),
                )
            )

    if not deps:
        # Literal / NULL columns have no table leaves — still emit a constant entry
        # so the UI can show a glyph + formula instead of treating them as missing.
        const_expr = expression
        if transformation != "constant":
            const_expr = _constant_expression_sql(root_node)
            if const_expr is not None:
                transformation = "constant"
        if transformation == "constant":
            return [
                ColumnDependency(
                    source_table="",
                    source_column="",
                    transformation="constant",
                    expression=const_expr or expression,
                )
            ]

    unresolved = [name for node, _ in all_nodes if (name := _unresolved_column_name(node))]
    return _supplement_unresolved_columns(deps, unresolved)


def _unresolved_column_name(lineage_node: Any) -> str | None:
    """Return the bare name of a column SQLGlot could not tie to any table, else None.

    SQLGlot marks such a leaf with a ``Placeholder`` source. A qualified name is skipped:
    its qualifier says it belongs to something other than the table we would guess.
    """
    import sqlglot
    from sqlglot import exp

    if not isinstance(lineage_node.source, exp.Placeholder):
        return None
    try:
        column = sqlglot.parse_one(lineage_node.name)
    except Exception:  # noqa: BLE001
        return None
    if not isinstance(column, exp.Column) or column.table:
        return None
    return column.name or None


def _supplement_unresolved_columns(
    deps: list[ColumnDependency],
    unresolved: list[str],
) -> list[ColumnDependency]:
    """Attribute columns SQLGlot could not place to the only source table, if there is one.

    Only names SQLGlot left unresolved qualify. Other names in the expression are either
    traced already or are CTE aliases, which are not columns of the source table.
    With more than one source table the owner is unknown, so nothing is added.
    """
    if not deps or deps[0].transformation not in ("derived", "aggregated"):
        return deps
    if len({d.source_table for d in deps}) != 1:
        return deps

    existing = {d.source_column.lower() for d in deps}
    out = list(deps)
    for name in unresolved:
        if name.lower() in existing:
            continue
        existing.add(name.lower())
        out.append(replace(deps[0], source_column=name))
    return out


def _constant_expression_sql(root_node: Any) -> str | None:
    """If the lineage root is a constant/literal, return its SQL; else None."""
    expr = getattr(root_node, "expression", None)
    if expr is None:
        return None
    if _classify_transformation(expr) != "constant":
        return None
    return _expression_sql(expr)


def _walk_with_parent(node: Any, parent: Any | None, result: list[tuple[Any, Any | None]]) -> None:
    """Walk the lineage tree collecting (node, parent) pairs."""
    result.append((node, parent))
    for child in node.downstream:
        _walk_with_parent(child, node, result)


def _table_to_string(table: Any) -> str:
    """Convert a SQLGlot Table expression to a dotted string."""
    parts: list[str] = []
    if table.catalog:
        parts.append(table.catalog)
    if table.db:
        parts.append(table.db)
    parts.append(table.name)
    return ".".join(parts)


def _extract_column_from_node_name(name: str) -> str:
    """Extract the column name from a lineage node name like 'table.column'."""
    if "." in name:
        return name.rsplit(".", 1)[1]
    return name


# Keep ordered in sync with TRANSFORMATION_STRENGTH in @docglow/shared-types.
_PRIORITY = {
    "unknown": 0,
    "untraced": 0,
    "passthrough": 1,
    "rename": 2,
    "constant": 3,
    "derived": 4,
    "aggregated": 5,
}


def _lineage_has_table_leaf(root_node: Any) -> bool:
    """True when the lineage tree reaches at least one physical table column."""
    from sqlglot import exp

    nodes: list[tuple[Any, Any | None]] = []
    _walk_with_parent(root_node, None, nodes)
    return any(isinstance(node.source, exp.Table) for node, _ in nodes)


def _classify_lineage_tree(root_node: Any) -> tuple[str, str | None]:
    """Classify transformation from the full lineage tree + capture defining SQL.

    Outer ``SELECT * FROM cte`` nodes often look like simple column aliases.
    Walk downstream expressions and keep the strongest classification, along
    with the SQL for the first derived/aggregated/constant defining expression.

    Leaf lineage nodes carry the source ``Table`` as ``expression`` — those are
    not transformations and must be ignored or everything looks ``derived``.

    UNION / sentinel arms often inject literals (e.g. ``'UNKNOWN'``) alongside
    a real column path. When any table leaf exists, ignore constant expressions
    so the sentinel does not override passthrough/rename/derived lineage.
    """
    from sqlglot import exp

    best_kind = "unknown"
    best_priority = -1
    best_expression: str | None = None
    ignore_constants = _lineage_has_table_leaf(root_node)

    def consider(expression: Any) -> None:
        nonlocal best_kind, best_priority, best_expression
        if isinstance(expression, exp.Table):
            return
        kind = _classify_transformation(expression)
        if kind == "constant" and ignore_constants:
            return
        priority = _PRIORITY.get(kind, 0)
        if priority > best_priority:
            best_priority = priority
            best_kind = kind
            if kind in ("derived", "aggregated", "constant"):
                best_expression = _expression_sql(expression)
        elif (
            priority == best_priority
            and kind in ("derived", "aggregated", "constant")
            and best_expression is None
        ):
            best_expression = _expression_sql(expression)

    def walk(node: Any) -> None:
        if getattr(node, "expression", None) is not None:
            consider(node.expression)
        for child in getattr(node, "downstream", []) or []:
            walk(child)

    walk(root_node)
    return best_kind, best_expression


def _classify_transformation(expression: Any) -> str:
    """Classify the transformation type based on a single expression node.

    Returns:
        "passthrough" — column passes through unchanged (SELECT a FROM ...)
        "aggregated" — column is inside an aggregate function (SUM, COUNT, etc.)
        "derived" — column is transformed in some other way (CASE, CONCAT, etc.)
        "constant" — literal / NULL with no column reference
        "unknown" — expression is None (could not be parsed)
    """
    from sqlglot import exp

    if expression is None:
        return "unknown"

    # Unwrap Alias to get the actual expression
    inner = expression
    if isinstance(inner, exp.Alias):
        inner = inner.this

    # Simple column reference — passthrough (rename detection uses output name)
    if isinstance(inner, exp.Column):
        return "passthrough"

    # Literals / NULL (including CAST of a constant)
    if _is_constant_node(inner, exp):
        return "constant"

    # Direct aggregate function
    agg_types = (exp.Sum, exp.Count, exp.Avg, exp.Min, exp.Max, exp.AnyValue)
    if isinstance(inner, agg_types):
        return "aggregated"

    # Check if any descendant is an aggregate (e.g. COALESCE(SUM(x), 0))
    if isinstance(inner, exp.Expression):
        for node in inner.walk():
            if isinstance(node, agg_types):
                return "aggregated"

    return "derived"


def _is_constant_node(node: Any, exp: Any) -> bool:
    """True when ``node`` is a SQL literal/NULL (optionally wrapped in Cast)."""
    if node is None:
        return False
    if isinstance(node, (exp.Null, exp.Literal, exp.Boolean)):
        return True
    if isinstance(node, exp.Cast):
        return _is_constant_node(node.this, exp)
    # Paren / nested wrappers around a constant
    if isinstance(node, exp.Paren):
        return _is_constant_node(node.this, exp)
    return False


def build_schema_mapping(
    models: dict[str, dict[str, Any]],
    sources: dict[str, dict[str, Any]],
    seeds: dict[str, dict[str, Any]] | None = None,
    snapshots: dict[str, dict[str, Any]] | None = None,
    table_names: dict[str, str] | None = None,
) -> NestedSchema:
    """Build a schema mapping for SQLGlot from every relation a model can read.

    Returns a nested dict of {database: {schema: {table: {column: type}}}}
    that SQLGlot's MappingSchema can use to expand SELECT * expressions,
    including qualified stars (e.g. `alias.*`).

    ``table_names`` maps unique_id to the table name in the warehouse, which can differ
    from the dbt name (source ``identifier``, model ``alias``). Both names are registered:
    compiled SQL uses the table name, Jinja-stripped SQL the dbt name. If they clash, the
    table name wins.
    """
    schema: NestedSchema = {}
    by_table_name: list[tuple[str, str, str, dict[str, str]]] = []

    for uid, data in {**models, **sources, **(seeds or {}), **(snapshots or {})}.items():
        name = data.get("name", "")
        schema_name = data.get("schema", "")
        database = data.get("database", "")
        if not name:
            continue
        col_map: dict[str, str] = {}
        for col in data.get("columns", []):
            col_type = col.get("data_type", "")
            col_map[col["name"]] = col_type or "VARCHAR"
        if not col_map:
            continue
        if not database or not schema_name:
            continue

        schema.setdefault(database, {}).setdefault(schema_name, {})[name] = col_map
        table_name = (table_names or {}).get(uid)
        if table_name:
            by_table_name.append((database, schema_name, table_name, col_map))

    for database, schema_name, table_name, col_map in by_table_name:
        schema[database][schema_name][table_name] = col_map

    return schema
