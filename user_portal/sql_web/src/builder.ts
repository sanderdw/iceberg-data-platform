import { fetchObjectDetails, type CatalogDatabase, type ObjectDetails, type QueryColumn } from "./api";
import {
  canRepresent,
  identifier,
  numeric,
  operators,
  predicate,
  temporal,
  temporalKey,
  textual,
  type Filter,
} from "./resultData";

export type Relation = Pick<ObjectDetails, "database" | "namespace" | "name" | "kind">;
export type Source = Relation & { databaseName: string; columns: QueryColumn[] };
export type Measure = { fn: "count" | "avg" | "min" | "max" | "sum" | "distinct"; field?: string };
export type Condition = { key: string; op: Filter["op"]; value?: string };
export type Calculation = {
  name: string;
  left: string;
  op: "+" | "-" | "*" | "/" | "percent" | "hour" | "day" | "month";
  right?: string;
  constant?: string;
};
type Plan<T> = {
  version: 1;
  source: T;
  fields: string[];
  filters: Condition[];
  measures: Measure[];
  groups: string[];
  having: Condition[];
  limit?: number;
  sort?: { key: string; desc: boolean };
  join?: { table: T; kind: "left" | "inner"; left: string; right: string };
  calculation?: Calculation;
};
export type SavedPlan = Plan<Relation>;
export type QueryPlan = Plan<Source>;
export type Field = QueryColumn & { key: string; expr: string };
export type Stage = "data" | "join" | "calculation" | "filter" | "summary" | "groups" | "having" | "sort";
export const stages: Record<Stage, string> = {
  data: "Data",
  join: "Join",
  calculation: "Calculate",
  filter: "Filter",
  summary: "Summarize",
  groups: "Group by",
  having: "Keep groups",
  sort: "Sort and limit",
};
export const aggregates: Record<Measure["fn"], string> = {
  count: "Row count",
  avg: "Average",
  max: "Max",
  min: "Min",
  sum: "Sum",
  distinct: "Count distinct",
};
export const operations: Record<Calculation["op"], string> = {
  "+": "Add",
  "-": "Subtract",
  "*": "Multiply",
  "/": "Divide",
  percent: "Percentage of",
  hour: "Hour of day",
  day: "Calendar day",
  month: "Start of month",
};
export const unary = (op: Calculation["op"]) => ["hour", "day", "month"].includes(op);
export const relation = ({ database, namespace, name, kind }: Relation): Relation => ({
  database,
  namespace,
  name,
  kind,
});
export const qualified = (s: Source) => [s.databaseName, s.namespace.join("."), s.name].map(identifier).join(".");
export const reference = (r: Relation) => JSON.stringify([r.database, r.namespace, r.name, r.kind]);

export function catalogSources(databases: CatalogDatabase[]) {
  return databases.flatMap((db) =>
    db.namespaces.flatMap((ns) =>
      (["table", "view"] as const).flatMap((kind) =>
        ns[kind === "table" ? "tables" : "views"].map((name) => ({
          database: db.id,
          namespace: ns.name,
          name,
          kind,
          databaseName: db.name,
        })),
      ),
    ),
  );
}

function sqlType(type: string) {
  const name = type.toUpperCase();
  if (name === "LONG") return "BIGINT";
  if (name === "TIMESTAMPTZ") return "TIMESTAMP WITH TIME ZONE";
  return name;
}
export async function loadSource(r: Relation): Promise<Source> {
  const data = await fetchObjectDetails(r.database, r.namespace, r.name, r.kind);
  if (!data.columns.length) throw Error("This object has no available columns.");
  // The object inspector also lists nested members. Project their parent column only.
  const parents = data.columns.filter((c) => ["struct", "list", "map"].includes(c.type)).map((c) => c.name + ".");
  const columns = data.columns.filter((c) => !parents.some((prefix) => c.name.startsWith(prefix)));
  return {
    ...relation(r),
    databaseName: data.databaseName,
    columns: columns.map((c) => ({ name: c.name, type: sqlType(c.type) })),
  };
}
export function serialize(plan: QueryPlan): SavedPlan {
  return {
    ...plan,
    source: relation(plan.source),
    join: plan.join && { ...plan.join, table: relation(plan.join.table) },
  };
}
export async function resolvePlan(plan: SavedPlan, maxRows: number): Promise<QueryPlan> {
  if (plan.version !== 1) throw Error("Unsupported visual query version.");
  const [source, joined] = await Promise.all([loadSource(plan.source), plan.join && loadSource(plan.join.table)]);
  const q = { ...plan, source, join: plan.join && joined ? { ...plan.join, table: joined } : undefined };
  if (q.limit != null && q.limit > maxRows)
    throw Error(`The saved limit exceeds the current maximum of ${maxRows} rows.`);
  compile(q);
  return q;
}
export function initialPlan(source: Source, limit: number): QueryPlan {
  return {
    version: 1,
    source,
    fields: source.columns.map((c) => "r:" + c.name),
    filters: [],
    measures: [],
    groups: [],
    having: [],
    limit,
  };
}

// Show values from the chosen source, independent of filters or join cardinality.
export async function valueQuery(plan: QueryPlan, key: string) {
  const ref = key.startsWith("j:") ? plan.join!.table : plan.source;
  const source = await loadSource(ref);
  const field = findField(inputFields(initialPlan(source, 25)), "r:" + key.slice(2));
  if (!textual(field.type)) throw Error("Choose a text column.");
  return {
    sql: `SELECT DISTINCT ${field.expr} FROM ${qualified(source)} AS r WHERE ${field.expr} IS NOT NULL LIMIT 25;`,
    defaultDatabase: source.databaseName,
    mode: "read" as const,
    limit: 25,
  };
}

export const measureKey = (m: Measure) => "m:" + m.fn + ":" + (m.field || "");
export const findField = (fields: Field[], key?: string) => {
  const field = fields.find((f) => f.key === key);
  if (!field) throw Error(`Column “${key?.slice(2)}” is no longer available. Check the source schema.`);
  return field;
};
function availableName(names: Set<string>, name: string) {
  let candidate = name;
  for (let n = 2; names.has(candidate.toLowerCase()); n++) candidate = name + "_" + n;
  return candidate;
}
const unique = (fields: Field[], name: string) => availableName(new Set(fields.map((f) => f.name.toLowerCase())), name);
export function inputFields(q: QueryPlan) {
  const fields: Field[] = q.source.columns.map((c) => ({ ...c, key: "r:" + c.name, expr: "r." + identifier(c.name) }));
  if (q.join) {
    const names = new Set(fields.map((f) => f.name.toLowerCase()));
    for (const c of q.join.table.columns) {
      const name = availableName(names, "joined_" + c.name);
      names.add(name.toLowerCase());
      fields.push({ ...c, name, key: "j:" + c.name, expr: "j." + identifier(c.name) });
    }
  }
  return fields;
}
export const numberText = (s: string) =>
  /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(s) && Number.isFinite(Number(s));
function calculated(fields: Field[], calc: Calculation): Field {
  const { name, op } = calc;
  if (!name.trim() || name.includes("\0") || name !== unique(fields, name))
    throw Error("Give the calculation a unique column name.");
  const left = findField(fields, calc.left);
  let expr: string,
    type = "DOUBLE";
  if (unary(op)) {
    if (calc.right != null || calc.constant != null) throw Error("Date calculations take only one column.");
    if (!temporal(left.type) || (op === "hour" ? left.type === "DATE" : left.type === "TIME"))
      throw Error("Choose a compatible date or time column.");
    if (op === "hour") {
      expr = `HOUR(${left.expr})`;
      type = "INTEGER";
    } else {
      expr = op === "day" ? `CAST(${left.expr} AS DATE)` : `CAST(date_trunc('month', ${left.expr}) AS DATE)`;
      type = "DATE";
    }
  } else {
    if (calc.right != null && calc.constant != null) throw Error("Choose a column or enter a number.");
    const right = calc.right ? findField(fields, calc.right) : undefined;
    if (!numeric(left.type) || (right && !numeric(right.type)))
      throw Error("Choose numeric columns for this calculation.");
    if (!right && !numberText(calc.constant ?? "")) throw Error("Enter a number or choose a column.");
    const rhs = right?.expr ?? calc.constant;
    if (op === "percent") expr = `ROUND(100.0 * ${left.expr} / NULLIF(${rhs}, 0), 2)`;
    else if (op === "/") expr = `${left.expr} / NULLIF(${rhs}, 0)`;
    else if (["+", "-", "*"].includes(op)) expr = `${left.expr} ${op} ${rhs}`;
    else throw Error("Unknown calculation.");
  }
  return { name, key: "c:" + name, type, expr: "(" + expr + ")" };
}
export function fieldsFor(q: QueryPlan) {
  const fields = inputFields(q);
  if (q.calculation) fields.push(calculated(fields, q.calculation));
  return fields;
}
export function outputFields(q: QueryPlan, fields = fieldsFor(q)) {
  if (!q.measures.length) return q.fields.map((k) => findField(fields, k));
  const result = q.groups.map((k) => findField(fields, k));
  for (const m of q.measures) {
    const key = measureKey(m);
    if (result.some((r) => r.key === key)) throw Error("This measure is already selected.");
    if (m.fn === "count") {
      if (m.field != null) throw Error("Row count does not take a field.");
      result.push({ key, name: unique(result, "row_count"), type: "BIGINT", expr: "COUNT(*)" });
      continue;
    }
    const f = findField(fields, m.field);
    const distinct = m.fn === "distinct";
    if (!distinct && !numeric(f.type)) throw Error("Choose a numeric column for this measure.");
    if (!Object.hasOwn(aggregates, m.fn)) throw Error("Unknown measure.");
    const expr = distinct
      ? `COUNT(DISTINCT ${f.expr})`
      : m.fn === "avg"
        ? `ROUND(AVG(${f.expr}), 2)`
        : `${m.fn.toUpperCase()}(${f.expr})`;
    result.push({
      key,
      name: unique(result, m.fn + "_" + f.name),
      type: distinct ? "BIGINT" : m.fn === "avg" ? "DOUBLE" : f.type,
      expr,
    });
  }
  return result;
}
export function allowedOps(type: string) {
  return (Object.keys(operators) as Filter["op"][]).filter((op) => {
    if (op === "nil" || op === "present") return true;
    if (op === "contains" || op === "starts") return textual(type);
    if (op === "eq" || op === "ne") return canRepresent(type, "");
    return numeric(type) || temporal(type);
  });
}
function condition(f: Condition, fields: Field[]) {
  const field = findField(fields, f.key);
  const { type } = field,
    value = f.value ?? "";
  if (!allowedOps(type).includes(f.op)) throw Error("Choose a valid condition for " + field.name + ".");
  if (f.op !== "present" && f.op !== "nil") {
    if (!canRepresent(type, value)) throw Error("This value cannot be represented in a filter.");
    if (numeric(type) && !numberText(value)) throw Error("Enter a valid number.");
    if (temporal(type) && temporalKey(value, type) == null) throw Error("Enter a valid date or time.");
    if (type === "BOOLEAN" && value !== "true" && value !== "false") throw Error("Choose true or false.");
  }
  return predicate({ column: 0, op: f.op, value: type === "BOOLEAN" ? value === "true" : value }, [field], field.expr);
}
export function compatible(left: string, right: string) {
  return left === right || (numeric(left) && numeric(right)) || (textual(left) && textual(right));
}
export function compile(q: QueryPlan): string {
  const fields = fieldsFor(q),
    output = outputFields(q, fields);
  if (!output.length || !q.fields.length) throw Error("Select at least one field.");
  if (new Set(q.fields).size !== q.fields.length || new Set(q.groups).size !== q.groups.length)
    throw Error("Choose each field only once.");
  if (q.measures.length) q.fields.forEach((k) => findField(fields, k));
  if (q.limit != null && (!Number.isSafeInteger(q.limit) || q.limit < 1)) throw Error("Enter a positive row limit.");
  if (!q.measures.length && (q.groups.length || q.having.length)) throw Error("Add a measure before grouping.");
  const lines = [
    "SELECT",
    output.map((f) => "  " + f.expr + (f.key.startsWith("r:") ? "" : " AS " + identifier(f.name))).join(",\n"),
    "FROM " + qualified(q.source) + " AS r",
  ];
  if (q.join) {
    const { table, kind, left, right } = q.join;
    const a = findField(fields, "r:" + left),
      b = findField(fields, "j:" + right);
    if (!compatible(a.type, b.type)) throw Error("Choose join keys with compatible types.");
    lines.push(`${kind === "left" ? "LEFT" : "INNER"} JOIN ${qualified(table)} AS j ON ${a.expr} = ${b.expr}`);
  }
  if (q.filters.length) lines.push("WHERE " + q.filters.map((f) => condition(f, fields)).join("\n  AND "));
  if (q.groups.length) lines.push("GROUP BY " + q.groups.map((k) => findField(fields, k).expr).join(", "));
  if (q.having.length)
    lines.push(
      "HAVING " +
        q.having
          .map((f) =>
            condition(
              f,
              output.filter((k) => k.key.startsWith("m:")),
            ),
          )
          .join("\n  AND "),
    );
  if (q.sort) {
    const pos = output.indexOf(findField(output, q.sort.key)) + 1;
    lines.push(`ORDER BY ${pos} ${q.sort.desc ? "DESC" : "ASC"} NULLS LAST`);
  }
  if (q.limit != null) lines.push(`LIMIT ${q.limit}`);
  const sql = lines.join("\n") + ";";
  if (sql.length > 200000) throw Error("The generated SQL exceeds the workbench limit. Choose fewer columns.");
  return sql;
}

// Calculations are referenced by name, including in compound measure keys.
export function renameCalculation(q: QueryPlan, name: string): QueryPlan {
  const before = "c:" + q.calculation!.name,
    after = "c:" + name;
  const key = (k: string) => (k === before ? after : k);
  const measures = q.measures.map((m) => (m.field ? { ...m, field: key(m.field) } : m));
  const remap = new Map(q.measures.map((m, i) => [measureKey(m), measureKey(measures[i])]));
  return {
    ...q,
    calculation: { ...q.calculation!, name },
    fields: q.fields.map(key),
    groups: q.groups.map(key),
    measures,
    filters: q.filters.map((f) => ({ ...f, key: key(f.key) })),
    having: q.having.map((f) => ({ ...f, key: remap.get(f.key) ?? f.key })),
    sort: q.sort && { ...q.sort, key: remap.get(q.sort.key) ?? key(q.sort.key) },
  };
}

// Only explicit edits may drop dependencies. Opening a saved query must fail on missing fields.
export function reconcile(q: QueryPlan): QueryPlan {
  const next = { ...q };
  const base = inputFields(q).map((f) => f.key);
  const calc = q.calculation;
  if (calc && (!base.includes(calc.left) || (calc.right && !base.includes(calc.right)))) delete next.calculation;
  const keys = fieldsFor(next).map((f) => f.key);
  next.fields = q.fields.filter((k) => keys.includes(k));
  if (!next.fields.length) next.fields = keys;
  next.filters = q.filters.filter((f) => keys.includes(f.key));
  next.measures = q.measures.filter((m) => m.fn === "count" || keys.includes(m.field!));
  next.groups = next.measures.length ? q.groups.filter((k) => keys.includes(k)) : [];
  next.having = q.having.filter((f) => next.measures.some((m) => measureKey(m) === f.key));
  if (q.sort && !outputFields(next).some((f) => f.key === q.sort!.key)) delete next.sort;
  return next;
}
export function previewPlan(plan: QueryPlan, through: Stage): QueryPlan {
  const before = (at: Stage) => Object.keys(stages).indexOf(through) < Object.keys(stages).indexOf(at);
  return reconcile({
    ...plan,
    join: before("join") ? undefined : plan.join,
    calculation: before("calculation") ? undefined : plan.calculation,
    filters: before("filter") ? [] : plan.filters,
    measures: before("summary") ? [] : plan.measures,
    groups: before("groups") ? [] : plan.groups,
    having: before("having") ? [] : plan.having,
    sort: before("sort") ? undefined : plan.sort,
    limit: through === "sort" ? Math.min(plan.limit ?? 10, 10) : 10,
  });
}
export function fromCell(plan: QueryPlan, filter: Filter): QueryPlan {
  const field = outputFields(plan)[filter.column];
  const target = field.key.startsWith("m:") ? "having" : "filters";
  const entry = { key: field.key, op: filter.op, value: filter.value == null ? undefined : String(filter.value) };
  return { ...plan, [target]: [...plan[target], entry] };
}
export function detailsPlan(plan: QueryPlan, row: unknown[], limit: number): QueryPlan {
  const filters = plan.groups.map(
    (key, i): Condition => (row[i] == null ? { key, op: "nil" } : { key, op: "eq", value: String(row[i]) }),
  );
  const first = plan.measures[0];
  const sort =
    first?.field && ["min", "max"].includes(first.fn) ? { key: first.field, desc: first.fn === "max" } : undefined;
  const fields = Array.from(
    new Set([...plan.fields, ...plan.groups, ...plan.measures.flatMap((m) => (m.field ? [m.field] : []))]),
  );
  return { ...plan, fields, filters: [...plan.filters, ...filters], measures: [], groups: [], having: [], sort, limit };
}
