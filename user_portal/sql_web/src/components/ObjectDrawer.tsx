import { useEffect } from "react";
import type { ObjectDetails } from "../api";
import { qualifiedRef } from "./CatalogTree";

export function ObjectDrawer({
  expert,
  onPreview,
  onBuild,
  details,
  loading,
  error,
  onClose,
  onRunSql,
  onInsertSql,
}: {
  expert: boolean;
  onPreview: () => void;
  onBuild: () => void;
  details: ObjectDetails | null;
  loading: boolean;
  error: string | null;
  onClose: () => void;
  onRunSql: (sql: string, dbName?: string) => void;
  onInsertSql: (sql: string) => void;
}) {
  const open = Boolean(loading || details || error);

  useEffect(() => {
    if (!open) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [open, onClose]);

  if (!open) return null;

  const qref = details ? qualifiedRef(details.databaseName, details.namespace, details.name) : "";

  return (
    <>
      <div className="drawer-backdrop object-drawer-backdrop" aria-hidden="true" onClick={onClose} />
      <aside className="object-drawer" aria-label="Object details">
        <div className="drawer-header">
          <div>
            <p className="eyebrow">
              {details
                ? `${details.kind === "view" ? "Iceberg View" : "Iceberg Table"}${details.shared ? " · Shared" : ""}`
                : "Inspecting"}
            </p>
            <h3>{details ? `${details.namespace.join(".")}.${details.name}` : "Loading…"}</h3>
          </div>
          <button type="button" className="button quiet small" onClick={onClose}>
            Close
          </button>
        </div>

        {loading && <p className="hint pad">Loading metadata…</p>}
        {error && <div className="alert error">{error}</div>}

        {details && (
          <div className="drawer-body">
            <div className="drawer-actions">
              <button type="button" className="button primary small" onClick={onPreview}>
                Preview 100 rows
              </button>
              <button type="button" className="button quiet small" onClick={onBuild}>
                Build query
              </button>
              <button type="button" className="button quiet small" onClick={() => onInsertSql(qref)}>
                Insert name
              </button>
              {details.kind === "table" && (
                <button
                  type="button"
                  className="button quiet small"
                  onClick={() =>
                    onInsertSql(
                      `SELECT\n  ${details.columns.map((c) => c.name).join(",\n  ")}\nFROM ${qref}\nLIMIT 100;\n`,
                    )
                  }
                >
                  SELECT template
                </button>
              )}
            </div>

            {details.description && <p className="drawer-desc">{details.description}</p>}

            {details.producer && (
              <div className="drawer-section">
                <h4>Produced by</h4>
                <p className="hint">
                  <strong>{details.producer.name}</strong>
                  {details.producer.node ? ` · ${details.producer.node}` : ""}
                  {details.producer.runAt ? ` · ${details.producer.runAt}` : ""}
                </p>
                {details.producer.sourceSystem && (
                  <p className="hint">
                    Source system: {details.producer.sourceSystem.type} · {details.producer.sourceSystem.name}
                  </p>
                )}
              </div>
            )}

            <div className="drawer-section">
              <h4>Columns ({details.columns.length})</h4>
              <table className="meta-table">
                <thead>
                  <tr>
                    <th>Name</th>
                    <th>Type</th>
                    <th>Null</th>
                  </tr>
                </thead>
                <tbody>
                  {details.columns.map((col) => (
                    <tr key={col.name}>
                      <td className="mono">{col.name}</td>
                      <td className="mono muted">{col.type}</td>
                      <td className="muted">{col.nullable ? "yes" : "no"}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>

            {details.viewSql && (
              <div className="drawer-section">
                <div className="drawer-section-head">
                  <h4>
                    View SQL ({details.viewDialect || "sql"}, v{details.viewVersion ?? 1})
                  </h4>
                  <button
                    type="button"
                    className="button quiet small"
                    onClick={() => onInsertSql(`CREATE OR REPLACE VIEW ${qref} AS\n${details.viewSql};\n`)}
                  >
                    Edit view SQL
                  </button>
                </div>
                <pre className="view-sql-box">{details.viewSql}</pre>
              </div>
            )}

            {expert && details.refs.length > 0 && (
              <div className="drawer-section">
                <h4>Branches & Tags ({details.refs.length})</h4>
                <div className="chip-row">
                  {details.refs.map((r) => (
                    <span className="chip" key={r.name}>
                      {r.type}: {r.name}
                    </span>
                  ))}
                </div>
              </div>
            )}

            {expert && details.snapshots.length > 0 && (
              <div className="drawer-section">
                <h4>Snapshots ({details.snapshots.length})</h4>
                <div className="snapshot-list">
                  {details.snapshots.slice(0, 12).map((snap) => (
                    <div className="snapshot-item" key={snap.id}>
                      <div>
                        <div className="mono tiny">
                          {snap.id} {snap.current && <span className="chip small-chip">current</span>}
                        </div>
                        <div className="hint tiny">
                          {snap.operation || "commit"}
                          {snap.rowCount !== null ? ` · ${snap.rowCount} rows` : ""}
                          {snap.dataFiles != null && ` · ${snap.dataFiles} data files`}
                          {snap.deleteFiles != null && ` · ${snap.deleteFiles} delete files`}
                          {snap.fileBytes != null && ` · ${snap.fileBytes} bytes`}
                          {snap.timestampMs ? ` · ${new Date(snap.timestampMs).toISOString().slice(0, 19)}Z` : ""}
                        </div>
                      </div>
                      <button
                        type="button"
                        className="button quiet small"
                        onClick={() =>
                          onRunSql(
                            `SELECT *\nFROM ${qref} AT (VERSION => ${snap.id})\nLIMIT 100;\n`,
                            details.databaseName,
                          )
                        }
                      >
                        Time travel
                      </button>
                    </div>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}
      </aside>
    </>
  );
}
