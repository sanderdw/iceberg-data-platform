import type { QueryRun } from "../api";

export function QueryHistory({
  queries,
  loading,
  onRefresh,
  onOpen,
}: {
  queries: QueryRun[];
  loading: boolean;
  onRefresh: () => void;
  onOpen: (q: QueryRun) => void;
}) {
  return (
    <section className="list-page">
      <div className="list-header">
        <div>
          <p className="eyebrow">Your executions</p>
          <h2>Query history</h2>
        </div>
        <button type="button" className="button quiet" onClick={onRefresh} disabled={loading}>
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>
      {queries.length === 0 && !loading && (
        <div className="card empty-card">
          <h3>No queries run yet</h3>
          <p className="hint">Your recent executions in this team and environment will appear here.</p>
        </div>
      )}
      <div className="history-list">
        {queries.map((q) => (
          <article className="card history-row" key={q.id}>
            <div className="history-top">
              <div className="history-badges">
                <span className={`status-pill ${q.status === "success" ? "on" : "fail"}`}>{q.status}</span>
                <span className="chip small-chip">{q.mode === "write" ? "Write" : "Read-only"}</span>
                <span className="hint mono tiny">{(q.startedAt || "").slice(0, 19).replace("T", " ")} UTC</span>
                {q.durationMs !== null && <span className="hint mono tiny">{q.durationMs} ms</span>}
                <span className="hint tiny">{q.rowCount} rows</span>
              </div>
              <button type="button" className="button quiet small" onClick={() => onOpen(q)}>
                Open in tab
              </button>
            </div>
            <pre className="history-sql">{q.sql.slice(0, 500)}</pre>
            {q.error && <p className="history-err">{q.error}</p>}
          </article>
        ))}
      </div>
    </section>
  );
}
