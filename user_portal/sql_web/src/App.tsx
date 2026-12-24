import { Activity, useCallback, useEffect, useMemo, useRef, useState } from "react";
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
import { CatalogTree, type CatalogActions } from "./components/CatalogTree";
import { SourcePicker } from "./components/BuilderForms";
import { QueryBuilder, revise, visualTab, type VisualTab } from "./components/QueryBuilder";
import { Icon } from "./components/Icon";
import {
  compile,
  detailsPlan,
  fromCell,
  initialPlan,
  loadSource,
  resolvePlan,
  serialize,
  stages,
  type QueryPlan,
  type Relation,
  type Source,
} from "./builder";
import { ObjectDrawer } from "./components/ObjectDrawer";
import { QueryHistory } from "./components/QueryHistory";
import { ResultsGrid } from "./components/ResultsGrid";
import { SavedQueries } from "./components/SavedQueries";
import { SqlEditor, type SqlEditorHandle } from "./components/SqlEditor";
import { identifier, type Result } from "./resultData";

const WRITERS = new Set(["writer", "admin", "bucket-admin"]);
const TABS_STORAGE_KEY = "iceberg-sql-tabs-v2";

function isResult(run?: QueryRun | null): run is Result {
  return run?.status === "success" && !!run.columns?.length && !!run.rows;
}

type WorksheetTab = {
  visual?: VisualTab;
  id: string;
  title: string;
  sql: string;
  defaultDatabase: string | null;
  savedId?: string;
  savedDescription?: string | null;
  temporary?: boolean;
};

type SubPage = "workbench" | "saved" | "history";

export type PendingQuery = {
  id: number;
  sql: string;
  database?: string | null;
  title?: string;
};

export type SqlWorkbenchProps = {
  userId?: string;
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
    visual: partial.visual,
    id: `tab-${Math.random().toString(36).slice(2, 10)}`,
    title: partial.title ?? "Worksheet",
    sql: partial.sql ?? "",
    defaultDatabase: partial.defaultDatabase ?? null,
    savedId: partial.savedId,
    savedDescription: partial.savedDescription,
    temporary: partial.temporary,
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
  userId,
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
  const [runningTab, setRunningTab] = useState<string | null>(null);
  const [choosingSource, setChoosingSource] = useState(false);
  const [opening, setOpening] = useState(false);
  const [inspection, setInspection] = useState<{ tabId: string; title: string; result?: QueryRun }>();
  const running = runningTab !== null;
  const [resultsByTab, setResultsByTab] = useState<
    Record<string, { current: QueryRun; previous?: Result; source?: string }>
  >({});
  const [pinned, setPinned] = useState<Result>();
  const [expanded, setExpanded] = useState(false);
  const expertKey = `iceberg-sql-expert:${userId}`;
  const [expert, setExpert] = useState(() => {
    try {
      return !!userId && localStorage.getItem(expertKey) === "true";
    } catch {
      return false;
    }
  });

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
  const visual = activeTab.visual;
  const inspecting = inspection?.tabId === activeTab.id ? inspection : undefined;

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
      // Drafts can contain literal result values. Keep them out of browser storage.
      localStorage.setItem(TABS_STORAGE_KEY, JSON.stringify(tabs.filter((t) => !t.temporary).slice(0, 12)));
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
    (
      title: string,
      sql: string,
      defaultDatabase: string | null = null,
      savedId?: string,
      desc?: string | null,
      temporary = false,
      builder?: QueryPlan,
    ) => {
      const created = newTab({
        title,
        sql,
        defaultDatabase,
        savedId,
        savedDescription: desc,
        temporary,
        visual: builder ? visualTab(builder) : undefined,
      });
      setExpanded(false);
      setTabs((prev) => [...prev, created]);
      setActiveTabId(created.id);
      setPage("workbench");
      return created;
    },
    [],
  );

  function startVisual(plan: QueryPlan, saved?: SavedQuery) {
    const sql = compile(plan);
    setChoosingSource(false);
    setMode("read");
    setProdWriteConfirmed(false);
    setBannerError(null);
    openInNewTab(
      saved?.name ?? plan.source.name,
      sql,
      plan.source.databaseName,
      saved?.id,
      saved?.description,
      true,
      plan,
    );
  }
  const newVisual = (source: Source) => startVisual(initialPlan(source, Math.min(limits.defaultRows, limits.maxRows)));
  async function buildFrom(table: Relation) {
    setCatalogOpen(false);
    setObjectDetails(null);
    setOpening(true);
    try {
      newVisual(await loadSource(table));
    } catch (e) {
      setBannerError(e instanceof Error ? e.message : "Unable to open table.");
    } finally {
      setOpening(false);
    }
  }
  async function openSaved(saved: SavedQuery) {
    if (!saved.builder) {
      openInNewTab(saved.name, saved.sql, saved.defaultDatabase, saved.id, saved.description);
      return;
    }
    setOpening(true);
    try {
      startVisual(await resolvePlan(saved.builder, limits.maxRows), saved);
    } catch (e) {
      setMode("read");
      openInNewTab(saved.name + " · SQL copy", saved.sql, saved.defaultDatabase, undefined, undefined, true);
      setBannerError(
        `${e instanceof Error ? e.message : "Cannot open visual steps."} Opened a separate copy of the saved SQL.`,
      );
    } finally {
      setOpening(false);
    }
  }
  function changeVisual(next: VisualTab) {
    try {
      const sql = compile(next.plan);
      updateActiveTab({ visual: next, sql });
      setInspection(undefined);
      setBannerError(null);
      setExpanded(false);
    } catch (e) {
      setBannerError(e instanceof Error ? e.message : "Check the query steps.");
    }
  }

  useEffect(() => {
    if (!pendingQuery || pendingQuery.id === lastPendingId.current) return;
    lastPendingId.current = pendingQuery.id;
    openInNewTab(pendingQuery.title || "Query", pendingQuery.sql, pendingQuery.database ?? null);
  }, [pendingQuery, openInNewTab]);

  const runSql = useCallback(
    async (
      sqlOverride?: string,
      modeOverride?: "read" | "write",
      defaultDbOverride?: string | null,
      source?: string,
      options?: { plan?: QueryPlan; preview?: string; target?: WorksheetTab },
    ) => {
      if (!team || running) return;
      const target = options?.target ?? activeTab;
      const plan = options?.plan;
      const execMode = plan ? "read" : (modeOverride ?? mode);
      if (!plan && !(sqlOverride ?? target.sql).trim()) return;
      if (execMode === "write" && environment === "production" && !prodWriteConfirmed) {
        setBannerError("Confirm production writes in the banner above the editor before executing.");
        return;
      }
      setBannerError(null);
      setRunningTab(target.id);
      const preview = options?.preview;
      setInspection(preview ? { tabId: target.id, title: preview } : undefined);
      try {
        const sqlToRun = plan ? compile(plan) : (sqlOverride ?? target.sql).trim();
        if (plan) {
          const current = await resolvePlan(serialize(plan), limits.maxRows);
          if (compile(current) !== sqlToRun)
            throw Error("The catalog changed. Reopen this query to review the new SQL.");
        }
        const res = await executeQuery({
          sql: sqlToRun,
          mode: execMode,
          defaultDatabase: defaultDbOverride !== undefined ? defaultDbOverride : target.defaultDatabase,
          // With no SQL LIMIT, request the full grid allowance instead of the editor's default.
          limit: plan ? (plan.limit ?? limits.maxRows) : rowLimit,
        });
        if (preview) setInspection({ tabId: target.id, title: preview, result: res });
        else
          setResultsByTab((prev) => {
            const prior = prev[target.id];
            const previous = isResult(prior?.current) ? prior.current : prior?.previous;
            return { ...prev, [target.id]: { current: res, previous, source } };
          });
        if (execMode === "write" && res.status === "success") {
          void refreshCatalog(true);
        }
        void refreshHistory();
      } catch (err) {
        // A refused query must not leave the previous result on screen as if it were this query's.
        if (preview) setInspection(undefined);
        else
          setResultsByTab((prev) => {
            const next = { ...prev };
            delete next[target.id];
            return next;
          });
        setBannerError(err instanceof Error ? err.message : "Query execution failed.");
      } finally {
        setRunningTab(null);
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
      limits.maxRows,
      refreshCatalog,
      refreshHistory,
    ],
  );

  const handleInspect = useCallback(async (databaseId: string, ns: string[], name: string, kind: "table" | "view") => {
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
  }, []);

  const handlePreview = useCallback(
    (databaseName: string, ns: string[], name: string, kind: "table" | "view") => {
      const ref = [databaseName, ns.join("."), name].map(identifier).join(".");
      const owned = databases.some((db) => db.name === databaseName && !db.shared);
      const sql = `SELECT *\nFROM ${ref}\nLIMIT 100;\n`;
      const target = visual ? openInNewTab(name, sql, databaseName) : undefined;
      if (!target) updateActiveTab({ sql, defaultDatabase: databaseName });
      void runSql(sql, "read", databaseName, kind === "table" && owned ? ref : undefined, { target });
    },
    [updateActiveTab, runSql, databases, visual, openInNewTab],
  );

  const handleTemplate = useCallback(
    (sql: string, dbName?: string) => {
      if (visual) openInNewTab("SQL template", sql, dbName ?? activeTab.defaultDatabase);
      else updateActiveTab({ sql, defaultDatabase: dbName ?? activeTab.defaultDatabase });
      if (canWrite) setMode("write");
    },
    [updateActiveTab, activeTab.defaultDatabase, canWrite, visual, openInNewTab],
  );

  const handleFormat = useCallback(() => {
    try {
      const formatted = formatSql(activeTab.sql, { language: "postgresql", keywordCase: "upper" });
      updateActiveTab({ sql: formatted + "\n" });
    } catch {
      /* keep user SQL untouched if DuckDB-specific syntax isn't formatted */
    }
  }, [activeTab.sql, updateActiveTab]);

  const openSave = () => {
    setSaveName(activeTab.savedId ? activeTab.title : "");
    setSaveDesc(activeTab.savedDescription ?? "");
    setSaveError(null);
    setSaveDialogOpen(true);
  };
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
          description: saveDesc.trim(),
          builder: visual ? serialize(visual.plan) : undefined,
          sql: activeTab.sql,
          defaultDatabase: activeTab.defaultDatabase,
        });
        updateActiveTab({
          title: updated.name,
          savedDescription: updated.description,
          visual: visual && { ...visual, initial: visual.plan },
        });
      } else {
        const created = await createSavedQuery({
          name: cleanName,
          description: saveDesc.trim(),
          builder: visual ? serialize(visual.plan) : undefined,
          sql: activeTab.sql,
          defaultDatabase: activeTab.defaultDatabase,
        });
        updateActiveTab({
          title: created.name,
          savedId: created.id,
          savedDescription: created.description,
          visual: visual && { ...visual, initial: visual.plan },
        });
      }
      setSaveDialogOpen(false);
      void refreshSaved();
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : "Could not save query.");
    }
  };

  const activeRun = resultsByTab[activeTab.id];
  const activeResult = activeRun?.current ?? null;
  const isExpanded = expanded && !!(activeResult || inspecting?.result);
  const currentVisualResult = visual && isResult(activeResult) && activeResult.sql.trim() === activeTab.sql.trim();
  const insertSql = (sql: string) => {
    if (visual) openInNewTab("SQL draft", sql, activeTab.defaultDatabase, undefined, undefined, true);
    else editorRef.current?.insertAtCursor(sql);
  };

  // Every keystroke in the editor renders App. Handlers that never change let the catalog skip that render.
  const latest = useRef<CatalogActions>(null!);
  latest.current = {
    onCloseMobile: () => setCatalogOpen(false),
    onRefresh: () => void refreshCatalog(true),
    onBuild: (table) => void buildFrom(table),
    onPreview: (db, ns, name, kind) => {
      setCatalogOpen(false);
      handlePreview(db, ns, name, kind);
    },
    onInsert: (text) => {
      setCatalogOpen(false);
      insertSql(text);
    },
    onInspect: (db, ns, name, kind) => {
      setCatalogOpen(false);
      void handleInspect(db, ns, name, kind);
    },
    onTemplate: (sql, dbName) => {
      setCatalogOpen(false);
      handleTemplate(sql, dbName);
    },
  };
  const [catalogActions] = useState<CatalogActions>(() => ({
    onCloseMobile: () => latest.current.onCloseMobile(),
    onRefresh: () => latest.current.onRefresh(),
    onBuild: (...args) => latest.current.onBuild(...args),
    onPreview: (...args) => latest.current.onPreview(...args),
    onInsert: (...args) => latest.current.onInsert(...args),
    onInspect: (...args) => latest.current.onInspect(...args),
    onTemplate: (...args) => latest.current.onTemplate(...args),
  }));

  return (
    <div className="sql-workbench-host">
      <div className="sql-subnav">
        <div className="sql-pages" role="tablist" aria-label="SQL Workbench views">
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
        <label className="sql-expert" title="Show Parquet export layout and catalog snapshot details">
          Expert mode
          <button
            type="button"
            className="switch"
            aria-label="Expert mode"
            role="switch"
            aria-checked={expert}
            onClick={() => {
              setExpert(!expert);
              try {
                if (userId) localStorage.setItem(expertKey, String(!expert));
              } catch {
                /* Session only. */
              }
            }}
          />
        </label>
      </div>

      {choosingSource && (
        <SourcePicker
          title="New visual query"
          databases={databases}
          pick={newVisual}
          close={() => setChoosingSource(false)}
        />
      )}
      {opening && (
        <div className="hint pad" role="status">
          Opening visual query…
        </div>
      )}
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
            onOpen={(q) => void openSaved(q)}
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
            actions={catalogActions}
          />

          <section className={isExpanded ? "workspace-pane expanded" : "workspace-pane"}>
            <div className="worksheet-tabs">
              {tabs.map((t) => (
                <div key={t.id} className={t.id === activeTab.id ? "worksheet-tab active" : "worksheet-tab"}>
                  <button
                    type="button"
                    className="worksheet-tab-label"
                    onClick={() => {
                      setActiveTabId(t.id);
                      setExpanded(false);
                    }}
                  >
                    {t.visual && <Icon kind="builder" />}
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
                        setResultsByTab((prev) => {
                          const next = { ...prev };
                          delete next[t.id];
                          return next;
                        });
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

            {visual ? (
              <QueryBuilder
                key={activeTab.id}
                tab={visual}
                sql={activeTab.sql}
                databases={databases}
                maxRows={limits.maxRows}
                running={running || !visible}
                canSave={canWrite}
                onSave={openSave}
                onChange={changeVisual}
                onSource={() => setChoosingSource(true)}
                onCatalog={() => setCatalogOpen(true)}
                onCopy={(sql) => {
                  setMode("read");
                  openInNewTab(activeTab.title + " · SQL", sql, activeTab.defaultDatabase, undefined, undefined, true);
                }}
                onRun={(plan, stage) =>
                  void runSql(undefined, "read", undefined, undefined, {
                    plan,
                    preview: stage ? `Preview · ${stages[stage]} · up to ${plan.limit} rows` : undefined,
                  })
                }
              />
            ) : (
              <>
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
                    <button className="button quiet small" type="button" onClick={() => setChoosingSource(true)}>
                      <Icon kind="builder" />
                      Visual query
                    </button>
                    {canWrite && (
                      <button type="button" className="button quiet small" onClick={openSave}>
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
                        title={
                          canWrite
                            ? "Allow CREATE, ALTER, INSERT, UPDATE, DELETE, MERGE, DROP"
                            : "Writers and admins only"
                        }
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
              </>
            )}
            {inspecting ? (
              <div className="builder-context result-tools">
                <strong>{inspecting.title}</strong>
                <button
                  className="result-link result-end"
                  disabled={running}
                  onClick={() => {
                    setInspection(undefined);
                    setExpanded(false);
                  }}
                >
                  {activeResult ? "Back to results" : "Close preview"}
                </button>
              </div>
            ) : (
              visual &&
              activeResult &&
              !currentVisualResult &&
              activeResult.sql.trim() !== activeTab.sql.trim() && (
                <div className="builder-context changed" role="status">
                  Query changed. Showing the previous run.
                </div>
              )
            )}
            {inspecting && (
              <ResultsGrid
                result={inspecting.result ?? null}
                running={!inspecting.result}
                expert={expert}
                expanded={isExpanded}
                onExpand={() => setExpanded(!isExpanded)}
              />
            )}

            {tabs.map((t) => {
              const active = t.id === activeTab.id;
              const run = resultsByTab[t.id],
                result = run?.current ?? null;
              if (!active && !result) return null;
              const otherPin = pinned && pinned.id !== result?.id;
              return (
                <Activity key={t.id} mode={active && !inspecting ? "visible" : "hidden"}>
                  <ResultsGrid
                    result={result}
                    running={runningTab === t.id && inspection?.tabId !== t.id}
                    visual={!!t.visual}
                    onAddCondition={
                      active && visual && currentVisualResult && !running
                        ? (f) => changeVisual(revise(visual, fromCell(visual.plan, f)))
                        : undefined
                    }
                    onDrill={
                      active && visual && currentVisualResult && visual.plan.measures.length && !running
                        ? (row) =>
                            void runSql(undefined, "read", undefined, undefined, {
                              plan: detailsPlan(visual.plan, row, limits.defaultRows),
                              preview: "Contributing rows · up to " + limits.defaultRows,
                            })
                        : undefined
                    }
                    expert={expert}
                    baseline={otherPin ? pinned : run?.previous}
                    pinned={!!pinned && !otherPin}
                    onPin={() => setPinned(isResult(result) && pinned?.id !== result.id ? result : undefined)}
                    onUnpinBaseline={otherPin ? () => setPinned(undefined) : undefined}
                    editableTable={canWrite && mode === "write" ? run?.source : undefined}
                    expanded={isExpanded}
                    onExpand={() => setExpanded(!isExpanded)}
                    onDraft={(sql, write) => {
                      setProdWriteConfirmed(false);
                      setMode(write ? "write" : "read");
                      openInNewTab(
                        write ? "Review UPDATE" : "Result draft",
                        sql,
                        result?.defaultDatabase,
                        undefined,
                        undefined,
                        true,
                      );
                    }}
                  />
                </Activity>
              );
            })}
          </section>

          <ObjectDrawer
            expert={expert}
            onBuild={() => {
              if (objectDetails) void buildFrom(objectDetails);
            }}
            details={objectDetails}
            loading={objectLoading}
            error={objectError}
            onClose={() => {
              setObjectDetails(null);
              setObjectError(null);
            }}
            onPreview={() => {
              if (!objectDetails) return;
              handlePreview(
                objectDetails.databaseName,
                objectDetails.namespace,
                objectDetails.name,
                objectDetails.kind,
              );
              setObjectDetails(null);
            }}
            onRunSql={(sql, dbName) => {
              const targetDb = dbName ?? objectDetails?.databaseName ?? activeTab.defaultDatabase;
              const target = visual ? openInNewTab("Object query", sql, targetDb) : undefined;
              if (!target) updateActiveTab({ sql, defaultDatabase: targetDb });
              void runSql(sql, "read", targetDb, undefined, { target });
            }}
            onInsertSql={insertSql}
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
