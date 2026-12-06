import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { qualifiedRef } from "./components/CatalogTree";
import { ResultsGrid } from "./components/ResultsGrid";
import type { QueryRun } from "./api";

describe("SQL Workbench core UI", () => {
  it("quotes qualified Iceberg references properly including nested namespaces", () => {
    expect(qualifiedRef("energy", ["raw", "telemetry"], "load_readings")).toBe(
      'energy."raw.telemetry".load_readings',
    );
    expect(qualifiedRef("energy", ["analytics"], "orders")).toBe("energy.analytics.orders");
  });

  it("renders ResultsGrid as a native semantic table with aligned header/cell columns", () => {
    const run: QueryRun = {
      id: "q-1234567890abcdef1234567890abcdef",
      team: "team-a",
      environment: "development",
      ownerId: "portal-1",
      ownerName: "alice",
      mode: "read",
      defaultDatabase: "grid-assets",
      sql: "SELECT 1",
      status: "success",
      statementCount: 1,
      rowCount: 2,
      affectedRows: null,
      truncated: false,
      durationMs: 12,
      error: null,
      errorCode: null,
      summary: "Returned 2 row(s).",
      statements: [],
      startedAt: "2026-12-05T21:00:00.000Z",
      finishedAt: "2026-12-05T21:00:00.012Z",
      columns: [
        { name: "substation_id", type: "VARCHAR" },
        { name: "capacity_mw", type: "DOUBLE" },
        { name: "notes", type: "VARCHAR" },
      ],
      rows: [
        ["SUB-01", 120.5, null],
        ["SUB-02", 85.0, "Operational"],
      ],
    };

    const { container } = render(<ResultsGrid result={run} running={false} />);
    const table = container.querySelector(".data-grid.preview-grid table");
    expect(table).not.toBeNull();

    const headers = Array.from(table!.querySelectorAll("thead th"));
    expect(headers).toHaveLength(4);
    expect(headers[2].classList.contains("number")).toBe(true);

    const dataRows = Array.from(table!.querySelectorAll("tbody tr:not(.virtual-spacer)"));
    expect(dataRows).toHaveLength(2);
    for (const row of dataRows) {
      const cells = Array.from(row.querySelectorAll("td"));
      expect(cells).toHaveLength(headers.length);
      expect(cells[2].classList.contains("number")).toBe(true);
    }
    expect(screen.getByText("NULL").classList.contains("null-value")).toBe(true);
  });
});
