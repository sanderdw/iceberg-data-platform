import { useMemo, useState } from "react";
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

export function CatalogTree({
  databases,
  loading,
  canWrite,
  mobileOpen,
  onCloseMobile,
  onRefresh,
  onPreview,
  onBuild,
  onInsert,
  onInspect,
  onTemplate,
}: {
  databases: CatalogDatabase[];
  loading: boolean;
  canWrite: boolean;
  mobileOpen?: boolean;
  onCloseMobile?: () => void;
  onRefresh: () => void;
  onPreview: (dbName: string, namespace: string[], name: string, kind: "table" | "view") => void;
  onBuild: (table: Relation) => void;
  onInsert: (qualified: string) => void;
  onInspect: (dbName: string, namespace: string[], name: string, kind: "table" | "view") => void;
  onTemplate: (sql: string, dbName?: string) => void;
}) {
  const [filter, setFilter] = useState("");
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>({});

  const toggle = (key: string) => setCollapsed((prev) => ({ ...prev, [key]: !prev[key] }));

  const filtered = useMemo(() => {
    const q = filter.trim().toLowerCase();
    if (!q) return databases;
    return databases
      .map((db) => {
        const dbHit = db.name.toLowerCase().includes(q);
        const namespaces = db.namespaces
          .map((ns) => {
            const nsHit = dbHit || ns.label.toLowerCase().includes(q);
            const tables = nsHit ? ns.tables : ns.tables.filter((t) => t.toLowerCase().includes(q));
            const views = nsHit ? ns.views : ns.views.filter((v) => v.toLowerCase().includes(q));
            return { ...ns, tables, views };
          })
          .filter((ns) => dbHit || ns.label.toLowerCase().includes(q) || ns.tables.length > 0 || ns.views.length > 0);
        return { ...db, namespaces };
      })
      .filter((db) => db.name.toLowerCase().includes(q) || db.namespaces.length > 0);
  }, [databases, filter]);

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
              const nsClosed = Boolean(collapsed[nsKey]);
              return (
                <div className="tree-ns" key={nsKey}>
                  <div className="tree-row ns-row">
                    <button
                      type="button"
                      className="tree-expand"
                      onClick={() => toggle(nsKey)}
                      aria-expanded={!nsClosed}
                    >
                      <span className="tree-caret">{nsClosed ? "▸" : "▾"}</span>
                      <span className="tree-ns-name">{ns.label}</span>
                      <span className="tree-count">{ns.tables.length + ns.views.length}</span>
                    </button>
                    {canWrite && !db.shared && (
                      <button
                        type="button"
                        className="tree-mini-btn"
                        title={`Create table in ${db.name}.${ns.label}`}
                        onClick={() =>
                          onTemplate(
                            `CREATE TABLE ${quoteIdent(db.name)}.${quoteIdent(ns.label)}.new_table (\n  id BIGINT,\n  name VARCHAR,\n  created_at TIMESTAMP\n);\n`,
                            db.name,
                          )
                        }
                      >
                        + Table
                      </button>
                    )}
                  </div>
                  {!nsClosed && (
                    <div className="tree-objects">
                      {ns.tables.map((t) => {
                        const qref = qualifiedRef(db.name, ns.name, t);
                        return (
                          <div className="tree-row obj-row" key={`t:${t}`}>
                            <button
                              type="button"
                              className="tree-obj-btn"
                              onClick={() => onInspect(db.name, ns.name, t, "table")}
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
                                onClick={() => onBuild({ database: db.id, namespace: ns.name, name: t, kind: "table" })}
                              >
                                <Icon kind="builder" />
                              </button>
                              <button
                                type="button"
                                className="tree-icon-btn"
                                title="Preview 100 rows"
                                onClick={() => onPreview(db.name, ns.name, t, "table")}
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
                        const qref = qualifiedRef(db.name, ns.name, v);
                        return (
                          <div className="tree-row obj-row" key={`v:${v}`}>
                            <button
                              type="button"
                              className="tree-obj-btn"
                              onClick={() => onInspect(db.name, ns.name, v, "view")}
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
                                onClick={() => onBuild({ database: db.id, namespace: ns.name, name: v, kind: "view" })}
                              >
                                <Icon kind="builder" />
                              </button>
                              <button
                                type="button"
                                className="tree-icon-btn"
                                title="Preview 100 rows"
                                onClick={() => onPreview(db.name, ns.name, v, "view")}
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
            {onCloseMobile && (
              <button
                type="button"
                className="button quiet small mobile-only-btn"
                onClick={onCloseMobile}
                aria-label="Close catalog"
              >
                Close
              </button>
            )}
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
}
