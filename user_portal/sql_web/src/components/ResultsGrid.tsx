import {
  createColumnHelper,
  createSortedRowModel,
  flexRender,
  rowSortingFeature,
  sortFns,
  tableFeatures,
  useTable,
  type SortingState,
} from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useMemo, useRef, useState } from "react";
import { exportQueryUrl, type QueryColumn, type QueryRun } from "../api";

// Matches user_portal/public/catalog.js numeric type detection & long-value threshold.
const NUMERIC_TYPE = /^(U?(TINY|SMALL|BIG|HUGE)?INT(EGER)?|FLOAT|DOUBLE|REAL|DECIMAL(\(\d+,\d+\))?|NUMERIC)/i;
const LONG_VALUE = 48;
const features = tableFeatures({ rowSortingFeature, sortedRowModel: createSortedRowModel(), sortFns });

export function ResultsGrid({
  result,
  running,
}: {
  result: QueryRun | null;
  running: boolean;
}) {
  const [tab, setTab] = useState<"results" | "messages">("results");
  const [sorting, setSorting] = useState<SortingState>([]);
  const [inspectCell, setInspectCell] = useState<{ column: QueryColumn; value: string } | null>(null);
  const [copied, setCopied] = useState(false);
  const scrollRef = useRef<HTMLDivElement>(null);
  const dialogRef = useRef<HTMLDialogElement>(null);

  const columnsMeta = useMemo(() => result?.columns ?? [], [result]);
  const rowsData = useMemo(() => result?.rows ?? [], [result]);
  const numericFlags = useMemo(() => columnsMeta.map((c) => NUMERIC_TYPE.test(c.type)), [columnsMeta]);

  // Reset sorting when a new result arrives
  useEffect(() => {
    setSorting([]);
  }, [result?.id]);

  // Manage native modal <dialog> for full cell value inspection (matches core valueDialog)
  useEffect(() => {
    const dialog = dialogRef.current;
    if (!dialog) return;
    if (inspectCell) {
      if (typeof dialog.showModal === "function" && !dialog.open) dialog.showModal();
      else dialog.setAttribute("open", "");
    } else if (dialog.open && typeof dialog.close === "function") {
      dialog.close();
    }
  }, [inspectCell]);

  const columnDefs = useMemo(() => {
    const helper = createColumnHelper<typeof features, unknown[]>();
    return columnsMeta.map((col, index) =>
      helper.accessor((row) => row[index], {
        id: `c_${index}`,
        header: () => (
          <>
            <span className="column-name">{col.name}</span>
            <span className="column-type">{col.type}</span>
          </>
        ),
        cell: (info) => {
          const val = info.getValue();
          if (val === null || val === undefined) {
            return <span className="null-value">NULL</span>;
          }
          const text = typeof val === "string" ? val : String(val);
          if (text.length > LONG_VALUE || text.includes("\n")) {
            return (
              <button
                type="button"
                className="cell-value"
                onClick={() => {
                  setInspectCell({ column: col, value: text });
                  setCopied(false);
                }}
                aria-label={`${col.name}, row ${info.row.index + 1}: show the full value`}
                title="Show full value"
              >
                {text}
              </button>
            );
          }
          return text;
        },
      }),
    );
  }, [columnsMeta]);

  const table = useTable<typeof features, unknown[]>({
    features,
    data: rowsData,
    columns: columnDefs,
    state: { sorting },
    onSortingChange: setSorting,
  });

  const sortedRows = table.getRowModel().rows;

  const rowVirtualizer = useVirtualizer({
    count: sortedRows.length,
    getScrollElement: () => scrollRef.current,
    estimateSize: () => 40,
    overscan: 20,
  });

  const virtualItems = rowVirtualizer.getVirtualItems();
  // Fall back to rendering rows directly in non-measured environments (e.g. jsdom unit tests)
  const useVirtual = virtualItems.length > 0;
  const visibleItems = useVirtual
    ? virtualItems
    : sortedRows.slice(0, 100).map((_, index) => ({ index, start: index * 40, end: (index + 1) * 40 }));
  const paddingTop = useVirtual && virtualItems.length > 0 ? virtualItems[0].start : 0;
  const paddingBottom =
    useVirtual && virtualItems.length > 0
      ? Math.max(0, rowVirtualizer.getTotalSize() - virtualItems[virtualItems.length - 1].end)
      : 0;

  if (running) {
    return (
      <section className="results-pane">
        <div className="results-status-bar">
          <div className="loading" style={{ flex: 1 }}>
            Running query in isolated DuckDB worker…
          </div>
        </div>
      </section>
    );
  }

  if (!result) {
    return (
      <section className="results-pane">
        <div className="results-empty">
          <p className="hint">
            Run a query with <strong>Run</strong> or <kbd>Ctrl/Cmd + Enter</kbd>. Click any table or view in the
            Catalog to preview or inspect it.
          </p>
        </div>
      </section>
    );
  }

  const hasRows = columnsMeta.length > 0;
  const activeTab = !hasRows && result.status === "success" ? "messages" : tab;

  return (
    <section className="results-pane" aria-label="Query results">
      <div className="results-status-bar">
        <div className="results-tabs">
          <button
            type="button"
            className={activeTab === "results" ? "subtab active" : "subtab"}
            onClick={() => setTab("results")}
            disabled={!hasRows}
          >
            Results {hasRows ? `(${rowsData.length}${result.truncated ? "+" : ""})` : ""}
          </button>
          <button
            type="button"
            className={activeTab === "messages" ? "subtab active" : "subtab"}
            onClick={() => setTab("messages")}
          >
            Messages ({result.statements.length || (result.error ? 1 : 0)})
          </button>
        </div>

        <div className="results-meta">
          <span className={`status-pill ${result.status === "success" ? "on" : "fail"}`}>{result.status}</span>
          <span className="chip small-chip">{result.mode === "write" ? "Write" : "Read-only"}</span>
          {result.durationMs !== null && <span className="hint mono tiny">{result.durationMs} ms</span>}
          {result.affectedRows !== null && <span className="hint tiny">{result.affectedRows} affected</span>}
          {result.truncated && <span className="chip warn-chip">Truncated at limit</span>}
          {result.status === "success" && hasRows && (
            <div className="export-links">
              <a className="button quiet small" href={exportQueryUrl(result.id, "csv")}>
                CSV
              </a>
              <a className="button quiet small" href={exportQueryUrl(result.id, "parquet")}>
                Parquet
              </a>
            </div>
          )}
        </div>
      </div>

      {result.error && (
        <div className="alert error results-error" role="alert">
          <strong>{result.errorCode || "error"}:</strong> {result.error}
        </div>
      )}

      {activeTab === "results" && hasRows && (
        <div
          className="data-grid preview-grid sql-results-grid"
          ref={scrollRef}
          role="region"
          aria-label="Query results table"
          tabIndex={0}
        >
          <table>
            <caption className="visually-hidden">
              Query results. Select a column heading to sort.
            </caption>
            <thead>
              {table.getHeaderGroups().map((hg) => (
                <tr key={hg.id}>
                  <th scope="col" className="row-num-col number">
                    <span className="row-num-head">#</span>
                  </th>
                  {hg.headers.map((header, i) => {
                    const sorted = header.column.getIsSorted();
                    const ariaSort = sorted === "asc" ? "ascending" : sorted === "desc" ? "descending" : "none";
                    return (
                      <th
                        key={header.id}
                        scope="col"
                        className={numericFlags[i] ? "number" : undefined}
                        aria-sort={ariaSort}
                      >
                        <button
                          type="button"
                          className="sort-button"
                          title={`${columnsMeta[i]?.name} · ${columnsMeta[i]?.type}`}
                          onClick={header.column.getToggleSortingHandler()}
                        >
                          {flexRender(header.column.columnDef.header, header.getContext())}
                        </button>
                      </th>
                    );
                  })}
                </tr>
              ))}
            </thead>
            <tbody>
              {paddingTop > 0 && (
                <tr className="virtual-spacer" aria-hidden="true">
                  <td colSpan={columnsMeta.length + 1} style={{ height: `${paddingTop}px`, padding: 0, border: 0 }} />
                </tr>
              )}
              {visibleItems.map((item) => {
                const row = sortedRows[item.index];
                return (
                  <tr key={row.id}>
                    <td className="row-num-col number mono muted">{item.index + 1}</td>
                    {row.getAllCells().map((cell, i) => (
                      <td key={cell.id} className={numericFlags[i] ? "number" : undefined}>
                        {flexRender(cell.column.columnDef.cell, cell.getContext())}
                      </td>
                    ))}
                  </tr>
                );
              })}
              {paddingBottom > 0 && (
                <tr className="virtual-spacer" aria-hidden="true">
                  <td colSpan={columnsMeta.length + 1} style={{ height: `${paddingBottom}px`, padding: 0, border: 0 }} />
                </tr>
              )}
            </tbody>
          </table>
          {sortedRows.length === 0 && <p className="hint pad">Query returned 0 rows.</p>}
        </div>
      )}

      {activeTab === "messages" && (
        <div className="messages-list">
          {result.statements.map((st) => (
            <div className="message-row" key={st.index}>
              <span className="chip small-chip">#{st.index} · {st.kind}</span>
              <span>{st.summary}</span>
              <span className="hint mono tiny">{st.durationMs} ms</span>
            </div>
          ))}
          {result.statements.length === 0 && !result.error && (
            <p className="hint pad">{result.summary || "Completed."}</p>
          )}
        </div>
      )}

      {inspectCell && (
        <dialog
          ref={dialogRef}
          className="value-dialog"
          aria-labelledby="sql-value-dialog-title"
          onClose={() => setInspectCell(null)}
        >
          <h2 id="sql-value-dialog-title">{inspectCell.column.name}</h2>
          <p className="column-type">{inspectCell.column.type}</p>
          <pre className="view-sql-box">{inspectCell.value}</pre>
          <div className="dialog-actions">
            <button type="button" className="button ghost" onClick={() => setInspectCell(null)}>
              Close
            </button>
            <button
              type="button"
              className="button primary"
              onClick={() => {
                void navigator.clipboard?.writeText(inspectCell.value);
                setCopied(true);
              }}
            >
              {copied ? "Copied" : "Copy value"}
            </button>
          </div>
        </dialog>
      )}
    </section>
  );
}
