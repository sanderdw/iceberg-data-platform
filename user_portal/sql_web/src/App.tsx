import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { format as formatSql } from "sql-formatter";
import {
  createSavedQuery,
  deleteSavedQuery,
  executeQuery,
  fetchCatalogTree,
  fetchHistory,
  fetchObjectDetails,
  fetchSavedQueries,
  updateSavedQuery,
  type CatalogDatabase,
  type Environment,
  type ObjectDetails,
  type QueryRun,
  type SavedQuery,
  type SqlLimits,
} from "./api";
import { CatalogTree, qualifiedRef } from "./components/CatalogTree";
import { ObjectDrawer } from "./components/ObjectDrawer";
import { QueryHistory } from "./components/QueryHistory";
import { ResultsGrid } from "./components/ResultsGrid";
import { SavedQueries } from "./components/SavedQueries";
import { SqlEditor, type SqlEditorHandle } from "./components/SqlEditor";

const WRITERS = new Set(["writer", "admin", "bucket-admin"]);
const TABS_STORAGE_KEY = "iceberg-sql-tabs-v2";

type WorksheetTab = {
  id: string;
  title: string;
  sql: string;
  defaultDatabase: string | null;
  savedId?: string;
  savedDescription?: string | null;
};

type SubPage = "workbench" | "saved" | "history";

export type PendingQuery = {
  id: number;
  sql: string;
  database?: string | null;
  title?: string;
};

export type SqlWorkbenchProps = {
  team: string;
  teamName: string;
  environment: Environment;
  role: string;
  limits?: SqlLimits;
  visible: boolean;
  pendingQuery?: PendingQuery;
};

function newTab(partial: Partial<WorksheetTab> = {}): WorksheetTab {
  return {
    id: `tab-${Math.random().toString(36).slice(2, 10)}`,
    title: partial.title ?? "Worksheet",
    sql: partial.sql ?? "",
    defaultDatabase: partial.defaultDatabase ?? null,
    savedId: partial.savedId,
    savedDescription: partial.savedDescription,
  };
}

function loadSavedTabs(): WorksheetTab[] {
  try {
    const raw = localStorage.getItem(TABS_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      if (Array.isArray(parsed) && parsed.length > 0) return parsed;
    }
  } catch {
    /* ignore storage errors */
  }
  return [
    newTab({
      title: "Worksheet 1",
      sql: "-- Select a table from the Catalog or write DuckDB SQL below\nSELECT 1 AS ready;\n",
    }),
  ];
}

const DEFAULT_LIMITS: SqlLimits = {
  defaultRows: 1000,
  maxRows: 10000,
  maxResultBytes: 8388608,
  queryTimeout: 60,
  maxQueryTimeout: 300,
};

export function App({
  team,
  environment,
  role,
  limits = DEFAULT_LIMITS,
  visible,
  pendingQuery,
}: SqlWorkbenchProps) {
  const [page, setPage] = useState<SubPage>("workbench");
  const [databases, setDatabases] = useState<CatalogDatabase[]>([]);
  const [catalogLoading, setCatalogLoading] = useState(false);
  const [columnCache, setColumnCache] = useState<Record<string, string[]>>({});
  const [objectDetails, setObjectDetails] = useState<ObjectDetails | null>(null);
  const [objectLoading, setObjectLoading] = useState(false);
  const [objectError, setObjectError] = useState<string | null>(null);

  const [tabs, setTabs] = useState<WorksheetTab[]>(loadSavedTabs);
  const [activeTabId, setActiveTabId] = useState<string>(() => tabs[0]?.id ?? "");
  const [mode, setMode] = useState<"read" | "write">("read");
  const [prodWriteConfirmed, setProdWriteConfirmed] = useState(false);
  const [rowLimit, setRowLimit] = useState<number>(limits.defaultRows);
  const [running, setRunning] = useState(false);
  const [resultsByTab, setResultsByTab] = useState<Record<string, QueryRun | null>>({});

  const [savedQueries, setSavedQueries] = useState<SavedQuery[]>([]);
  const [savedLoading, setSavedLoading] = useState(false);
  const [history, setHistory] = useState<QueryRun[]>([]);
  const [historyLoading, setHistoryLoading] = useState(false);

  const [saveDialogOpen, setSaveDialogOpen] = useState(false);
  const [saveName, setSaveName] = useState("");
  const [saveDesc, setSaveDesc] = useState("");
  const [saveError, setSaveError] = useState<string | null>(null);
  const [bannerError, setBannerError] = useState<string | null>(null);
  const [catalogOpen, setCatalogOpen] = useState(false);

  const editorRef = useRef<SqlEditorHandle | null>(null);
  const lastPendingId = useRef<number>(0);

  const canWrite = WRITERS.has(role);
  const activeTab = useMemo(() => tabs.find((t) => t.id === activeTabId) ?? tabs[0], [tabs, activeTabId]);

  useEffect(() => {
    if (!canWrite && mode === "write") setMode("read");
  }, [canWrite, mode]);

  useEffect(() => {
    setProdWriteConfirmed(false);
    setObjectDetails(null);
    setObjectError(null);
  }, [team, environment]);

  useEffect(() => {
    if (!catalogOpen) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setCatalogOpen(false);
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [catalogOpen]);

  useEffect(() => {
    try {
      localStorage.setItem(TABS_STORAGE_KEY, JSON.stringify(tabs.slice(0, 12)));
    } catch {
      /* ignore */
    }
  }, [tabs]);

  const refreshCatalog = useCallback(
    async (force = false) => {
      if (!team || !visible) return;
      setCatalogLoading(true);
      try {
        const res = await fetchCatalogTree(force);
        setDatabases(res.databases);
        setBannerError(null);
      } catch (err) {
        setDatabases([]);
        setBannerError(err instanceof Error ? err.message : "Could not load catalog.");
      } finally {
        setCatalogLoading(false);
      }
    },
    [team, visible],
  );

  const refreshSaved = useCallback(async () => {
    if (!team || !visible) return;
    setSavedLoading(true);
    try {
      const res = await fetchSavedQueries();
      setSavedQueries(res.savedQueries);
    } catch {
      setSavedQueries([]);
    } finally {
      setSavedLoading(false);
    }
  }, [team, visible]);

  const refreshHistory = useCallback(async () => {
    if (!team || !visible) return;
    setHistoryLoading(true);
    try {
      const res = await fetchHistory(50);
      setHistory(res.queries);
    } catch {
      setHistory([]);
    } finally {
      setHistoryLoading(false);
    }
  }, [team, visible]);

  useEffect(() => {
    if (!visible || !team) return;
    void refreshCatalog(false);
    void refreshSaved();
    void refreshHistory();
  }, [visible, team, environment, refreshCatalog, refreshSaved, refreshHistory]);

  const updateActiveTab = useCallback(
    (patch: Partial<WorksheetTab>) => {
      setTabs((prev) => prev.map((t) => (t.id === activeTab.id ? { ...t, ...patch } : t)));
    },
    [activeTab.id],
  );

  const openInNewTab = useCallback(
    (title: string, sql: string, defaultDatabase: string | null = null, savedId?: string, desc?: string | null) => {
      const created = newTab({ title, sql, defaultDatabase, savedId, savedDescription: desc });
      setTabs((prev) => [...prev, created]);
      setActiveTabId(created.id);
      setPage("workbench");
    },
    [],
  );

  useEffect(() => {
    if (!pendingQuery || pendingQuery.id === lastPendingId.current) return;
    lastPendingId.current = pendingQuery.id;
    openInNewTab(pendingQuery.title || "Query", pendingQuery.sql, pendingQuery.database ?? null);
  }, [pendingQuery, openInNewTab]);

  const runSql = useCallback(
    async (sqlOverride?: string, modeOverride?: "read" | "write", defaultDbOverride?: string | null) => {
      if (!team || running) return;
      const sqlToRun = (sqlOverride ?? activeTab.sql).trim();
      if (!sqlToRun) return;
      const execMode = modeOverride ?? mode;
      if (execMode === "write" && environment === "production" && !prodWriteConfirmed) {
        setBannerError("Confirm production writes in the banner above the editor before executing.");
        return;
      }
      setBannerError(null);
      setRunning(true);
      try {
        const res = await executeQuery({
          sql: sqlToRun,
          mode: execMode,
          defaultDatabase: defaultDbOverride !== undefined ? defaultDbOverride : activeTab.defaultDatabase,
          limit: rowLimit,
        });
        setResultsByTab((prev) => ({ ...prev, [activeTab.id]: res }));
        if (execMode === "write" && res.status === "success") {
          void refreshCatalog(true);
        }
        void refreshHistory();
      } catch (err) {
        // A refused query must not leave the previous result on screen as if it were this query's.
        setResultsByTab((prev) => ({ ...prev, [activeTab.id]: null }));
        setBannerError(err instanceof Error ? err.message : "Query execution failed.");
      } finally {
        setRunning(false);
      }
    },
    [
      team,
      running,
      activeTab,
      mode,
      environment,
      prodWriteConfirmed,
      rowLimit,
      refreshCatalog,
      refreshHistory,
    ],
  );

  const handleInspect = useCallback(
    async (databaseId: string, ns: string[], name: string, kind: "table" | "view") => {
      setObjectLoading(true);
      setObjectError(null);
      try {
        const details = await fetchObjectDetails(databaseId, ns, name, kind);
        setObjectDetails(details);
        const key = `${details.databaseName}.${ns.join(".")}.${name}`;
        setColumnCache((prev) => ({ ...prev, [key]: details.columns.map((c) => c.name) }));
      } catch (err) {
        setObjectError(err instanceof Error ? err.message : "Could not inspect object.");
      } finally {
        setObjectLoading(false);
      }
    },
    [],
  );

  const handlePreview = useCallback(
    (databaseName: string, ns: string[], name: string, _kind: "table" | "view") => {
      const ref = qualifiedRef(databaseName, ns, name);
      const sql = `SELECT *\nFROM ${ref}\nLIMIT 100;\n`;
      updateActiveTab({ sql, defaultDatabase: databaseName });
      void runSql(sql, "read", databaseName);
    },
    [updateActiveTab, runSql],
  );

  const handleTemplate = useCallback(
    (sql: string, dbName?: string) => {
      updateActiveTab({ sql, defaultDatabase: dbName ?? activeTab.defaultDatabase });
      if (canWrite) setMode("write");
    },
    [updateActiveTab, activeTab.defaultDatabase, canWrite],
  );

  const handleFormat = useCallback(() => {
    try {
      const formatted = formatSql(activeTab.sql, { language: "postgresql", keywordCase: "upper" });
      updateActiveTab({ sql: formatted + "\n" });
    } catch {
      /* keep user SQL untouched if DuckDB-specific syntax isn't formatted */
    }
  }, [activeTab.sql, updateActiveTab]);

  const handleSave = async () => {
    setSaveError(null);
    const cleanName = saveName.trim();
    if (!cleanName) {
      setSaveError("Give this query a name.");
      return;
    }
    try {
      if (activeTab.savedId) {
        const updated = await updateSavedQuery(activeTab.savedId, {
          name: cleanName,
          description: saveDesc.trim() || null,
          sql: activeTab.sql,
          defaultDatabase: activeTab.defaultDatabase,
        });
        updateActiveTab({ title: updated.name, savedDescription: updated.description });
      } else {
        const created = await createSavedQuery({
          name: cleanName,
          description: saveDesc.trim() || null,
          sql: activeTab.sql,
          defaultDatabase: activeTab.defaultDatabase,
        });
        updateActiveTab({ title: created.name, savedId: created.id, savedDescription: created.description });
      }
      setSaveDialogOpen(false);
      void refreshSaved();
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Could not save query.");
    }
  };

  const activeResult = resultsByTab[activeTab.id] ?? null;

  return (
    <div className="sql-workbench-host">
      <div className="sql-subnav" role="tablist" aria-label="SQL Workbench views">
        <button
          type="button"
          role="tab"
          aria-selected={page === "workbench"}
          className={`sql-subnav-btn${page === "workbench" ? " active" : ""}`}
          onClick={() => setPage("workbench")}
        >
          Workbench
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={page === "saved"}
          className={`sql-subnav-btn${page === "saved" ? " active" : ""}`}
          onClick={() => {
            setPage("saved");
            void refreshSaved();
          }}
        >
          Saved ({savedQueries.length})
        </button>
        <button
          type="button"
          role="tab"
          aria-selected={page === "history"}
          className={`sql-subnav-btn${page === "history" ? " active" : ""}`}
          onClick={() => {
            setPage("history");
            void refreshHistory();
          }}
        >
          History
        </button>
      </div>

      {bannerError && (
        <div className="banner-bar alert error" role="alert">
          <span>{bannerError}</span>
          <button type="button" className="button ghost small" onClick={() => setBannerError(null)}>
            Dismiss
          </button>
        </div>
      )}

      {page === "saved" ? (
        <div className="main-scroll">
          <SavedQueries
            queries={savedQueries}
            loading={savedLoading}
            canWrite={canWrite}
            onRefresh={() => void refreshSaved()}
            onOpen={(q) => openInNewTab(q.name, q.sql, q.defaultDatabase, q.id, q.description)}
            onDelete={async (id, confirmName) => {
              await deleteSavedQuery(id, confirmName);
              await refreshSaved();
            }}
          />
        </div>
      ) : page === "history" ? (
        <div className="main-scroll">
          <QueryHistory
            queries={history}
            loading={historyLoading}
            onRefresh={() => void refreshHistory()}
            onOpen={(q) => openInNewTab(`History · ${q.id.slice(0, 8)}`, q.sql, q.defaultDatabase)}
          />
        </div>
      ) : (
        <div className="ide-layout">
          <CatalogTree
            databases={databases}
            loading={catalogLoading}
            canWrite={canWrite}
            mobileOpen={catalogOpen}
            onCloseMobile={() => setCatalogOpen(false)}
            onRefresh={() => void refreshCatalog(true)}
            onPreview={(db, ns, name, kind) => {
              setCatalogOpen(false);
              handlePreview(db, ns, name, kind);
            }}
            onInsert={(text) => {
              setCatalogOpen(false);
              editorRef.current?.insertAtCursor(text);
            }}
            onInspect={(db, ns, name, kind) => {
              setCatalogOpen(false);
              void handleInspect(db, ns, name, kind);
            }}
            onTemplate={(sql, dbName) => {
              setCatalogOpen(false);
              handleTemplate(sql, dbName);
            }}
          />

          <section className="workspace-pane">
            <div className="worksheet-tabs">
              {tabs.map((t) => (
                <div key={t.id} className={t.id === activeTab.id ? "worksheet-tab active" : "worksheet-tab"}>
                  <button
                    type="button"
                    className="worksheet-tab-label"
                    onClick={() => setActiveTabId(t.id)}
                  >
                    {t.title}
                  </button>
                  {tabs.length > 1 && (
                    <button
                      type="button"
                      className="worksheet-tab-close"
                      aria-label={`Close ${t.title}`}
                      onClick={() => {
                        const remaining = tabs.filter((x) => x.id !== t.id);
                        setTabs(remaining);
                        if (activeTabId === t.id) setActiveTabId(remaining[0].id);
                      }}
                    >
                      ×
                    </button>
                  )}
                </div>
              ))}
              <button
                type="button"
                className="worksheet-tab-add"
                title="New worksheet"
                onClick={() => {
                  const created = newTab({ title: `Worksheet ${tabs.length + 1}` });
                  setTabs((prev) => [...prev, created]);
                  setActiveTabId(created.id);
                }}
              >
                +
              </button>
            </div>

            <div className="editor-toolbar">
              <div className="toolbar-group">
                <button
                  type="button"
                  className="button quiet small mobile-only-btn"
                  aria-expanded={catalogOpen}
                  onClick={() => setCatalogOpen((v) => !v)}
                >
                  Catalog ({databases.length})
                </button>
                <button
                  type="button"
                  className="button primary small"
                  disabled={running}
                  onClick={() => void runSql(editorRef.current?.getSelectionOrAll() || activeTab.sql)}
                >
                  {running ? "Running…" : "▶ Run"}
                </button>
                <button type="button" className="button quiet small" onClick={handleFormat}>
                  Format
                </button>
                {canWrite && (
                  <button
                    type="button"
                    className="button quiet small"
                    onClick={() => {
                      setSaveName(activeTab.savedId ? activeTab.title : "");
                      setSaveDesc(activeTab.savedDescription ?? "");
                      setSaveError(null);
                      setSaveDialogOpen(true);
                    }}
                  >
                    Save
                  </button>
                )}
              </div>

              <div className="toolbar-group">
                <label className="toolbar-select">
                  <span>Database</span>
                  <select
                    value={activeTab.defaultDatabase ?? ""}
                    onChange={(e) => updateActiveTab({ defaultDatabase: e.target.value || null })}
                    aria-label="Default database"
                  >
                    <option value="">All attached</option>
                    {databases.map((d) => (
                      <option key={d.id} value={d.name}>
                        {d.name}
                        {d.shared ? " (shared)" : ""}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="toolbar-select">
                  <span>Limit</span>
                  <select
                    value={rowLimit}
                    onChange={(e) => setRowLimit(Number(e.target.value))}
                    aria-label="Row limit"
                  >
                    {[100, 1000, 5000, limits.maxRows]
                      .filter((v, i, arr) => v <= limits.maxRows && arr.indexOf(v) === i)
                      .map((v) => (
                        <option key={v} value={v}>
                          {v.toLocaleString()} rows
                        </option>
                      ))}
                  </select>
                </label>

                <div className="mode-toggle" role="group" aria-label="Execution mode">
                  <button
                    type="button"
                    className={mode === "read" ? "mode-btn active" : "mode-btn"}
                    onClick={() => {
                      setMode("read");
                      setProdWriteConfirmed(false);
                    }}
                  >
                    Read-only
                  </button>
                  <button
                    type="button"
                    className={mode === "write" ? "mode-btn write active" : "mode-btn write"}
                    disabled={!canWrite}
                    title={canWrite ? "Allow CREATE, ALTER, INSERT, UPDATE, DELETE, MERGE, DROP" : "Writers and admins only"}
                    onClick={() => setMode("write")}
                  >
                    Write
                  </button>
                </div>
              </div>
            </div>

            {mode === "write" && environment === "production" && (
              <div className="prod-write-banner" role="alert">
                <div>
                  <strong>Production Write mode active.</strong> Queries can modify or drop tables and views in{" "}
                  <code>production</code>.
                </div>
                <label className="prod-confirm-check">
                  <input
                    type="checkbox"
                    checked={prodWriteConfirmed}
                    onChange={(e) => setProdWriteConfirmed(e.target.checked)}
                  />
                  <span>I understand and want to execute writes in Production</span>
                </label>
              </div>
            )}

            <div className="editor-pane">
              <SqlEditor
                editorRef={editorRef}
                value={activeTab.sql}
                onChange={(val) => updateActiveTab({ sql: val })}
                onRun={(selectedOrAll) => void runSql(selectedOrAll)}
                databases={databases}
                defaultDatabase={activeTab.defaultDatabase}
                columnCache={columnCache}
              />
            </div>

            <div className="results-pane">
              <ResultsGrid result={activeResult} running={running} />
            </div>
          </section>

          <ObjectDrawer
            details={objectDetails}
            loading={objectLoading}
            error={objectError}
            onClose={() => {
              setObjectDetails(null);
              setObjectError(null);
            }}
            onRunSql={(sql, dbName) => {
              const targetDb = dbName ?? objectDetails?.databaseName ?? activeTab.defaultDatabase;
              updateActiveTab({ sql, defaultDatabase: targetDb });
              void runSql(sql, "read", targetDb);
            }}
            onInsertSql={(sql) => {
              editorRef.current?.insertAtCursor(sql);
            }}
          />
        </div>
      )}

      {saveDialogOpen && (
        <div className="modal-backdrop">
          <div className="modal-card card" role="dialog" aria-label="Save query">
            <h3>{activeTab.savedId ? "Update saved query" : "Save query for team"}</h3>
            <p className="hint">
              Saved queries are shared with all members of this team in <strong>{environment}</strong>.
            </p>
            {saveError && <div className="alert error">{saveError}</div>}
            <label className="field">
              <span>Name</span>
              <input
                type="text"
                value={saveName}
                onChange={(e) => setSaveName(e.target.value)}
                placeholder="e.g. Daily substation load"
                autoFocus
              />
            </label>
            <label className="field">
              <span>Description (optional)</span>
              <input
                type="text"
                value={saveDesc}
                onChange={(e) => setSaveDesc(e.target.value)}
                placeholder="What this query answers"
              />
            </label>
            <div className="modal-actions">
              <button type="button" className="button ghost" onClick={() => setSaveDialogOpen(false)}>
                Cancel
              </button>
              <button type="button" className="button primary" onClick={() => void handleSave()}>
                {activeTab.savedId ? "Update" : "Save"}
              </button>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
