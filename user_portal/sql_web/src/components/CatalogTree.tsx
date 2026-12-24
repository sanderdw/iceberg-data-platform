import { memo, useCallback, useDeferredValue, useMemo, useState, type CSSProperties } from "react";
import type { CatalogDatabase } from "../api";
import type { Relation } from "../builder";
import { Icon } from "./Icon";

export function quoteIdent(part: string): string {
  return /^[A-Za-z_][A-Za-z0-9_]*$/.test(part) ? part : `"${part.replace(/"/g, '""')}"`;
}

export function qualifiedRef(dbName: string, namespace: string[], objectName: string): string {
  // DuckDB represents nested Iceberg namespaces as a single dotted schema identifier.
  return `${quoteIdent(dbName)}.${quoteIdent(namespace.join("."))}.${quoteIdent(objectName)}`;
}

export type CatalogActions = {
  onCloseMobile: () => void;
  onRefresh: () => void;
  onPreview: (dbName: string, namespace: string[], name: string, kind: "table" | "view") => void;
  onBuild: (table: Relation) => void;
  onInsert: (qualified: string) => void;
  onInspect: (dbName: string, namespace: string[], name: string, kind: "table" | "view") => void;
  onTemplate: (sql: string, dbName?: string) => void;
};

export const CatalogTree = memo(function CatalogTree({
  databases,
  loading,
  canWrite,
  mobileOpen,
  actions,
}: {
  databases: CatalogDatabase[];
  loading: boolean;
  canWrite: boolean;
  mobileOpen?: boolean;
  actions: CatalogActions;
}) {
  const { onCloseMobile, onRefresh, onTemplate } = actions;
  const [filter, setFilter] = useState("");
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});

  const toggle = useCallback((key: string) => setCollapsed((prev) => ({ ...prev, [key]: !prev[key] })), []);

  // The box shows what was typed first, then the tree catches up.
  const query = useDeferredValue(filter);
  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    if (!q) return databases;
    return databases
      .map((db) => {
        const dbHit = db.name.toLowerCase().includes(q);
        const namespaces = db.namespaces
          .map((ns) => {
            const nsHit = dbHit || ns.label.toLowerCase().includes(q);
            const tables = nsHit ? ns.tables : ns.tables.filter((t) => t.toLowerCase().includes(q));
            const views = nsHit ? ns.views : ns.views.filter((v) => v.toLowerCase().includes(q));
            // The same object lets a namespace with nothing filtered out skip its render.
            if (tables.length === ns.tables.length && views.length === ns.views.length) return ns;
            return { ...ns, tables, views };
          })
          .filter((ns) => dbHit || ns.label.toLowerCase().includes(q) || ns.tables.length > 0 || ns.views.length > 0);
        return { ...db, namespaces };
      })
      .filter((db) => db.name.toLowerCase().includes(q) || db.namespaces.length > 0);
  }, [databases, query]);

  const owned = filtered.filter((d) => !d.shared);
  const shared = filtered.filter((d) => d.shared);

  const renderDb = (db: CatalogDatabase) => {
    const dbKey = `db:${db.id}`;
    const isClosed = Boolean(collapsed[dbKey]);
    return (
      <div className="tree-db" key={db.id}>
        <div className="tree-row db-row">
          <button type="button" className="tree-expand" onClick={() => toggle(dbKey)} aria-expanded={!isClosed}>
            <span className="tree-caret">{isClosed ? "▸" : "▾"}</span>
            <span
              className="tree-db-name"
              title={db.label !== db.name ? `${db.label}, named ${db.name} in SQL` : undefined}
            >
              {db.name}
            </span>
            {db.shared && <span className="chip small-chip">Shared</span>}
          </button>
          {canWrite && !db.shared && (
            <button
              type="button"
              className="tree-mini-btn"
              title={`Create schema in ${db.name}`}
              onClick={() => onTemplate(`CREATE SCHEMA ${quoteIdent(db.name)}.my_schema;\n`, db.name)}
            >
              + Schema
            </button>
          )}
        </div>
        {!isClosed && (
          <div className="tree-children">
            {db.namespaces.length === 0 && <div className="tree-empty">No namespaces</div>}
            {db.namespaces.map((ns) => {
              const nsKey = `${db.id}:${ns.label}`;
              return (
                <Namespace
                  key={nsKey}
                  dbId={db.id}
                  dbName={db.name}
                  ns={ns}
                  closed={Boolean(collapsed[nsKey])}
                  canCreate={canWrite && !db.shared}
                  toggle={toggle}
                  actions={actions}
                />
              );
            })}
          </div>
        )}
      </div>
    );
  };

  return (
    <>
      {mobileOpen && <div className="drawer-backdrop" aria-hidden="true" onClick={onCloseMobile} />}
      <aside className={mobileOpen ? "catalog-pane mobile-open" : "catalog-pane"} aria-label="Catalog explorer">
        <div className="pane-header">
          <h2>Catalog</h2>
          <div className="pane-header-actions">
            <button type="button" className="button quiet small" onClick={onRefresh} disabled={loading}>
              {loading ? "…" : "Refresh"}
            </button>
            <button
              type="button"
              className="button quiet small mobile-only-btn"
              onClick={onCloseMobile}
              aria-label="Close catalog"
            >
              Close
            </button>
          </div>
        </div>
        <div className="catalog-search">
          <input
            type="search"
            value={filter}
            onChange={(e) => setFilter(e.target.value)}
            placeholder="Filter databases, tables, views…"
            aria-label="Filter catalog"
          />
        </div>
        <div className="catalog-scroll">
          {loading && databases.length === 0 && <p className="hint pad">Loading catalog…</p>}
          {!loading && databases.length === 0 && <p className="hint pad">No databases in this environment.</p>}
          {owned.length > 0 && (
            <div className="tree-group">
              <div className="tree-group-label">Team databases</div>
              {owned.map(renderDb)}
            </div>
          )}
          {shared.length > 0 && (
            <div className="tree-group">
              <div className="tree-group-label">Shared with your team · Read-only</div>
              {shared.map(renderDb)}
            </div>
          )}
        </div>
      </aside>
    </>
  );
});

const Namespace = memo(function Namespace({
  dbId,
  dbName,
  ns,
  closed,
  canCreate,
  toggle,
  actions: { onPreview, onBuild, onInsert, onInspect, onTemplate },
}: {
  dbId: string;
  dbName: string;
  ns: CatalogDatabase["namespaces"][number];
  closed: boolean;
  canCreate: boolean;
  toggle: (key: string) => void;
  actions: CatalogActions;
}) {
  const rows = closed ? 1 : 1 + Math.max(1, ns.tables.length + ns.views.length);
  return (
    <div className="tree-ns" style={{ "--rows": rows } as CSSProperties}>
      <div className="tree-row ns-row">
        <button
          type="button"
          className="tree-expand"
          onClick={() => toggle(`${dbId}:${ns.label}`)}
          aria-expanded={!closed}
        >
          <span className="tree-caret">{closed ? "▸" : "▾"}</span>
          <span className="tree-ns-name">{ns.label}</span>
          <span className="tree-count">{ns.tables.length + ns.views.length}</span>
        </button>
        {canCreate && (
          <button
            type="button"
            className="tree-mini-btn"
            title={`Create table in ${dbName}.${ns.label}`}
            onClick={() =>
              onTemplate(
                `CREATE TABLE ${quoteIdent(dbName)}.${quoteIdent(ns.label)}.new_table (\n  id BIGINT,\n  name VARCHAR,\n  created_at TIMESTAMP\n);\n`,
                dbName,
              )
            }
          >
            + Table
          </button>
        )}
      </div>
      {!closed && (
        <div className="tree-objects">
          {ns.tables.map((t) => {
            const qref = qualifiedRef(dbName, ns.name, t);
            return (
              <div className="tree-row obj-row" key={`t:${t}`}>
                <button
                  type="button"
                  className="tree-obj-btn"
                  onClick={() => onInspect(dbName, ns.name, t, "table")}
                  title={`Inspect ${qref}`}
                >
                  <span className="obj-tag table">T</span>
                  <span className="obj-name">{t}</span>
                </button>
                <div className="tree-obj-actions">
                  <button
                    type="button"
                    className="tree-icon-btn"
                    title={`Build query from ${qref}`}
                    onClick={() => onBuild({ database: dbId, namespace: ns.name, name: t, kind: "table" })}
                  >
                    <Icon kind="builder" />
                  </button>
                  <button
                    type="button"
                    className="tree-icon-btn"
                    title="Preview 100 rows"
                    onClick={() => onPreview(dbName, ns.name, t, "table")}
                  >
                    ▶
                  </button>
                  <button
                    type="button"
                    className="tree-icon-btn"
                    title="Insert name at cursor"
                    onClick={() => onInsert(qref)}
                  >
                    +
                  </button>
                </div>
              </div>
            );
          })}
          {ns.views.map((v) => {
            const qref = qualifiedRef(dbName, ns.name, v);
            return (
              <div className="tree-row obj-row" key={`v:${v}`}>
                <button
                  type="button"
                  className="tree-obj-btn"
                  onClick={() => onInspect(dbName, ns.name, v, "view")}
                  title={`Inspect view ${qref}`}
                >
                  <span className="obj-tag view">V</span>
                  <span className="obj-name">{v}</span>
                </button>
                <div className="tree-obj-actions">
                  <button
                    type="button"
                    className="tree-icon-btn"
                    title={`Build query from ${qref}`}
                    onClick={() => onBuild({ database: dbId, namespace: ns.name, name: v, kind: "view" })}
                  >
                    <Icon kind="builder" />
                  </button>
                  <button
                    type="button"
                    className="tree-icon-btn"
                    title="Preview 100 rows"
                    onClick={() => onPreview(dbName, ns.name, v, "view")}
                  >
                    ▶
                  </button>
                  <button
                    type="button"
                    className="tree-icon-btn"
                    title="Insert name at cursor"
                    onClick={() => onInsert(qref)}
                  >
                    +
                  </button>
                </div>
              </div>
            );
          })}
          {ns.tables.length === 0 && ns.views.length === 0 && (
            <div className="tree-empty">Empty namespace</div>
          )}
        </div>
      )}
    </div>
  );
});
