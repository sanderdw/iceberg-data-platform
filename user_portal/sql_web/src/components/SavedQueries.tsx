import { useState } from "react";
import type { SavedQuery } from "../api";

export function SavedQueries({
  queries,
  loading,
  canWrite,
  onRefresh,
  onOpen,
  onDelete,
}: {
  queries: SavedQuery[];
  loading: boolean;
  canWrite: boolean;
  onRefresh: () => void;
  onOpen: (q: SavedQuery) => void;
  onDelete: (id: string, confirmName: string) => Promise<void>;
}) {
  const [deleting, setDeleting] = useState<SavedQuery | null>(null);
  const [confirmInput, setConfirmInput] = useState("");
  const [error, setError] = useState<string | null>(null);

  return (
    <section className="list-page">
      <div className="list-header">
        <div>
          <p className="eyebrow">Shared with team</p>
          <h1>Saved queries</h1>
        </div>
        <button type="button" className="button quiet" onClick={onRefresh} disabled={loading}>
          {loading ? "Refreshing…" : "Refresh"}
        </button>
      </div>
      {error && <div className="alert error">{error}</div>}
      {queries.length === 0 && !loading && (
        <div className="card empty-card">
          <h3>No saved queries yet</h3>
          <p className="hint">Save any worksheet from the Workbench toolbar to share it with your team.</p>
        </div>
      )}
      <div className="saved-grid">
        {queries.map((q) => (
          <article className="card saved-card" key={q.id}>
            <div className="saved-card-head">
              <div>
                <h3>
                  {q.name} {q.builder && <span className="chip small-chip">Visual</span>}
                </h3>
                <p className="hint tiny">
                  Updated by {q.updatedBy} · {q.updatedAt.slice(0, 19).replace("T", " ")} UTC
                  {q.defaultDatabase ? ` · default DB: ${q.defaultDatabase}` : ""}
                </p>
              </div>
              <div className="saved-card-actions">
                <button type="button" className="button primary small" onClick={() => onOpen(q)}>
                  Open in tab
                </button>
                {canWrite && (
                  <button
                    type="button"
                    className="button ghost small"
                    onClick={() => {
                      setDeleting(q);
                      setConfirmInput("");
                      setError(null);
                    }}
                  >
                    Delete
                  </button>
                )}
              </div>
            </div>
            {q.description && <p className="hint">{q.description}</p>}
            <pre className="saved-preview">{q.sql.slice(0, 400)}</pre>
          </article>
        ))}
      </div>

      {deleting && (
        <div className="modal-backdrop">
          <div className="modal-card card" role="dialog" aria-label="Delete saved query">
            <h3>Delete &ldquo;{deleting.name}&rdquo;?</h3>
            <p className="hint">
              Type the exact query name <code>{deleting.name}</code> to remove it for the whole team.
            </p>
            <input
              type="text"
              value={confirmInput}
              onChange={(e) => setConfirmInput(e.target.value)}
              placeholder={deleting.name}
              autoFocus
            />
            <div className="modal-actions">
              <button type="button" className="button ghost" onClick={() => setDeleting(null)}>
                Cancel
              </button>
              <button
                type="button"
                className="button danger primary"
                disabled={confirmInput !== deleting.name}
                onClick={async () => {
                  try {
                    await onDelete(deleting.id, confirmInput);
                    setDeleting(null);
                  } catch (err) {
                    setError(err instanceof Error ? err.message : "Delete failed.");
                  }
                }}
              >
                Delete query
              </button>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
