import { useEffect, useState } from "react";
import { fetchExportLayout, type ExportLayout } from "../api";
import type { Result } from "../resultData";
import { Metrics } from "./ResultAnalysis";

const bytes = (n: number) => `${n.toLocaleString()} B`;

export function ExportComparison({ before, result }: { before: Result; result: Result }) {
  const [inspect, setInspect] = useState(false);
  const [layouts, setLayouts] = useState<ExportLayout[]>();
  const [error, setError] = useState("");
  useEffect(() => {
    if (!inspect || layouts) return;
    const controller = new AbortController();
    Promise.all([before.id, result.id].map((id) => fetchExportLayout(id, null, controller.signal)))
      .then((data) => {
        if (!controller.signal.aborted) setLayouts(data);
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(err.message);
      });
    return () => controller.abort();
  }, [inspect, layouts, before.id, result.id]);
  return (
    <details onToggle={(e) => setInspect(e.currentTarget.open)}>
      <summary>Compare Parquet exports</summary>
      <p className="hint">Generated from each run’s loaded rows. These sizes describe the downloads only.</p>
      {error ? (
        <p role="alert">{error}</p>
      ) : !layouts ? (
        <p role="status">Reading export metadata…</p>
      ) : (
        <table className="result-summary">
          <thead>
            <tr>
              <th>Run</th>
              <th>Size</th>
              <th>Row groups</th>
              <th>Column chunks</th>
            </tr>
          </thead>
          <tbody>
            {layouts.map((layout, i) => (
              <tr key={i}>
                <th>{i ? "Current" : "Baseline"}</th>
                <td>{bytes(layout.bytes)}</td>
                <td>{layout.groups.length}</td>
                <td>{layout.groups.reduce((n, g) => n + g.chunks.length, 0)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </details>
  );
}

export function StorageInspector({
  result,
  row,
  column,
  hidden,
  onBack,
}: {
  result: Result;
  row: number | null;
  column: number;
  hidden: number[];
  onBack: () => void;
}) {
  const [sort, setSort] = useState<number | null>(null);
  const [layout, setLayout] = useState<ExportLayout>();
  const [original, setOriginal] = useState<ExportLayout>();
  const [error, setError] = useState("");
  const [pick, setPick] = useState<{ group: number; field: number }>();
  const [visibleOnly, setVisibleOnly] = useState(false);

  useEffect(() => {
    if (sort === null && original) {
      setLayout(original);
      return;
    }
    const controller = new AbortController();
    fetchExportLayout(result.id, sort, controller.signal)
      .then((data) => {
        if (controller.signal.aborted) return;
        setLayout(data);
        if (sort === null) setOriginal(data);
      })
      .catch((err) => {
        if (!controller.signal.aborted) setError(err.message || "Could not inspect the Parquet export.");
      });
    return () => controller.abort();
  }, [result.id, sort, original]);

  const groups = layout?.groups ?? [];
  let end = 0;
  const anchor = row == null || sort != null ? -1 : groups.findIndex((g) => (end += g.rows) > row);
  const group = pick?.group ?? Math.max(0, anchor),
    field = pick?.field ?? column;
  const chunk = groups[group]?.chunks[field];
  const chunks = groups.flatMap((g) => g.chunks);
  const largest = chunks.reduce((n, c) => Math.max(n, c.bytes), 1);
  const projected = chunks.reduce((sum, c) => sum + (visibleOnly && hidden.includes(c.column) ? 0 : c.bytes), 0);
  return (
    <div className="result-analysis result-stack">
      <div className="result-tools">
        <button className="result-link" onClick={onBack}>
          ← Results
        </button>
        <h3>Parquet export</h3>
        <label>
          Layout{" "}
          <select
            value={sort ?? ""}
            disabled={!original}
            onChange={(e) => {
              setSort(e.target.value === "" ? null : Number(e.target.value));
              setLayout(undefined);
              setError("");
              setPick(undefined);
            }}
          >
            <option value="">Original export</option>
            {result.columns.map((c, i) => (
              <option key={i} value={i}>
                Experiment · Sort by {c.name}
              </option>
            ))}
          </select>
        </label>
      </div>
      <p className="hint">
        Generated from all {result.rows.length} loaded rows. Source Iceberg files can have a different layout.
        {sort != null && " This temporary copy uses a target of 2,048 rows per group. The download stays unchanged."}
      </p>
      {error ? (
        <p role="alert">{error}</p>
      ) : !layout ? (
        <p role="status">Reading Parquet metadata…</p>
      ) : (
        <>
          <Metrics
            items={[
              ["File size", bytes(layout.bytes)],
              ["Row groups", groups.length],
              ["Projected chunks", bytes(projected)],
              ...(sort !== null && original ? [["Original size", bytes(original.bytes)] as [string, string]] : []),
            ]}
          />
          {hidden.length > 0 && (
            <label className="result-check">
              <input type="checkbox" checked={visibleOnly} onChange={(e) => setVisibleOnly(e.target.checked)} />
              Count only visible columns in projected bytes
            </label>
          )}
          {chunk ? (
            <>
              <div className="result-tools">
                <strong>
                  {result.columns[field].name} · Group {group + 1}
                </strong>
                <span>
                  {groups[group].rows} rows · {chunk.type} · {chunk.codec} · {bytes(chunk.bytes)} compressed of{" "}
                  {bytes(chunk.uncompressed)}
                </span>
              </div>
              <div className="chunk-stats">
                Min <code>{chunk.min ?? "—"}</code> · Max <code>{chunk.max ?? "—"}</code> · NULL {chunk.nulls ?? "—"}
              </div>
              {anchor >= 0 && (
                <button className="result-link" onClick={() => setPick(undefined)}>
                  ◆ Selected cell · {result.columns[column].name} · export row {row! + 1} · group {anchor + 1}
                </button>
              )}
              <table className="result-summary chunk-map">
                <caption>
                  Compressed bytes by column and row group. Select a chunk to inspect its bounds. Sizes exclude footer
                  data.
                </caption>
                <thead>
                  <tr>
                    <th>Column</th>
                    {groups.map((_, g) => (
                      <th key={g}>Group {g + 1}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {result.columns.map((c, i) => (
                    <tr key={i}>
                      <th scope="row">{c.name}</th>
                      {groups.map((g, j) => (
                        <td key={j}>
                          <button
                            aria-pressed={field === i && group === j}
                            className={visibleOnly && hidden.includes(i) ? "excluded" : ""}
                            aria-label={`${c.name}, group ${j + 1}, ${bytes(g.chunks[i].bytes)}`}
                            onClick={() => setPick({ field: i, group: j })}
                          >
                            <i style={{ width: `${(g.chunks[i].bytes * 100) / largest}%` }} />
                            <span>
                              {j === anchor && i === column && "◆ "}
                              {bytes(g.chunks[i].bytes)}
                            </span>
                          </button>
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </>
          ) : (
            <p className="hint">This export has no row groups.</p>
          )}
        </>
      )}
    </div>
  );
}
