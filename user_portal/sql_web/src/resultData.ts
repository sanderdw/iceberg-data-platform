import type { QueryColumn, QueryRun } from "./api";

export type Result = QueryRun & { columns: QueryColumn[]; rows: unknown[][] };
export type Sort = { id: string; desc: boolean };
export type Filter = { column: number; op: keyof typeof operators; value?: unknown };

export const operators = {
  eq: "Equals",
  ne: "Exclude",
  contains: "Contains",
  starts: "Starts with",
  gt: "Greater than",
  ge: "At least",
  lt: "Less than",
  le: "At most",
  nil: "Is NULL",
  present: "Is not NULL",
};
const decimalType = /^(?:DECIMAL|NUMERIC)(?:\(\d+,\s*(\d+)\))?$/i;
export const numeric = (type: string) =>
  decimalType.test(type) || /^(?:U?(?:TINY|SMALL|BIG|HUGE)?INT(?:EGER)?|FLOAT|DOUBLE|REAL)$/i.test(type);
export const temporal = (type: string) => /^(?:DATE|TIME(?:STAMP)?(?:_[MSNU]S?)?(?: WITH TIME ZONE)?)$/i.test(type);
export const textual = (type: string) => /^(VARCHAR|CHAR|TEXT|STRING)$/i.test(type);
export const display = (value: unknown) => (value == null ? "NULL" : value === "" ? "(empty)" : String(value));
export const ordinals = (columns: QueryColumn[]) => columns.map((_, i) => i);

export function viewCsv(columns: QueryColumn[], visible: number[], sorted: { original: unknown[] }[]) {
  const line = (row: unknown[]) =>
    visible
      .map((c) => {
        const text = String(row[c] ?? "");
        return /[",\r\n]/.test(text) ? '"' + text.replaceAll('"', '""') + '"' : text;
      })
      .join(",") + "\r\n";
  return new Blob([line(columns.map((c) => c.name)), ...sorted.map((row) => line(row.original))], {
    type: "text/csv;charset=utf-8",
  });
}

const collator = new Intl.Collator(undefined, { numeric: true, sensitivity: "base" });
const decimal = /^([+-]?)(\d+)(?:\.(\d*))?$/;
// DuckDB returns ISO strings. Treat timestamps without a zone as wall-clock time,
// independent of the browser's locale, and retain the sub-millisecond digits.
export function temporalKey(value: unknown, type: string) {
  let iso = String(value).trim().replace(" ", "T");
  if (type.startsWith("TIME") && !type.startsWith("TIMESTAMP")) iso = "2000-01-01T" + iso;
  if (iso.includes("T") && !/(Z|[+-]\d\d:\d\d)$/i.test(iso)) iso += "Z";
  const ms = Date.parse(iso);
  if (!Number.isFinite(ms)) return null;
  const micros = (iso.match(/\.(\d+)/)?.[1] ?? "").padEnd(6, "0").slice(3, 6);
  return BigInt(ms) * 1000n + BigInt(micros);
}

export function compareValues(a: unknown, b: unknown, type: string, key = temporalKey): number {
  if (a === b) return 0;
  if (a == null || b == null) return a == null ? 1 : -1;
  if (numeric(type)) {
    const diff = Number(a) - Number(b);
    if (diff || (typeof a === "number" && typeof b === "number")) return diff;
    // The worker sends large integers and decimals as strings. Don't merge adjacent IDs.
    const left = decimal.exec(String(a)),
      right = decimal.exec(String(b));
    if (left && right) {
      const places = Math.max(left[3]?.length ?? 0, right[3]?.length ?? 0);
      const scaled = (m: RegExpExecArray) => BigInt(m[1] + m[2] + (m[3] ?? "").padEnd(places, "0"));
      const n = scaled(left) - scaled(right);
      return n < 0n ? -1 : n > 0n ? 1 : 0;
    }
    return 0;
  }
  if (temporal(type)) {
    const x = key(a, type),
      y = key(b, type);
    if (x != null && y != null) return x < y ? -1 : x > y ? 1 : 0;
  }
  return collator.compare(String(a), String(b));
}

// A sort compares each value many times. Parse its date once.
export function comparator(type: string) {
  const keys = new Map<unknown, bigint | null>();
  const key = (value: unknown) => {
    let found = keys.get(value);
    if (found === undefined) keys.set(value, (found = temporalKey(value, type)));
    return found;
  };
  return (a: unknown, b: unknown) => compareValues(a, b, type, key);
}

export function matches(row: unknown[], f: Filter, columns: QueryColumn[]) {
  const x = row[f.column],
    v = f.value;
  if (f.op === "nil") return x == null;
  if (f.op === "present") return x != null;
  if (x == null) return f.op === "ne";
  const type = columns[f.column].type;
  if (f.op === "contains") return String(x).includes(String(v));
  if (f.op === "starts") return String(x).startsWith(String(v));
  if (f.op === "eq" || f.op === "ne") {
    const equal = numeric(type) || temporal(type) ? compareValues(x, v, type) === 0 : x === v;
    return f.op === "eq" ? equal : !equal;
  }
  const n = compareValues(x, v, type);
  return f.op === "gt" ? n > 0 : f.op === "ge" ? n >= 0 : f.op === "lt" ? n < 0 : n <= 0;
}

export const equality = (column: number, value: unknown): Filter =>
  value == null ? { column, op: "nil" } : { column, op: "eq", value };

export function filterRows(result: Result, filters: Filter[]) {
  return result.rows.map((_, i) => i).filter((i) => filters.every((f) => matches(result.rows[i], f, result.columns)));
}

export function groupRows(rows: unknown[][], keys: number[], skipNull = false) {
  const groups = new Map<string, number[]>();
  if (!keys.length) return groups;
  rows.forEach((row, i) => {
    const values = keys.map((c) => row[c]);
    if (skipNull && values.includes(null)) return;
    const key = JSON.stringify(values);
    const group = groups.get(key);
    if (group) group.push(i);
    else groups.set(key, [i]);
  });
  return groups;
}

export function duplicates(rows: unknown[][], keys: number[], skipNull: boolean) {
  const all = groupRows(rows, keys, skipNull);
  const groups = [...all.values()].filter((g) => g.length > 1).sort((a, b) => b.length - a.length);
  const participating = groups.reduce((n, g) => n + g.length, 0);
  return { groups, participating, distinct: all.size, extra: participating - groups.length };
}

export function compareRuns(before: unknown[][], after: unknown[][], keys: number[]) {
  const old = groupRows(before, keys),
    current = groupRows(after, keys);
  const differences: { kind: string; before?: number; after?: number; oldCount: number; newCount: number }[] = [];
  let added = 0,
    removed = 0,
    changed = 0,
    ambiguous = 0;
  for (const key of new Set([...old.keys(), ...current.keys()])) {
    const a = old.get(key) ?? [],
      b = current.get(key) ?? [];
    let kind: string;
    if (!a.length) {
      added += b.length;
      kind = "New";
    } else if (!b.length) {
      removed += a.length;
      kind = "Missing";
    } else if (a.length > 1 || b.length > 1) {
      // Repeated keys cannot identify changed records. Compare multisets without pairing arbitrary rows.
      const bag = (data: unknown[][], indices: number[]) => indices.map((i) => JSON.stringify(data[i])).sort();
      const left = bag(before, a),
        right = bag(after, b);
      if (a.length === b.length && left.every((v, i) => v === right[i])) continue;
      ambiguous++;
      kind = "Repeated key";
    } else if (JSON.stringify(before[a[0]]) !== JSON.stringify(after[b[0]])) {
      changed++;
      kind = "Changed";
    } else continue;
    differences.push({ kind, before: a[0], after: b[0], oldCount: a.length, newCount: b.length });
  }
  return { added, removed, changed, ambiguous, differences };
}

// Only convert decimal text for approximate profile statistics, keeping the original for drill-down.
export function canAggregate(value: unknown, type: string) {
  if (typeof value === "number") return true;
  if (!decimalType.test(type) || typeof value !== "string" || !decimal.test(value)) return false;
  const digits = value.replace(/[.+-]/g, "").replace(/^0+|0+$/g, "");
  return digits.length <= 15 && Math.abs(Number(value)) < 1e15;
}

export function summarize(rows: unknown[][], column: number, type: string) {
  const counts = new Map<unknown, number>();
  let nulls = 0,
    blanks = 0;
  for (const row of rows) {
    const v = row[column];
    if (v == null) {
      nulls++;
      continue;
    }
    if (typeof v === "string" && !v.trim()) blanks++;
    counts.set(v, (counts.get(v) ?? 0) + 1);
  }
  const frequencies = [...counts].sort((a, b) => b[1] - a[1]);
  const ordered = numeric(type) || temporal(type);
  const values = ordered ? [...counts.keys()].sort(comparator(type)) : [];
  const count = rows.length - nulls;
  const stats = { nulls, blanks, frequencies, distinct: counts.size, min: values[0], max: values.at(-1), count };
  const buckets: { low: unknown; high: unknown; count: number }[] = [];
  // Uniform ranges show gaps and outliers. Retain the actual endpoints for exact drill-down.
  const position = (v: unknown) => (numeric(type) ? Number(v) : Number(temporalKey(v, type) ?? NaN));
  if (values.length) {
    const min = position(stats.min),
      span = position(stats.max) - min;
    const bins = Math.min(12, values.length);
    const continuous = Number.isFinite(span) && span > 0 && values.length > bins;
    for (let i = 0; i < bins; i++) buckets.push({ low: undefined, high: undefined, count: 0 });
    values.forEach((value, i) => {
      const ratio = continuous ? (position(value) - min) / span : i / values.length;
      const slot = Number.isFinite(ratio) ? Math.min(bins - 1, Math.max(0, Math.floor(ratio * bins))) : 0;
      const bucket = buckets[slot];
      if (!bucket.count) bucket.low = value;
      bucket.high = value;
      bucket.count += counts.get(value)!;
    });
  }
  if (!numeric(type) || !count || values.some((v) => !canAggregate(v, type))) {
    return { ...stats, buckets, median: undefined, mean: undefined };
  }
  let cumulative = 0,
    mean = 0,
    median = 0;
  for (const v of values) {
    const n = counts.get(v)!;
    mean += Number(v) * (n / count);
    for (const pos of [Math.floor((count - 1) / 2), Math.floor(count / 2)]) {
      if (cumulative <= pos && pos < cumulative + n) median += Number(v) / 2;
    }
    cumulative += n;
  }
  return { ...stats, buckets, median: Number(median.toPrecision(15)), mean: Number(mean.toPrecision(8)) };
}

export const identifier = (name: string) => '"' + name.replaceAll('"', '""') + '"';
export function literal(v: unknown, type: string) {
  if (v == null) return "NULL";
  // Even a fixed-point literal can be inferred as DOUBLE at scale 38. Cast exact result values
  // with their declared scale, leaving custom filter thresholds with a different scale alone.
  const scale = decimalType.exec(type)?.[1];
  if (scale != null && typeof v === "string") {
    const parts = decimal.exec(v);
    if (parts && (parts[3]?.length ?? 0) === Number(scale)) return `CAST('${v}' AS ${type})`;
  }
  if (numeric(type) && /^[+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?$/i.test(String(v))) return String(v);
  if (typeof v === "boolean") return v ? "TRUE" : "FALSE";
  const text = "'" + String(v).replaceAll("'", "''") + "'";
  return temporal(type) ? `CAST(${text} AS ${type})` : text;
}

const symbols = {
  eq: "=",
  ne: "IS DISTINCT FROM",
  gt: ">",
  ge: ">=",
  lt: "<",
  le: "<=",
  nil: "IS NULL",
  present: "IS NOT NULL",
};
export function predicate(f: Filter, columns: QueryColumn[], expression?: string) {
  const { name, type } = columns[f.column],
    ref = expression ?? identifier(name),
    value = literal(f.value, type);
  if (f.op === "contains" || f.op === "starts")
    return `${f.op === "contains" ? "contains" : "starts_with"}(${ref}, ${value})`;
  return `${ref} ${symbols[f.op]}${f.op === "nil" || f.op === "present" ? "" : " " + value}`;
}

export function queryDraft(
  result: Result,
  filters: Filter[],
  keys: number[],
  mode: "view" | "duplicates" | "profile",
  sort: Sort[] = [],
) {
  const { columns, statements } = result;
  const source = result.sql.trim().replace(/^(?:--[^\n]*\n\s*)+/, "").replace(/;$/, "");
  if (
    !keys.length ||
    statements.length !== 1 ||
    statements[0].kind !== "read" ||
    !/^(?:SELECT|WITH|VALUES)\b/i.test(source) ||
    source.includes(";") ||
    new Set(columns.map((c) => c.name.toLowerCase())).size !== columns.length ||
    filters.some((f) => !canRepresent(columns[f.column].type, f.value))
  )
    return null;
  const ref = (c: number) => identifier(columns[c].name);
  const fields = keys.map(ref).join(", ");
  const where = filters.length ? "\nWHERE " + filters.map((f) => predicate(f, columns)).join("\n  AND ") : "";
  const from = `\nFROM (\n${source}\n) AS result${where}`;
  if (mode === "duplicates") {
    return `SELECT ${fields}, count(*) AS occurrences, count(*) - 1 AS extra_rows${from}\nGROUP BY ${fields}\nHAVING count(*) > 1\nORDER BY ${keys.length + 1} DESC;`;
  }
  if (mode === "profile") {
    return `SELECT ${fields}, count(*) AS frequency${from}\nGROUP BY ${fields}\nORDER BY 2 DESC;`;
  }
  const order = sort.map((s) => `${ref(Number(s.id))} ${s.desc ? "DESC" : "ASC"} NULLS LAST`);
  return `SELECT ${fields}${from}${order.length ? "\nORDER BY " + order.join(", ") : ""};`;
}

export function canRepresent(type: string, value: unknown) {
  if (value == null) return true;
  // Older worker results may already have rounded a different decimal to this number.
  if (decimalType.test(type) && typeof value === "number") return false;
  return (
    (numeric(type) || temporal(type) || textual(type) || type === "BOOLEAN" || type === "UUID") &&
    !String(value).endsWith("… [cut]") &&
    !String(value).includes("\0")
  );
}
