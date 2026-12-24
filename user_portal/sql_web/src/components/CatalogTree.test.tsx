import { act, cleanup, fireEvent, render, screen } from "@testing-library/react";
import { Profiler } from "react";
import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { App } from "../App";
import type { CatalogDatabase } from "../api";
import type { SqlEditorHandle } from "./SqlEditor";
import { CatalogTree, type CatalogActions } from "./CatalogTree";

const drawn = vi.hoisted(() => ({ icons: 0 }));
vi.mock("./Icon", () => ({
  Icon: ({ kind }: { kind: string }) => {
    if (kind === "builder") drawn.icons++;
    return <i />;
  },
}));

let inserted: string[] = [];
vi.mock("./SqlEditor", () => ({
  SqlEditor: ({
    value,
    onChange,
    editorRef,
  }: {
    value: string;
    onChange: (sql: string) => void;
    editorRef: { current: SqlEditorHandle | null };
  }) => {
    editorRef.current = { insertAtCursor: (sql) => inserted.push(sql), getSelectionOrAll: () => value };
    return <textarea aria-label="SQL" value={value} onChange={(e) => onChange(e.target.value)} />;
  },
}));

const namespace = (label: string, tables: string[], views: string[] = []) => ({ name: [label], label, tables, views });
const databases: CatalogDatabase[] = [
  {
    id: "db-1",
    name: "grid",
    label: "grid",
    shared: false,
    namespaces: [
      namespace("ops", ["load_1", "load_2"], ["load_view"]),
      namespace("raw", ["event", "load_raw"]),
      namespace("empty", []),
    ],
  },
  { id: "db-2", name: "partner", label: "partner", shared: true, namespaces: [namespace("main", ["load_9"])] },
];
const spies = (): CatalogActions => ({
  onCloseMobile: vi.fn(),
  onRefresh: vi.fn(),
  onPreview: vi.fn(),
  onBuild: vi.fn(),
  onInsert: vi.fn(),
  onInspect: vi.fn(),
  onTemplate: vi.fn(),
});
const names = () => [...document.querySelectorAll(".obj-name")].map((e) => e.textContent);
const ops = () => screen.getByText("ops").closest("button")!;
const filter = (value: string) => fireEvent.change(screen.getByLabelText("Filter catalog"), { target: { value } });

beforeEach(() => {
  drawn.icons = 0;
  inserted = [];
});
afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

it("only draws the namespaces that a filter or a toggle changes", () => {
  render(<CatalogTree databases={databases} loading={false} canWrite actions={spies()} />);
  expect(names()).toEqual(["load_1", "load_2", "load_view", "event", "load_raw", "load_9"]);

  drawn.icons = 0;
  filter("load");
  expect(names()).toEqual(["load_1", "load_2", "load_view", "load_raw", "load_9"]);
  expect(drawn.icons).toBe(1); // "raw" lost a table. The others kept all of theirs.

  filter("");
  drawn.icons = 0;
  fireEvent.click(ops());
  expect(names()).toEqual(["event", "load_raw", "load_9"]);
  expect(ops().getAttribute("aria-expanded")).toBe("false");
  expect(drawn.icons).toBe(0);
});

it("reserves the height of each namespace from its number of rows", () => {
  render(<CatalogTree databases={databases} loading={false} canWrite actions={spies()} />);
  const rows = () =>
    [...document.querySelectorAll<HTMLElement>(".tree-ns")].map((e) => e.style.getPropertyValue("--rows"));
  expect(rows()).toEqual(["4", "3", "2", "2"]);
  fireEvent.click(ops());
  expect(rows()).toEqual(["1", "3", "2", "2"]);
});

it("passes the database, namespace and name to every action", () => {
  const actions = spies();
  render(<CatalogTree databases={databases} loading={false} canWrite actions={actions} />);
  fireEvent.click(screen.getByTitle("Inspect view grid.ops.load_view"));
  expect(actions.onInspect).toHaveBeenCalledWith("grid", ["ops"], "load_view", "view");
  fireEvent.click(screen.getByTitle("Build query from grid.ops.load_1"));
  expect(actions.onBuild).toHaveBeenCalledWith({ database: "db-1", namespace: ["ops"], name: "load_1", kind: "table" });
  fireEvent.click(screen.getAllByTitle("Preview 100 rows")[3]);
  expect(actions.onPreview).toHaveBeenCalledWith("grid", ["raw"], "event", "table");
  fireEvent.click(screen.getAllByTitle("Insert name at cursor").at(-1)!);
  expect(actions.onInsert).toHaveBeenCalledWith("partner.main.load_9");
  fireEvent.click(screen.getByTitle("Create table in grid.raw"));
  expect(vi.mocked(actions.onTemplate).mock.calls[0][0]).toContain("CREATE TABLE grid.raw.new_table");
  expect(screen.queryByTitle("Create table in partner.main")).toBeNull();
});

it("keeps the filter and the focused row when the catalog refreshes", () => {
  const actions = spies();
  const tree = (data: CatalogDatabase[], loading = false) => (
    <CatalogTree databases={data} loading={loading} canWrite actions={actions} />
  );
  const { rerender } = render(tree(databases));
  filter("raw");
  const row = screen.getByTitle("Inspect grid.raw.event");
  row.focus();
  const next = structuredClone(databases);
  next[0].namespaces[1].tables.push("added");
  rerender(tree(databases, true));
  rerender(tree(next));
  expect(names()).toEqual(["event", "load_raw", "added"]);
  expect(document.activeElement).toBe(row);
});

it("doesn't draw the catalog while typing SQL, and its actions use the latest worksheet", async () => {
  vi.stubGlobal("fetch", async (path: string) => {
    const data = path.includes("/catalog/tree") ? { databases } : { savedQueries: [], queries: [] };
    return new Response(JSON.stringify(data));
  });
  const commits = vi.fn();
  render(
    <Profiler id="app" onRender={commits}>
      <App userId="test" team="lab" teamName="Lab" environment="development" visible role="writer" />
    </Profiler>,
  );
  await screen.findByTitle("Inspect grid.ops.load_1");
  await act(async () => {});
  drawn.icons = 0;
  commits.mockClear();
  const editor = screen.getByLabelText<HTMLTextAreaElement>("SQL");
  fireEvent.change(editor, { target: { value: "SELECT 2" } });
  fireEvent.change(editor, { target: { value: "SELECT 23" } });
  expect(commits).toHaveBeenCalled();
  // The toolbar's own "Visual query" icon is drawn once per keystroke. The six catalog rows aren't.
  expect(drawn.icons).toBe(2);

  fireEvent.click(screen.getByTitle("New worksheet"));
  fireEvent.click(screen.getByTitle("Create schema in grid"));
  expect(editor.value).toContain("CREATE SCHEMA grid.my_schema");
  fireEvent.click(screen.getByRole("button", { name: "Worksheet 1" }));
  expect(editor.value).toBe("SELECT 23");
  fireEvent.click(screen.getAllByTitle("Insert name at cursor")[0]);
  expect(inserted).toEqual(["grid.ops.load_1"]);
});
