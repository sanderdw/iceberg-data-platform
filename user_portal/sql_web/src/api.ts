import type { SavedPlan } from "./builder";

export type Environment = "development" | "acceptance" | "production";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.status = status;
  }
}

export async function api<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  if (init.method && init.method !== "GET" && init.method !== "HEAD") {
    headers.set("X-Portal-Request", "1");
    if (!headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
  }
  const response = await fetch(path, {
    credentials: "same-origin",
    ...init,
    body: init.method && init.method !== "GET" && init.method !== "HEAD" ? (init.body ?? "{}") : init.body,
    headers,
  });
  const text = await response.text();
  let data: unknown = {};
  if (text) {
    try {
      data = JSON.parse(text);
    } catch {
      data = { error: text };
    }
  }
  if (!response.ok) {
    const body = data as { error?: string };
    throw new ApiError(response.status, body.error || `Request failed (${response.status}).`);
  }
  return data as T;
}

export type SqlLimits = {
  defaultRows: number;
  maxRows: number;
  maxResultBytes: number;
  queryTimeout: number;
  maxQueryTimeout: number;
};

export type CatalogNamespace = {
  name: string[];
  label: string;
  tables: string[];
  views: string[];
};

export type CatalogDatabase = {
  id: string;
  /** The name to use in SQL; unique within the team and environment. */
  name: string;
  /** The database's own name, when a clash gave it a different SQL name. */
  label: string;
  shared: boolean;
  namespaces: CatalogNamespace[];
};

export type CatalogTreeResponse = {
  team: string;
  environment: Environment;
  databases: CatalogDatabase[];
};

export type ObjectDetails = {
  kind: "table" | "view";
  database: string;
  databaseName: string;
  shared: boolean;
  namespace: string[];
  name: string;
  formatVersion: number | null;
  description: string | null;
  columns: { name: string; type: string; nullable: boolean; doc: string | null }[];
  /** The newest 12, newest first; `snapshotCount` counts them all. */
  snapshots: {
    id: string;
    timestampMs: number | null;
    operation: string | null;
    /** Live rows: null when the snapshot has equality deletes. */
    rowCount: number | null;
    current: boolean;
    dataFiles?: string;
    deleteFiles?: string;
    fileBytes?: string;
  }[];
  snapshotCount: number;
  /** The table's live row count; null for a view, or when it can't be told from metadata. */
  rowCount?: number | null;
  refs: { name: string; type: string | null; snapshotId: string | null }[];
  producer: {
    name: string;
    node: string | null;
    url: string | null;
    runAt: string | null;
    revision: string | null;
    sourceSystem: { type: string; name: string } | null;
  } | null;
  viewSql: string | null;
  viewDialect: string | null;
  viewVersion: number | null;
};

export type QueryColumn = { name: string; type: string };

export type QueryStatementSummary = {
  index: number;
  kind: string;
  rowCount?: number;
  affectedRows?: number | null;
  truncated?: boolean;
  summary: string;
  durationMs: number;
};

export type QueryRun = {
  id: string;
  team: string;
  environment: Environment;
  ownerId: string;
  ownerName: string;
  mode: "read" | "write";
  defaultDatabase: string | null;
  sql: string;
  status: "running" | "success" | "failed" | "error" | "cancelled";
  statementCount: number;
  rowCount: number;
  affectedRows: number | null;
  truncated: boolean;
  durationMs: number | null;
  error: string | null;
  errorCode: string | null;
  summary: string | null;
  statements: QueryStatementSummary[];
  startedAt: string;
  finishedAt: string | null;
  columns?: QueryColumn[];
  rows?: unknown[][];
};

export type SavedQuery = {
  builder?: SavedPlan;
  id: string;
  team: string;
  environment: Environment;
  name: string;
  description: string | null;
  defaultDatabase: string | null;
  sql: string;
  createdBy: string;
  updatedBy: string;
  createdAt: string;
  updatedAt: string;
};

export const fetchCatalogTree = (refresh = false) =>
  api<CatalogTreeResponse>(`/api/sql/catalog/tree?refresh=${refresh}`);

export const fetchObjectDetails = (
  database: string,
  namespace: string[],
  name: string,
  kind: "table" | "view",
) => {
  const params = new URLSearchParams({ database, name, kind });
  for (const part of namespace) params.append("namespace", part);
  return api<ObjectDetails>(`/api/sql/catalog/objects?${params.toString()}`);
};

export const executeQuery = (body: {
  sql: string;
  mode: "read" | "write";
  defaultDatabase?: string | null;
  limit?: number;
  timeout?: number;
}) => api<QueryRun>("/api/sql/queries", { method: "POST", body: JSON.stringify(body) });

export const cancelQuery = (queryId: string) =>
  api<{ queryId: string; cancelled: boolean }>(`/api/sql/queries/${encodeURIComponent(queryId)}/cancel`, {
    method: "POST",
  });

export const fetchHistory = (limit = 50) =>
  api<{ queries: QueryRun[] }>(`/api/sql/queries?limit=${limit}`);

export const fetchSavedQueries = () =>
  api<{ savedQueries: SavedQuery[] }>("/api/sql/saved-queries");

export const createSavedQuery = (body: {
  builder?: SavedPlan;
  name: string;
  sql: string;
  description?: string | null;
  defaultDatabase?: string | null;
}) => api<SavedQuery>("/api/sql/saved-queries", { method: "POST", body: JSON.stringify(body) });

export const updateSavedQuery = (
  id: string,
  body: { name?: string; sql?: string; description?: string | null; defaultDatabase?: string | null; builder?: SavedPlan },
) => api<SavedQuery>(`/api/sql/saved-queries/${encodeURIComponent(id)}`, { method: "PATCH", body: JSON.stringify(body) });

export const deleteSavedQuery = (id: string, confirmName: string) =>
  api<{ deleted: boolean; savedQuery: string }>(`/api/sql/saved-queries/${encodeURIComponent(id)}`, {
    method: "DELETE",
    body: JSON.stringify({ confirmName }),
  });

export const exportQueryUrl = (queryId: string, format: "csv" | "parquet") =>
  `/api/sql/queries/${encodeURIComponent(queryId)}/export?format=${format}`;

export type ExportLayout = {
  bytes: number;
  groups: {
    rows: number;
    chunks: {
      column: number;
      codec: string;
      type: string;
      min: string | null;
      max: string | null;
      nulls: number | null;
      bytes: number;
      uncompressed: number;
    }[];
  }[];
};

export function fetchExportLayout(id: string, sortColumn: number | null, signal: AbortSignal) {
  const search = sortColumn === null ? "" : `?sortColumn=${sortColumn}`;
  return api<ExportLayout>(`/api/sql/queries/${encodeURIComponent(id)}/storage${search}`, { signal });
}
