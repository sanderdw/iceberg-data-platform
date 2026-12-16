import { useMemo, useState } from "react";
import {
  canAggregate,
  compareRuns,
  display,
  duplicates,
  equality,
  numeric,
  ordinals,
  queryDraft,
  summarize,
  temporal,
  type Filter,
  type Result,
} from "../resultData";
import { Icon } from "./Icon";

type DraftProps = { sql: string | null; onOpen: (sql: string) => void; open?: boolean };
export function SqlDraft({ sql, onOpen, open }: DraftProps) {
  return (
    <details className="result-draft" open={open}>
      <summary>Preview SQL</summary>
      {sql ? (
        <>
          <pre className="view-sql-box">{sql}</pre>
          <div className="result-tools">
            <span className="hint">
              Runs over the original query before the portal row cap. Explicit limits remain.
            </span>
            <button className="button small quiet" onClick={() => onOpen(sql)}>
              Open in new worksheet
            </button>
          </div>
        </>
      ) : (
        <p className="hint">
          A draft needs a single SELECT with unique output names and representable values. Your view remains local.
        </p>
      )}
    </details>
  );
}

export function Metrics({ items }: { items: [string, unknown][] }) {
  return (
    <dl className="result-metrics" aria-live="polite">
      {items.map(([name, value]) => (
        <div key={name}>
          <dt>{name}</dt>
          <dd>{display(value)}</dd>
        </div>
      ))}
    </dl>
  );
}

export function ColumnPicker({
  result,
  order,
  hidden,
  keys,
  onKeys,
  legend,
}: {
  result: Result;
  order: number[];
  hidden: number[];
  keys: number[];
  onKeys: (keys: number[]) => void;
  legend: string;
}) {
  return (
    <fieldset className="key-picker">
      <legend>
        {legend} · {keys.length === order.length ? "All columns" : `${keys.length} of ${order.length} columns`}
      </legend>
      <div className="result-tools">
        {order.map((i) => (
          <label key={i}>
            <input
              type="checkbox"
              checked={keys.includes(i)}
              onChange={(e) => onKeys(order.filter((c) => (c === i ? e.target.checked : keys.includes(c))))}
            />
            {result.columns[i].name}
            {hidden.includes(i) && <small>hidden</small>}
          </label>
        ))}
        <button className="result-link" onClick={() => onKeys(order)}>
          All columns
        </button>
        <button className="result-link" onClick={() => onKeys([])}>
          Clear
        </button>
      </div>
    </fieldset>
  );
}

function Bar({ n, max }: { n: number; max: number }) {
  return (
    <span className="result-bar" aria-hidden="true">
      <i style={{ width: `${(n * 100) / max}%` }} />
    </span>
  );
}

type AnalysisProps = {
  result: Result;
  rows: unknown[][];
  filters: Filter[];
  order: number[];
  hidden: number[];
  show: (filters: Filter[]) => void;
  onOpen: DraftProps["onOpen"];
};

export function Profile({
  result,
  rows,
  order,
  hidden,
  filters,
  show,
  onOpen,
  field,
  onField,
  findDuplicates,
}: AnalysisProps & {
  field: number | null;
  onField: (field: number | null) => void;
  findDuplicates: () => void;
}) {
  const { columns } = result;
  const [search, setSearch] = useState("");
  const [selectedMeasure, setMeasure] = useState(-1);
  const [limit, setLimit] = useState(30);
  const profiles = useMemo(
    () => columns.map((col, i) => (field == null || i === field ? summarize(rows, i, col.type) : null)),
    [columns, rows, field],
  );
  const candidates = useMemo(
    () =>
      field == null
        ? []
        : order.filter(
            (c) =>
              c !== field &&
              numeric(columns[c].type) &&
              rows.some((r) => r[c] != null) &&
              rows.every((r) => r[c] == null || canAggregate(r[c], columns[c].type)),
          ),
    [columns, rows, order, field],
  );
  const measure = candidates.includes(selectedMeasure) ? selectedMeasure : -1;
  const measures = useMemo(() => {
    const groups = new Map<unknown, { total: number; count: number; max: number | string }>();
    if (measure < 0 || field == null) return groups;
    for (const row of rows) {
      const n = row[measure];
      if (typeof n !== "number" && typeof n !== "string") continue;
      const group = groups.get(row[field]) ?? { total: 0, count: 0, max: n };
      group.total += Number(n);
      group.count++;
      if (Number(n) > Number(group.max)) group.max = n;
      groups.set(row[field], group);
    }
    return groups;
  }, [measure, field, rows]);
  const renderNull = (c: number, n: number) =>
    n ? (
      <button
        className="result-link"
        aria-label={`Show ${n} NULL values for ${columns[c].name}`}
        onClick={() => show([equality(c, null)])}
      >
        {n}
      </button>
    ) : (
      0
    );
  if (field == null) {
    return (
      <>
        <div className="result-tools">
          <input
            type="search"
            aria-label="Search column profiles"
            placeholder="Find column or type"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
          />
          <span className="hint">Distinct excludes NULL. Hidden fields are included.</span>
          <button className="button quiet small" onClick={findDuplicates}>
            Find duplicates
          </button>
        </div>
        <table className="result-summary">
          <thead>
            <tr>
              <th>Column</th>
              <th>Distinct</th>
              <th>NULL</th>
              <th>Distribution</th>
              <th>Range or most frequent</th>
            </tr>
          </thead>
          <tbody>
            {order
              .filter((c) => `${columns[c].name} ${columns[c].type}`.toLowerCase().includes(search.toLowerCase()))
              .map((c) => {
                const s = profiles[c]!;
                const bins = s.buckets.length
                  ? s.buckets.map((b) => b.count)
                  : s.frequencies.slice(0, 12).map((f) => f[1]);
                const max = Math.max(...bins, 1);
                return (
                  <tr key={c}>
                    <th scope="row">
                      <button className="result-link" onClick={() => onField(c)}>
                        {columns[c].name}
                      </button>
                      <small>
                        {columns[c].type}
                        {hidden.includes(c) && " · hidden"}
                      </small>
                    </th>
                    <td>{s.distinct}</td>
                    <td>{renderNull(c, s.nulls)}</td>
                    <td>
                      <div className="result-spark" aria-hidden="true">
                        {bins.map((n, i) => (
                          <i key={i} style={{ height: `${(n * 100) / max}%` }} />
                        ))}
                      </div>
                    </td>
                    <td>
                      {!s.count
                        ? "—"
                        : s.buckets.length
                          ? `${display(s.min)} – ${display(s.max)}`
                          : `${display(s.frequencies[0][0])} · ${s.frequencies[0][1]}`}
                    </td>
                  </tr>
                );
              })}
          </tbody>
        </table>
      </>
    );
  }
  const s = profiles[field]!,
    col = columns[field];
  const metrics: [string, unknown][] = [
    ["Distinct", s.distinct],
    ["NULL", s.nulls],
  ];
  if (s.count && (numeric(col.type) || temporal(col.type))) metrics.push(["Min", s.min], ["Max", s.max]);
  if (s.mean != null) metrics.push(["Mean", s.mean], ["Median", s.median]);
  if (!s.buckets.length) metrics.push(["Blank", s.blanks]);
  const peak = Math.max(1, ...s.buckets.map((b) => b.count));
  return (
    <>
      <div className="result-tools">
        <button className="result-link" onClick={() => onField(null)}>
          ← All columns
        </button>
        <select
          aria-label="Profile column"
          value={field}
          onChange={(e) => {
            setMeasure(-1);
            onField(Number(e.target.value));
          }}
        >
          {order.map((c) => (
            <option key={c} value={c}>
              {columns[c].name} · {columns[c].type}
            </option>
          ))}
        </select>
        <button className="button small quiet" onClick={findDuplicates}>
          Find duplicates
        </button>
        {s.nulls > 0 && (
          <button className="result-link" onClick={() => show([equality(field, null)])}>
            View NULL rows
          </button>
        )}
      </div>
      <Metrics items={metrics} />
      {s.buckets.length > 0 && (
        <div className="result-histogram" aria-label="Counts by ordered value range">
          {s.buckets.map(({ low, high, count }, i) => {
            if (!count)
              return (
                <button key={i} disabled aria-label="Empty range">
                  <span>0</span>
                  <small>–</small>
                </button>
              );
            const label = low === high ? display(low) : `${display(low)} – ${display(high)}`;
            const tick =
              temporal(col.type) && String(s.min).slice(0, 10) === String(s.max).slice(0, 10)
                ? display(low).split("T").at(-1)?.slice(0, 5)
                : display(low);
            return (
              <button
                key={i}
                title={`${label} · ${count} rows`}
                aria-label={`${label}, ${count} rows`}
                onClick={() =>
                  show(
                    low === high
                      ? [equality(field, low)]
                      : [
                          { column: field, op: "ge", value: low },
                          { column: field, op: "le", value: high },
                        ],
                  )
                }
              >
                <span>{count}</span>
                <i style={{ height: `${(count * 65) / peak}%` }} />
                <small>{tick}</small>
              </button>
            );
          })}
        </div>
      )}
      <div className="result-tools">
        <strong>Values by frequency</strong>
        {candidates.length > 0 && (
          <label>
            Measure{" "}
            <select value={measure} onChange={(e) => setMeasure(Number(e.target.value))}>
              <option value="-1">Count only</option>
              {candidates.map((c) => (
                <option key={c} value={c}>
                  {columns[c].name}
                </option>
              ))}
            </select>
          </label>
        )}
      </div>
      <table className="result-summary">
        <thead>
          <tr>
            <th>{col.name}</th>
            <th>Rows</th>
            <th>Share</th>
            {measure >= 0 && (
              <>
                <th>Mean</th>
                <th>Max</th>
              </>
            )}
          </tr>
        </thead>
        <tbody>
          {s.frequencies.slice(0, limit).map(([v, n], i) => {
            const group = measures.get(v);
            return (
              <tr key={i}>
                <th scope="row">
                  <button className="result-link" onClick={() => show([equality(field, v)])}>
                    {display(v)}
                  </button>
                </th>
                <td>
                  <Bar n={n} max={s.frequencies[0][1]} /> {n}
                </td>
                <td>{+((100 * n) / rows.length).toFixed(2)}%</td>
                {measure >= 0 && (
                  <>
                    <td>{group ? +(group.total / group.count).toPrecision(8) : "—"}</td>
                    <td>
                      {group ? (
                        <button
                          className="result-link"
                          onClick={() => show([equality(field, v), equality(measure, group.max)])}
                        >
                          {group.max}
                        </button>
                      ) : (
                        "—"
                      )}
                    </td>
                  </>
                )}
              </tr>
            );
          })}
        </tbody>
      </table>
      {!s.count && <p className="hint">{rows.length ? "Every value is NULL." : "No rows in this selection."}</p>}
      {limit < s.distinct && (
        <button className="result-link" onClick={() => setLimit(limit + 50)}>
          Show more values
        </button>
      )}
      <SqlDraft sql={queryDraft(result, filters, [field], "profile")} onOpen={onOpen} />
    </>
  );
}

export function DuplicateReport({
  result,
  rows,
  order,
  hidden,
  filters,
  show,
  onOpen,
  keys,
  onKeys,
  skip,
  onSkip,
}: AnalysisProps & {
  keys: number[];
  onKeys: (keys: number[]) => void;
  skip: boolean;
  onSkip: (value: boolean) => void;
}) {
  const [limit, setLimit] = useState(30);
  const { groups, participating, distinct, extra } = useMemo(() => duplicates(rows, keys, skip), [rows, keys, skip]);
  const notNull: Filter[] = skip ? keys.map((column) => ({ column, op: "present" })) : [];
  return (
    <>
      <ColumnPicker {...{ result, order, hidden, keys, onKeys }} legend="Match rows on" />
      <label className="result-check">
        <input type="checkbox" checked={skip} onChange={(e) => onSkip(e.target.checked)} />
        Skip rows with NULL in a selected column
      </label>
      {!keys.length ? (
        <p className="hint">Select at least one column.</p>
      ) : (
        <>
          <Metrics
            items={[
              ["Repeated groups", groups.length],
              ["Rows in groups", participating],
              ["Extra rows", extra],
            ]}
          />
          <p className="hint">
            {!distinct
              ? "No rows to check."
              : !groups.length
                ? `No duplicates in ${distinct} checked rows. Try selecting fewer columns.`
                : `${distinct} distinct combinations in ${distinct + extra} checked rows. Each match after the first in a group counts as an extra row.`}
          </p>
          {groups.length > 0 && (
            <table className="result-summary">
              <thead>
                <tr>
                  {keys.map((c) => (
                    <th key={c}>{result.columns[c].name}</th>
                  ))}
                  <th>Rows</th>
                  <th>Extra</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {groups.slice(0, limit).map((group) => {
                  const row = rows[group[0]];
                  return (
                    <tr key={group[0]}>
                      {keys.map((c) => (
                        <td key={c}>{display(row[c])}</td>
                      ))}
                      <td>
                        <Bar n={group.length} max={groups[0].length} /> {group.length}
                      </td>
                      <td>{group.length - 1}</td>
                      <td>
                        <button className="result-link" onClick={() => show(keys.map((c) => equality(c, row[c])))}>
                          View rows <Icon kind="arrow" />
                        </button>
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          {groups.length > limit && (
            <button className="result-link" onClick={() => setLimit(limit + 50)}>
              Show more groups
            </button>
          )}
          <SqlDraft sql={queryDraft(result, [...filters, ...notNull], keys, "duplicates")} onOpen={onOpen} />
        </>
      )}
    </>
  );
}

export function RunComparison({
  result,
  before,
  order,
  hidden,
}: {
  result: Result;
  before: Result;
  order: number[];
  hidden: number[];
}) {
  const [keys, setKeys] = useState(() => ordinals(result.columns));
  const compatible = JSON.stringify(result.columns) === JSON.stringify(before.columns);
  const [limit, setLimit] = useState(30);
  const diff = useMemo(
    () => (compatible ? compareRuns(before.rows, result.rows, keys) : null),
    [before, result, keys, compatible],
  );
  return (
    <>
      <div className="result-tools">
        {[before, result].map((run, i) => (
          <details key={run.id}>
            <summary>
              {i ? "Current" : "Baseline"} · {run.rows.length} rows · {new Date(run.startedAt).toLocaleString()}
            </summary>
            <pre className="view-sql-box">{run.sql}</pre>
          </details>
        ))}
      </div>
      {(before.truncated || result.truncated) && (
        <p className="hint">At least one result was truncated. Differences apply only to loaded rows.</p>
      )}
      {diff ? (
        <>
          <ColumnPicker {...{ result, order, hidden, keys }} onKeys={setKeys} legend="Match runs on" />
          {!keys.length ? (
            <p className="hint">Select at least one key column.</p>
          ) : (
            <>
              <Metrics
                items={[
                  ["New", diff.added],
                  ["Missing", diff.removed],
                  ["Changed", diff.changed],
                  ["Differing repeated keys", diff.ambiguous],
                ]}
              />
              {diff.differences.length === 0 ? (
                <p>All loaded rows match, regardless of order.</p>
              ) : (
                <table className="result-summary">
                  <thead>
                    <tr>
                      <th>Difference</th>
                      <th>Key</th>
                      <th>Baseline → Current</th>
                    </tr>
                  </thead>
                  <tbody>
                    {diff.differences.slice(0, limit).map((d, i) => {
                      const old = d.before == null ? null : before.rows[d.before],
                        now = d.after == null ? null : result.rows[d.after];
                      return (
                        <tr key={i}>
                          <th>{d.kind}</th>
                          <td>{keys.map((c) => display((now ?? old!)[c])).join(" · ")}</td>
                          <td>
                            {d.kind === "Changed"
                              ? order
                                  .filter((c) => old![c] !== now![c])
                                  .map((c) => (
                                    <div key={c}>
                                      {result.columns[c].name} · <del>{display(old![c])}</del> → {display(now![c])}
                                    </div>
                                  ))
                              : `${d.oldCount} → ${d.newCount} rows`}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              )}
              {limit < diff.differences.length && (
                <button className="result-link" onClick={() => setLimit(limit + 50)}>
                  Show more differences
                </button>
              )}
              <p className="hint">
                Use a unique key to see changed values. For repeated keys, the comparison checks all values and shows
                group counts.
              </p>
            </>
          )}
        </>
      ) : (
        <p className="hint">The column names, order or types differ. Choose runs with matching output columns.</p>
      )}
    </>
  );
}
