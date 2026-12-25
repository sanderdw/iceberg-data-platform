import {
  createColumnHelper,
  createSortedRowModel,
  rowSortingFeature,
  tableFeatures,
  useTable,
  type SortingState,
} from "@tanstack/react-table";
import { useVirtualizer } from "@tanstack/react-virtual";
import { useEffect, useMemo, useRef, useState } from "react";
import { exportQueryUrl, type QueryRun } from "../api";
import {
  comparator,
  display,
  filterRows,
  numeric,
  ordinals,
  predicate,
  queryDraft,
  viewCsv,
  type Filter,
  type Result,
} from "../resultData";
import { DuplicateReport, Profile, RunComparison, SqlDraft } from "./ResultAnalysis";
import { CellActions, ColumnResizeHandle, Columns, Dialog, EditDraft, moveColumn, type Layout } from "./ResultTools";
import { ExportComparison, StorageInspector } from "./StorageInspector";
import { Icon } from "./Icon";

const features = tableFeatures({ rowSortingFeature, sortedRowModel: createSortedRowModel() });
type View = "Results" | "Profile" | "Duplicates" | "Compare runs" | "Messages" | "Storage";
type Props = {
  visual?: boolean;
  onAddCondition?: (filter: Filter) => void;
  onDrill?: (row: unknown[]) => void;
  result: QueryRun | null;
  running: boolean;
  expert?: boolean;
  baseline?: Result;
  pinned?: boolean;
  onPin?: () => void;
  onUnpinBaseline?: () => void;
  onDraft?: (sql: string, write: boolean) => void;
  editableTable?: string;
  expanded?: boolean;
  onExpand?: () => void;
};

export function ResultsGrid(props: Props) {
  const { result, running } = props;
  const [preference, setPreference] = useState<{ schema: string; layout: Layout }>();
  const schema = JSON.stringify(result?.columns ?? []);
  if (running)
    return (
      <section className="results-pane">
        <div className="loading">Running query in isolated DuckDB worker…</div>
      </section>
    );
  if (!result)
    return (
      <section className="results-pane">
        <div className="results-empty">
          <p className="hint">
            Run a query with <strong>Run</strong> or <kbd>Ctrl/Cmd + Enter</kbd>.{" "}
            {props.visual
              ? "Use the eye beside a step to preview up to 10 rows."
              : "Click a table or view in the Catalog to preview or inspect it."}
          </p>
        </div>
      </section>
    );
  return (
    <ResultPane
      {...props}
      key={result.id}
      result={{ ...result, rows: result.rows ?? [], columns: result.columns ?? [] }}
      initial={preference?.schema === schema ? preference.layout : undefined}
      remember={(layout) => setPreference({ schema, layout })}
    />
  );
}

function ResultPane({
  result,
  onDrill,
  onAddCondition,
  expert,
  baseline,
  pinned,
  onPin,
  onUnpinBaseline,
  onDraft,
  editableTable,
  expanded,
  onExpand,
  initial,
  remember,
}: Props & { result: Result; initial?: Layout; remember: (layout: Layout) => void }) {
  const { columns, rows } = result;
  const hasData = !!columns.length && result.status === "success";
  const [tab, setTab] = useState<View>(hasData ? "Results" : "Messages");
  const [sorting, setSorting] = useState<SortingState>([]);
  const initialLayout = (): Layout => ({ order: ordinals(columns), hidden: [], widths: {}, pin: null });
  const layout = initial ?? initialLayout();
  const setLayout = remember;
  const { order, hidden, widths, pin } = layout;
  const visible = order.filter((c) => !hidden.includes(c));
  // Give automatic columns a share of the grid without redistributing space during a drag.
  const autoMinWidth = `clamp(112px, (100cqi - 58px) / ${visible.length}, 240px)`;
  const [panel, setPanel] = useState<"Columns" | "Record" | null>(null);
  const [dialog, setDialog] = useState<"filter" | "value" | "sql" | "edit" | null>(null);
  const [filters, setFilters] = useState<Filter[]>([]);
  const [previousFilters, setPreviousFilters] = useState<Filter[] | null>(null);
  const [selection, select] = useState({ row: 0, column: 0 });
  const [field, setField] = useState<number | null>(null);
  const [keys, setKeys] = useState(order);
  const [skip, setSkip] = useState(false);
  const [filtered, setFiltered] = useState(false);
  const drag = useRef<number | null>(null);
  const scroll = useRef<HTMLDivElement>(null);
  const resize = (c: number, width?: number) => {
    if (widths[c] === width) return;
    const next = { ...widths };
    if (width == null) delete next[c];
    else next[c] = width;
    setLayout({ ...layout, widths: next });
  };

  useEffect(() => {
    if ((!expert && tab === "Storage") || (!baseline && tab === "Compare runs")) setTab("Results");
  }, [tab, expert, baseline]);
  useEffect(() => {
    if (!editableTable && dialog === "edit") setDialog(null);
  }, [editableTable, dialog]);

  const ids = useMemo(() => filterRows(result, filters), [rows, columns, filters]);
  const data = useMemo(() => ids.map((i) => rows[i]), [rows, ids]);
  const defs = useMemo(() => {
    const helper = createColumnHelper<typeof features, unknown[]>();
    return columns.map((col, c) => {
      const compare = comparator(col.type);
      return helper.accessor((row): unknown => row[c] ?? undefined, {
        id: String(c),
        sortDescFirst: false,
        sortUndefined: "last",
        sortFn: (a, b) => compare(a.original[c], b.original[c]),
      });
    });
  }, [columns]);
  const table = useTable<typeof features, unknown[]>({
    features,
    data,
    columns: defs,
    state: { sorting },
    onSortingChange: setSorting,
  });
  const sorted = table.getRowModel().rows;
  const exportView = () => {
    const link = document.createElement("a");
    link.href = URL.createObjectURL(viewCsv(columns, visible, sorted));
    link.download = `${result.id}-view.csv`;
    link.click();
    window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
  };
  const row = ids.includes(selection.row) ? selection.row : (ids[sorted[0]?.index] ?? 0);
  const column = visible.includes(selection.column) ? selection.column : visible[0];
  const index = sorted.findIndex((r) => ids[r.index] === row);
  const virtual = useVirtualizer({
    count: sorted.length,
    getScrollElement: () => scroll.current,
    estimateSize: () => 40,
    overscan: 12,
    enabled: tab === "Results",
  });
  const measured = virtual.getVirtualItems();
  const items = measured.length ? measured : sorted.slice(0, 100).map((_, i) => ({ index: i }));
  const pad = (height: number) =>
    height > 0 && (
      <tr className="virtual-spacer" aria-hidden="true">
        <td colSpan={visible.length + (onDrill ? 2 : 1)} style={{ height, padding: 0, border: 0 }} />
      </tr>
    );
  const moveTo = (i: number, c: number) => {
    if (!sorted[i]) return;
    select({ row: ids[sorted[i].index], column: c });
    virtual.scrollToIndex(i, { align: "auto" });
  };
  const filter = (next: Filter[], drilling = false) => {
    setFilters(next);
    setPreviousFilters(drilling ? filters : null);
    setTab("Results");
    setDialog(null);
    setPanel(null);
    if (scroll.current) scroll.current.scrollTop = 0;
  };
  const openProfile = (c: number) => {
    setDialog(null);
    setField(c);
    setTab("Profile");
  };
  const findDuplicates = () => {
    if (tab === "Profile" && field != null) setKeys([field]);
    if (tab === "Results") setFiltered(!!filters.length);
    setTab("Duplicates");
  };
  const scoped = filtered && filters.length > 0;
  const onOpen = (sql: string) => {
    setDialog(null);
    onDraft?.(sql, false);
  };
  const analysis = {
    result,
    order,
    hidden,
    rows: scoped ? data : rows,
    filters: scoped ? filters : [],
    onOpen,
    show: (conditions: Filter[]) => {
      const all = [...(scoped ? filters : []), ...conditions];
      const unique = [...new Map(all.map((f) => [JSON.stringify(f), f])).values()];
      setLayout({ ...layout, hidden: hidden.filter((c) => !conditions.some((f) => f.column === c)) });
      filter(unique, tab === "Duplicates");
    },
  };
  const variations = useMemo(
    () => (previousFilters ? order.filter((c) => data.some((r) => r[c] !== data[0][c])) : []),
    [data, order, previousFilters],
  );
  const tabs: View[] = hasData ? ["Results", "Profile", "Duplicates", "Messages"] : ["Messages"];
  if (hasData && baseline) tabs.push("Compare runs");
  if (hasData && expert) tabs.push("Storage");

  return (
    <section
      className="results-pane"
      aria-label="Query results"
      onKeyDown={(e) => {
        if (e.key === "Escape" && !dialog) setPanel(null);
      }}
    >
      <div className="results-status-bar">
        <div className="results-tabs">
          {tabs.map((name) => (
            <button
              key={name}
              type="button"
              className={tab === name ? "subtab active" : "subtab"}
              aria-pressed={tab === name}
              onClick={() => (name === "Duplicates" ? findDuplicates() : setTab(name))}
            >
              {name === "Storage" && <Icon kind="storage" />}
              {name}
              {name === "Results" ? ` (${rows.length}${result.truncated ? "+" : ""})` : ""}
            </button>
          ))}
        </div>
        <div className="results-meta">
          <span className={`status-pill ${result.status === "success" ? "on" : "fail"}`}>{result.status}</span>
          <span className="chip small-chip">{result.mode === "write" ? "Write" : "Read-only"}</span>
          {result.durationMs != null && <span className="hint mono tiny">{result.durationMs} ms</span>}
          {result.affectedRows != null && <span className="hint tiny">{result.affectedRows} affected</span>}
          {result.truncated && <span className="chip warn-chip">Truncated · loaded rows only</span>}
          {onExpand && (
            <button
              className="result-link"
              aria-label={expanded ? "Show editor" : "Maximize results"}
              onClick={onExpand}
            >
              <Icon kind={expanded ? "shrink" : "expand"} />
            </button>
          )}
        </div>
      </div>

      {result.error && (
        <div className="alert error results-error" role="alert">
          <strong>{result.errorCode || "error"}</strong> {result.error}
        </div>
      )}
      {tab === "Results" && (
        <>
          <div className="result-tools result-toolbar">
            <span className="hint" role="status">
              {ids.length}
              {filters.length ? ` of ${rows.length}` : ""} loaded
            </span>
            <button
              className="result-link"
              disabled={!ids.length}
              onClick={() => {
                select({ row, column });
                setDialog("filter");
              }}
            >
              <Icon kind="filter" />
              Filter cell
            </button>
            {(["Columns", "Record"] as const).map((name) => (
              <button
                key={name}
                className="result-link"
                aria-pressed={panel === name}
                disabled={name === "Record" && !ids.length}
                onClick={() => setPanel(panel === name ? null : name)}
              >
                {name === "Columns" && <Icon kind="columns" />}
                {name}
                {name === "Columns" && hidden.length ? ` ${visible.length}/${order.length}` : ""}
              </button>
            ))}
            {onDraft && (
              <button className="result-link" onClick={() => setDialog("sql")}>
                Preview SQL
              </button>
            )}
            {onPin && (
              <button
                className="result-link"
                aria-pressed={pinned}
                onClick={onPin}
                title="Keep this run to compare with another result"
              >
                <Icon kind="pin" />
                {pinned ? "Unpin run" : "Pin run"}
              </button>
            )}
            <button
              className="result-link"
              onClick={() => {
                setLayout(initialLayout());
                setSorting([]);
                filter([]);
              }}
            >
              Reset view
            </button>
            <div className="export-links result-end">
              {(filters.length > 0 || sorting.length > 0 || hidden.length > 0 || order.some((c, i) => c !== i)) && (
                <button className="result-link" onClick={exportView}>
                  View CSV
                </button>
              )}
              <small>Original</small>
              {(["csv", "parquet"] as const).map((fmt) => (
                <a key={fmt} href={exportQueryUrl(result.id, fmt)}>
                  {fmt === "csv" ? "CSV" : "Parquet"}
                </a>
              ))}
            </div>
          </div>
          {filters.length > 0 && (
            <div className="result-tools result-filters">
              {previousFilters && (
                <>
                  <button
                    className="result-link"
                    onClick={() => {
                      setFilters(previousFilters);
                      setPreviousFilters(null);
                      setTab("Duplicates");
                    }}
                  >
                    ← Back to groups
                  </button>
                  <span className="hint">
                    {variations.length
                      ? `Varies in ${variations.map((c) => columns[c].name).join(", ")}`
                      : "All columns match"}
                  </span>
                </>
              )}
              {filters.map((f, i) => (
                <button
                  key={i}
                  className="filter-chip"
                  title={predicate(f, columns)}
                  aria-label={`Remove ${predicate(f, columns)}`}
                  onClick={() => filter(filters.filter((_, n) => n !== i))}
                >
                  {predicate(f, columns)} ×
                </button>
              ))}
              <button className="result-link" onClick={() => filter([])}>
                Clear filters
              </button>
            </div>
          )}
          <div className="result-body">
            <div
              className="data-grid preview-grid sql-results-grid"
              ref={scroll}
              role="region"
              aria-label="Query results table"
              tabIndex={0}
            >
              <table>
                <caption className="visually-hidden">
                  Select a heading to sort, Shift-click to add a sort. Drag a heading to reorder or its right edge to
                  resize. Double-click the edge for automatic width. Right-click a cell or use Shift+F10 to filter.
                </caption>
                <thead>
                  <tr>
                    <th scope="col" className="row-num-col number">
                      <span className="row-num-head">#</span>
                    </th>
                    {visible.map((c) => {
                      const col = columns[c],
                        header = table.getColumn(String(c))!;
                      const direction = header.getIsSorted(),
                        rank = sorting.findIndex((s) => s.id === String(c));
                      return (
                        <th
                          scope="col"
                          key={c}
                          className={`${numeric(col.type) ? "number" : ""} ${pin === c ? "pinned" : ""}`}
                          aria-sort={rank === 0 ? (direction === "asc" ? "ascending" : "descending") : undefined}
                          onDragOver={(e) => e.preventDefault()}
                          onDrop={(e) => {
                            e.preventDefault();
                            if (drag.current != null) setLayout(moveColumn(layout, drag.current, order.indexOf(c)));
                          }}
                        >
                          <div
                            className="result-heading"
                            style={{ width: widths[c], minWidth: widths[c] == null ? autoMinWidth : undefined }}
                            draggable
                            onDragStart={(e) => {
                              drag.current = c;
                              e.dataTransfer.setData("text/plain", col.name);
                            }}
                            onDragEnd={() => {
                              drag.current = null;
                            }}
                          >
                            <button
                              className="sort-button"
                              aria-label={`${col.name} ${col.type}`}
                              aria-description="Sortable"
                              title={`${col.name} · ${col.type} · Shift-click for multiple columns`}
                              onClick={header.getToggleSortingHandler()}
                            >
                              <span className="column-name">
                                {pin === c && <Icon kind="pin" />}
                                {col.name}
                                {rank >= 0 && sorting.length > 1 && (
                                  <small>
                                    {rank + 1}
                                    {rank ? (direction === "asc" ? "↑" : "↓") : ""}
                                  </small>
                                )}
                              </span>
                              <span className="column-type">{col.type}</span>
                            </button>
                            <button
                              className="result-link"
                              aria-label={`Profile ${col.name}`}
                              title={`Profile ${col.name}`}
                              onClick={() => openProfile(c)}
                            >
                              <Icon kind="profile" />
                            </button>
                          </div>
                          <ColumnResizeHandle name={col.name} width={widths[c]} resize={(w) => resize(c, w)} />
                        </th>
                      );
                    })}
                    {onDrill && (
                      <th scope="col" className="drill-heading">
                        Details
                      </th>
                    )}
                  </tr>
                </thead>
                <tbody>
                  {pad(measured[0]?.start ?? 0)}
                  {items.map((item) => {
                    const id = ids[sorted[item.index].index];
                    return (
                      <tr key={id} className={id === row ? "selected-row" : undefined}>
                        <td className="row-num-col number mono muted">{item.index + 1}</td>
                        {visible.map((c) => {
                          const value = rows[id][c],
                            text = display(value);
                          const long = text.length > 48 || text.includes("\n");
                          const open = () => {
                            select({ row: id, column: c });
                            setDialog("filter");
                          };
                          return (
                            <td
                              key={c}
                              className={`${numeric(columns[c].type) ? "number" : ""} ${pin === c ? "pinned" : ""}`}
                              onContextMenu={(e) => {
                                e.preventDefault();
                                open();
                              }}
                            >
                              <button
                                type="button"
                                className={`grid-cell${long ? " cell-value" : ""}`}
                                data-selected={id === row && c === column}
                                style={{ width: widths[c], maxWidth: widths[c] }}
                                onKeyDown={(e) => {
                                  if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) {
                                    e.preventDefault();
                                    open();
                                  }
                                }}
                                onClick={() => {
                                  select({ row: id, column: c });
                                  if (long) setDialog("value");
                                  else setPanel("Record");
                                }}
                              >
                                {value == null ? <span className="null-value">NULL</span> : text}
                              </button>
                            </td>
                          );
                        })}
                        {onDrill && (
                          <td className="drill-cell">
                            <button
                              type="button"
                              className="result-link"
                              aria-label={`View rows for group ${item.index + 1}`}
                              onClick={() => onDrill(rows[id])}
                            >
                              View rows <Icon kind="arrow" />
                            </button>
                          </td>
                        )}
                      </tr>
                    );
                  })}
                  {measured.length > 0 && pad(virtual.getTotalSize() - measured.at(-1)!.end)}
                </tbody>
              </table>
              {!ids.length && (
                <p className="hint pad">
                  {filters.length ? "No loaded rows match these filters." : "Query returned 0 rows."}
                </p>
              )}
            </div>
            {panel && (
              <aside className="result-side result-stack" aria-label={panel}>
                <div className="result-tools">
                  <strong>{panel}</strong>
                  <button className="result-link result-end" onClick={() => setPanel(null)}>
                    Close
                  </button>
                </div>
                {panel === "Columns" ? (
                  <Columns {...{ result, layout, setLayout, resize }} reset={() => setLayout(initialLayout())} />
                ) : (
                  <>
                    <div className="result-tools">
                      <button className="result-link" disabled={index <= 0} onClick={() => moveTo(index - 1, column)}>
                        Previous
                      </button>
                      {index + 1} / {ids.length}
                      <button
                        className="result-link"
                        disabled={index === sorted.length - 1}
                        onClick={() => moveTo(index + 1, column)}
                      >
                        Next
                      </button>
                    </div>
                    <dl className="record-values">
                      {order.map((c) => (
                        <div key={c}>
                          <dt>
                            {columns[c].name}
                            {hidden.includes(c) && " (hidden)"}
                          </dt>
                          <dd>
                            <button
                              className="result-link"
                              onClick={() => {
                                select({ row, column: c });
                                setDialog("value");
                              }}
                            >
                              {display(rows[row][c])}
                            </button>
                          </dd>
                        </div>
                      ))}
                    </dl>
                    {editableTable && (
                      <button className="button small quiet" onClick={() => setDialog("edit")}>
                        Draft edit
                      </button>
                    )}
                    {expert && (
                      <button className="result-link" onClick={() => setTab("Storage")}>
                        Locate in Parquet export
                      </button>
                    )}
                  </>
                )}
              </aside>
            )}
          </div>
        </>
      )}

      {tab === "Messages" && (
        <div className="messages-list">
          {result.statements.map((st) => (
            <div className="message-row" key={st.index}>
              <span className="chip small-chip">
                #{st.index} · {st.kind}
              </span>
              <span>{st.summary}</span>
              <span className="hint mono tiny">{st.durationMs} ms</span>
            </div>
          ))}
          {!result.statements.length && !result.error && <p className="hint pad">{result.summary || "Completed."}</p>}
          {expert && (
            <p className="hint mono">
              Run {result.id} · {result.environment} · {result.defaultDatabase || "All attached"}
            </p>
          )}
        </div>
      )}
      {(tab === "Profile" || tab === "Duplicates") && (
        <div className="result-analysis result-stack">
          <div className="result-tools">
            <h3>{tab === "Profile" ? "Column profiles" : "Find duplicates"}</h3>
            {filters.length > 0 ? (
              <select
                aria-label="Analysis scope"
                value={scoped ? "filtered" : "all"}
                onChange={(e) => setFiltered(e.target.value === "filtered")}
              >
                <option value="all">All {rows.length} loaded rows</option>
                <option value="filtered">Filtered · {ids.length} rows</option>
              </select>
            ) : (
              <span className="hint">{rows.length} loaded rows</span>
            )}
            {filters.length > 0 && !scoped && <small>Opening rows replaces current filters.</small>}
          </div>
          {tab === "Profile" ? (
            <Profile {...analysis} field={field} onField={setField} findDuplicates={findDuplicates} />
          ) : (
            <DuplicateReport {...analysis} keys={keys} onKeys={setKeys} skip={skip} onSkip={setSkip} />
          )}
        </div>
      )}
      {tab === "Compare runs" && baseline && (
        <div className="result-analysis result-stack">
          {onUnpinBaseline && (
            <button className="result-link" onClick={onUnpinBaseline}>
              Unpin baseline
            </button>
          )}
          {expert && <ExportComparison key={baseline.id} before={baseline} result={result} />}
          <RunComparison key={`diff-${baseline.id}`} {...{ result, before: baseline, order, hidden }} />
        </div>
      )}
      {tab === "Storage" && expert && (
        <StorageInspector
          {...{ result, column, hidden }}
          row={ids.length ? row : null}
          onBack={() => setTab("Results")}
        />
      )}
      {(dialog === "value" || dialog === "filter") && (
        <CellActions
          {...{ result, ids, row }}
          column={selection.column}
          expanded={dialog === "value"}
          close={() => setDialog(null)}
          apply={(f) => filter([...filters, f])}
          addToQuery={
            onAddCondition
              ? (f) => {
                  setDialog(null);
                  onAddCondition(f);
                }
              : undefined
          }
          profile={() => openProfile(selection.column)}
        />
      )}
      {dialog === "sql" && (
        <Dialog title="Current view" close={() => setDialog(null)}>
          <SqlDraft open sql={queryDraft(result, filters, visible, "view", sorting)} onOpen={onOpen} />
        </Dialog>
      )}
      {dialog === "edit" && editableTable && (
        <EditDraft
          {...{ result, row }}
          field={column}
          table={editableTable}
          close={() => setDialog(null)}
          onOpen={(sql) => {
            setDialog(null);
            onDraft?.(sql, true);
          }}
        />
      )}
    </section>
  );
}
