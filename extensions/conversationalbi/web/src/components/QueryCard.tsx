import { formatAsOf } from "../results";
import { Notice } from "./Notice";

// How a governed query shows up in the chat: what was asked, how it was joined, and the SQL that ran.
// The card renders while the agent still streams the arguments, so any part of them can be missing.
type Dimension = { field?: string; via?: string[]; grain?: string | null };
type Filter = { field?: string | null; metric?: string | null; op?: string; value?: unknown };
export type QueryParameters = { metrics?: string[]; dimensions?: Dimension[]; filters?: Filter[]; limit?: number };

type QueryOutcome = {
  resultId?: string;
  rowCount?: number;
  truncated?: boolean;
  dataAsOf?: string | null;
  sql?: string;
  joinPaths?: Record<string, string[]>;
  metrics?: { name: string; definition: string }[];
  error?: string;
  code?: string;
  detail?: { options?: string[][] };
};

function parse(result?: string): QueryOutcome | undefined {
  if (!result) return undefined;
  try {
    return JSON.parse(result) as QueryOutcome;
  } catch {
    return { error: result };
  }
}

function filterText(f: Filter) {
  const value = Array.isArray(f.value) ? f.value.join(", ") : f.value === undefined || f.value === null ? "" : String(f.value);
  return [f.field ?? f.metric, typeof f.op === "string" ? f.op.replaceAll("_", " ") : "", value].filter(Boolean).join(" ");
}

const rows = (n: number) => `${n} ${n === 1 ? "row" : "rows"}`;

export function QueryCard({ status, parameters, result }: { status: string; parameters: QueryParameters; result?: string }) {
  const outcome = parse(result);
  const running = status !== "complete";
  const asOf = formatAsOf(outcome?.dataAsOf);
  return (
    <section className="query-card">
      <header className="result-head">
        <div className="result-heading">
          <h3 className="query-title">{outcome?.error ? "The query failed" : "Query"}</h3>
          {outcome?.rowCount !== undefined && (
            <p className="chart-subtitle">
              {rows(outcome.rowCount)}{outcome.truncated ? ", truncated" : ""}{asOf && ` · Data as of ${asOf}`}
            </p>
          )}
        </div>
      </header>
      <div className="chips">
        {(parameters.metrics ?? []).map((m) => <span key={m} className="chip metric"><span className="mono">{m}</span></span>)}
        {(parameters.dimensions ?? []).map((d, i) => (
          <span key={`${d.field}-${i}`} className="chip">
            {/* One span: the chip is a flex row, which would put a gap before the comma. */}
            <span>By <span className="mono">{d.field}</span>{typeof d.grain === "string" && d.grain ? `, per ${d.grain}` : ""}</span>
          </span>
        ))}
        {(parameters.filters ?? []).map((f, i) => <span key={i} className="chip quiet">Where {filterText(f)}</span>)}
      </div>
      {running && <p className="loading">Running the query…</p>}
      {outcome?.error && (
        <Notice error>
          {outcome.error}
          {outcome.detail?.options && <> Options: {outcome.detail.options.map((o) => o.join(" → ")).join("; ")}.</>}
          {outcome.code && <> <span className="tag">{outcome.code}</span></>}
        </Notice>
      )}
      {outcome?.joinPaths && Object.keys(outcome.joinPaths).length > 0 && (
        <dl className="facts">
          {Object.entries(outcome.joinPaths).map(([field, path]) => (
            <div key={field}>
              <dt className="mono">{field}</dt>
              <dd>{Array.isArray(path) && path.length ? path.join(" → ") : "Same dataset"}</dd>
            </div>
          ))}
        </dl>
      )}
      {outcome?.metrics?.map((m) => (
        <p key={m.name} className="hint"><span className="mono">{m.name}</span>: {m.definition}</p>
      ))}
      {outcome?.sql && (
        <details>
          <summary>Show the SQL</summary>
          <pre>{outcome.sql}</pre>
        </details>
      )}
    </section>
  );
}
