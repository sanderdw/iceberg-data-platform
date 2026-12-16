import { cleanup, fireEvent, render, screen, within, waitFor } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import { App } from "./App";
import { compile, initialPlan, serialize, type QueryPlan, type Source } from "./builder";

vi.mock("./components/SqlEditor", () => ({
  SqlEditor: ({ value }: { value: string }) => <pre data-testid="sql-editor">{value}</pre>,
}));

const source: Source = {
  database: "db-1",
  databaseName: "grid",
  namespace: ["ops"],
  name: "readings",
  kind: "table",
  columns: [
    { name: "feeder", type: "STRING" },
    { name: "load", type: "DOUBLE" },
  ],
};
const plan: QueryPlan = {
  ...initialPlan(source, 100),
  groups: ["r:feeder"],
  measures: [{ fn: "max", field: "r:load" }],
};
const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
function setup(available = source, role = "writer") {
  const saved = {
    name: "Peak",
    id: "saved-1",
    sql: compile(plan),
    builder: serialize(plan),
    updatedBy: "user",
    updatedAt: "2026-04-04",
  };
  const requests: { sql: string; mode: string; limit: number }[] = [];
  const save = vi.fn();
  vi.stubGlobal("fetch", async (path: string, init: RequestInit) => {
    const response = (data: unknown) => new Response(JSON.stringify(data));
    if (path.includes("/catalog/tree"))
      return response({
        databases: [
          { id: "db-1", name: "grid", namespaces: [{ name: ["ops"], label: "ops", tables: ["readings"], views: [] }] },
        ],
      });
    if (path.includes("/catalog/objects")) return response(available);
    if (path.includes("/saved-queries")) {
      if (init.method === "PATCH") {
        const body = JSON.parse(String(init.body));
        save(body);
        return response({ ...saved, ...body });
      }
      return response({ savedQueries: [saved] });
    }
    if (init.method === "POST") {
      const body = JSON.parse(String(init.body));
      requests.push(body);
      const summary = body.sql.includes("MAX(");
      return response({
        ...body,
        id: "run-" + requests.length,
        status: "success",
        rowCount: 1,
        columns: [
          { name: "feeder", type: "VARCHAR" },
          { name: summary ? "max_load" : "load", type: "DOUBLE" },
        ],
        rows: [["D-03", 218.6]],
        durationMs: 10,
        statements: [],
        statementCount: 1,
      });
    }
    return response({ queries: [] });
  });
  render(<App userId="test" team="lab" teamName="Lab" environment="development" visible role={role} />);
  return { requests, save };
}
afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.unstubAllGlobals();
});

it("adds chosen filters, supports undo and keeps the original worksheet when copying generated SQL", async () => {
  const { requests } = setup(source, "reader");
  click("Visual query");
  fireEvent.click(await within(screen.getByRole("dialog")).findByText("readings"));
  await screen.findByRole("button", { name: "Builder" });
  expect(screen.queryByRole("button", { name: "Save" })).toBeNull();
  click("Add filter");
  const dialog = within(screen.getByRole("dialog"));
  fireEvent.change(dialog.getByLabelText("Value"), { target: { value: "D-03" } });
  click("Apply");
  click("Undo change");
  click("SQL");
  expect(document.querySelector(".generated-query pre")!.textContent).not.toContain("WHERE");
  click("Builder");
  click("Redo change");
  click("SQL");
  click("Edit a copy");
  expect(screen.getByTestId("sql-editor").textContent).toContain(`WHERE r."feeder" = 'D-03'`);
  click("Worksheet 1");
  expect(screen.getByTestId("sql-editor").textContent).toContain("SELECT 1 AS ready");
  expect(localStorage.getItem("iceberg-sql-tabs-v2")).not.toContain("D-03");
  expect(requests).toEqual([]);
});

it("reopens steps, drills into groups, returns to the summary and saves a cell filter as HAVING", async () => {
  const { requests, save } = setup();
  fireEvent.click(await screen.findByRole("tab", { name: "Saved (1)" }));
  click("Open in tab");
  fireEvent.click(await screen.findByRole("button", { name: "▶ Run" }));
  fireEvent.click(await screen.findByRole("button", { name: "View rows for group 1" }));
  await waitFor(() => expect(requests).toHaveLength(2));
  expect(requests[0]).toMatchObject({ sql: compile(plan), mode: "read", limit: 100 });
  expect(requests[1].sql).toContain(`WHERE r."feeder" = 'D-03'`);
  expect(requests[1].sql).not.toContain("GROUP BY");
  click("Back to results");
  fireEvent.contextMenu(screen.getByRole("button", { name: "218.6" }));
  click("Add to query");
  expect(screen.getByText(/Showing the previous run/)).toBeTruthy();
  expect(screen.queryByRole("button", { name: /View rows for group/ })).toBeNull();
  click("Save");
  click("Update");
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(save.mock.calls[0][0].builder.having).toEqual([{ key: "m:max:r:load", op: "eq", value: "218.6" }]);
  expect(save.mock.calls[0][0].sql).toContain('HAVING MAX(r."load") = 218.6');
  expect(requests).toHaveLength(2);
});

it("removes a limit in one click, runs up to the grid cap and supports undo and a new limit", async () => {
  const { requests, save } = setup();
  fireEvent.click(await screen.findByRole("tab", { name: "Saved (1)" }));
  click("Open in tab");
  fireEvent.click(await screen.findByRole("button", { name: "Remove limit" }));
  expect(screen.getByText(/No SQL limit/)).toBeTruthy();
  expect(requests).toEqual([]);
  click("▶ Run");
  await screen.findByRole("button", { name: "View rows for group 1" });
  expect(requests[0].sql).not.toContain("LIMIT");
  expect(requests[0].limit).toBe(10000);
  click("Save");
  click("Update");
  await waitFor(() => expect(save).toHaveBeenCalledOnce());
  expect(save.mock.calls[0][0].builder).not.toHaveProperty("limit");
  expect(save.mock.calls[0][0].sql).toBe(requests[0].sql);
  click("Undo change");
  expect(screen.getByRole("button", { name: "100 rows" })).toBeTruthy();
  click("Redo change");
  click("Add limit");
  fireEvent.change(screen.getByRole("spinbutton"), { target: { value: "25" } });
  click("Apply");
  click("SQL");
  expect(document.querySelector(".generated-query pre")!.textContent).toMatch(/LIMIT 25;$/);
});

it("opens a detached SQL copy and never executes when the saved source has lost a column", async () => {
  const { requests } = setup({ ...source, columns: source.columns.slice(0, 1) });
  fireEvent.click(await screen.findByRole("tab", { name: "Saved (1)" }));
  click("Open in tab");
  expect(await screen.findByText(/load.*no longer available/)).toBeTruthy();
  expect(screen.getByTestId("sql-editor").textContent).toBe(compile(plan));
  expect(requests).toEqual([]);
});
