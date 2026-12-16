import { cleanup, fireEvent, render, screen, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Result } from "../resultData";
import { ResultsGrid } from "./ResultsGrid";

const run: Result = {
  id: "run",
  team: "demo",
  environment: "development",
  ownerName: "User",
  ownerId: "1",
  defaultDatabase: null,
  mode: "read",
  status: "success",
  sql: "SELECT * FROM readings;",
  affectedRows: null,
  error: null,
  errorCode: null,
  summary: null,
  durationMs: 2,
  rowCount: 4,
  truncated: true,
  startedAt: "",
  finishedAt: "",
  statementCount: 1,
  statements: [{ index: 1, kind: "read", summary: "Select", durationMs: 2 }],
  columns: [
    { name: "feeder", type: "VARCHAR" },
    { name: "load", type: "DOUBLE" },
    { name: "quality", type: "VARCHAR" },
  ],
  rows: [
    ["A", 10, "ok"],
    ["A", 11, "ok"],
    ["A", 8, "missing"],
    ["B", null, "missing"],
  ],
};

const click = (name: string | RegExp) => fireEvent.click(screen.getByRole("button", { name }));
const data = () =>
  [...document.querySelectorAll("tbody tr:not(.virtual-spacer)")].map((row) =>
    [...row.querySelectorAll("td")].slice(1).map((td) => td.textContent),
  );
afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("SQL result controls", () => {
  it("resizes from a header without sorting and shares widths with Columns across reruns", () => {
    const { rerender } = render(<ResultsGrid result={run} running={false} />);
    const handle = () => screen.getByRole("button", { name: "Resize feeder" });
    const header = handle().closest("th")!;
    const cell = screen.getAllByRole("button", { name: "A" })[0];
    Object.defineProperty(header, "offsetWidth", { value: 160 });
    handle().setPointerCapture = vi.fn();
    fireEvent.pointerDown(handle(), { button: 0, pointerId: 7, clientX: 300 });
    fireEvent.pointerMove(handle(), { pointerId: 7, clientX: 365 });
    fireEvent.lostPointerCapture(handle(), { pointerId: 7 });
    fireEvent.pointerMove(handle(), { pointerId: 7, clientX: 410 });
    expect(cell.style.width).toBe("225px");
    expect(header.querySelector<HTMLElement>(".result-heading")?.style.width).toBe("225px");
    expect(header.hasAttribute("aria-sort")).toBe(false);
    click("Columns");
    const slider = screen.getByRole("slider", { name: "Width of feeder" }) as HTMLInputElement;
    expect(slider.value).toBe("225");
    fireEvent.change(slider, { target: { value: "255" } });
    expect(cell.style.width).toBe("255px");
    click("Move feeder right");
    rerender(<ResultsGrid result={{ ...run, id: "rerun" }} running={false} />);
    expect(screen.getAllByRole("button", { name: "A" })[0].style.width).toBe("255px");
    fireEvent.doubleClick(handle());
    expect(screen.getAllByRole("button", { name: "A" })[0].style.width).toBe("");
  });

  it("supports fine keyboard resizing and clamps the width at each end", () => {
    render(<ResultsGrid result={run} running={false} />);
    const handle = screen.getByRole("button", { name: "Resize feeder" });
    const cell = screen.getAllByRole("button", { name: "A" })[0];
    Object.defineProperty(handle.closest("th")!, "offsetWidth", { get: () => parseInt(cell.style.width) || 114 });
    fireEvent.keyDown(handle, { key: "ArrowLeft", shiftKey: true });
    expect(cell.style.width).toBe("113px");
    fireEvent.keyDown(handle, { key: "ArrowLeft" });
    expect(cell.style.width).toBe("112px");
    click("Columns");
    fireEvent.change(screen.getByLabelText("Width of feeder"), { target: { value: "547" } });
    fireEvent.keyDown(handle, { key: "ArrowRight" });
    expect(cell.style.width).toBe("550px");
    click("Reset view");
    expect(cell.style.width).toBe("");
  });

  it("keeps header and cell ordinals aligned across column changes and sorting", () => {
    render(<ResultsGrid result={run} running={false} />);
    click("Columns");
    click("Move quality left");
    click("Pin quality");
    expect(data()[0]).toEqual(["ok", "A", "10"]);
    fireEvent.click(screen.getByRole("checkbox", { name: "feeder" }));
    click("Close");
    click(/^load DOUBLE/);
    expect(data()).toEqual([
      ["missing", "8"],
      ["ok", "10"],
      ["ok", "11"],
      ["missing", "NULL"],
    ]);
    click(/^load DOUBLE/);
    expect(data()[0]).toEqual(["ok", "11"]);
    expect(data().at(-1)).toEqual(["missing", "NULL"]);
    click("Reset view");
    expect(data()[0]).toEqual(["A", "10", "ok"]);
  });

  it("filters a cell with the keyboard and restores scope after inspecting a group", () => {
    render(<ResultsGrid result={run} running={false} />);
    const first = screen.getAllByRole("button", { name: "A" })[0];
    fireEvent.keyDown(first, { key: "F10", shiftKey: true });
    click(/Keep only A/);
    expect(data()).toHaveLength(3);
    click("Duplicates");
    expect((screen.getByLabelText("Analysis scope") as HTMLSelectElement).value).toBe("filtered");
    fireEvent.click(screen.getByLabelText("load"));
    expect(screen.getByText("Extra rows").parentElement?.textContent).toBe("Extra rows1");
    click("View rows");
    expect(data()).toHaveLength(2);
    expect(screen.getByText("Varies in load")).toBeTruthy();
    click(/Back to groups/);
    click(/Results \(/);
    expect(data()).toHaveLength(3);
    click("Clear filters");
    expect(data()).toHaveLength(4);
  });

  it("profiles decimal loads by feeder and drills into the original peak value", () => {
    const readings = {
      ...run,
      columns: [run.columns[0], { name: "load", type: "DECIMAL(8,2)" }],
      rows: [["A", "8.20"], ["A", "10.40"], ["B", null]],
    };
    render(<ResultsGrid result={readings} running={false} />);
    click("Profile");
    click("feeder");
    fireEvent.change(screen.getByLabelText("Measure"), { target: { value: "1" } });
    expect(screen.getByText("9.3")).toBeTruthy();
    click("10.40");
    expect(data()).toEqual([["A", "10.40"]]);
  });

  it("profiles a hidden column, filters NULLs, and opens a draft without executing SQL", () => {
    const draft = vi.fn();
    render(<ResultsGrid result={run} running={false} onDraft={draft} />);
    click("Columns");
    fireEvent.click(screen.getByLabelText("load"));
    click("Profile");
    click("load");
    click("View NULL rows");
    expect(data()).toEqual([["B", "NULL", "missing"]]);
    click("Preview SQL");
    click("Open in new worksheet");
    expect(draft).toHaveBeenCalledWith(expect.stringContaining('WHERE "load" IS NULL'), false);
    expect(run.rows).toHaveLength(4);
  });

  it("resets transient state on a new run, then compares unique keys", () => {
    const { rerender } = render(<ResultsGrid result={run} running={false} />);
    fireEvent.contextMenu(screen.getByText("B"));
    click(/Keep only B/);
    const next = { ...run, id: "next", rows: [...run.rows.slice(0, 3), ["B", 3, "ok"]] };
    rerender(<ResultsGrid result={next} running={false} baseline={run} />);
    expect(data()).toHaveLength(4);
    click("Compare runs");
    click("Clear");
    fireEvent.click(screen.getByLabelText("feeder"));
    expect(screen.getByText("Changed", { selector: "dt" }).parentElement?.textContent).toBe("Changed1");
    expect(screen.getByText("At least one result was truncated.", { exact: false })).toBeTruthy();
  });

  it("only requests metadata on opening Storage and preserves filters when leaving expert mode", async () => {
    const fetch = vi.fn().mockResolvedValue(new Response(JSON.stringify({ bytes: 50, groups: [] })));
    vi.stubGlobal("fetch", fetch);
    const { rerender } = render(<ResultsGrid result={run} running={false} />);
    expect(screen.queryByText("Storage")).toBeNull();
    click("Filter cell");
    click(/Keep only A/);
    rerender(<ResultsGrid result={run} running={false} expert />);
    expect(fetch).not.toHaveBeenCalled();
    click("Storage");
    await screen.findByText("This export has no row groups.");
    expect(fetch.mock.calls[0][0]).toBe("/api/sql/queries/run/storage");
    rerender(<ResultsGrid result={run} running={false} />);
    expect(data()).toHaveLength(3);
    expect(screen.queryByText("Storage")).toBeNull();
    click("Record");
    expect(within(screen.getByRole("complementary")).queryByText("Draft edit")).toBeNull();
  });
});
