import { cleanup, fireEvent, render, screen } from "@testing-library/react";
import { afterEach, expect, it, vi } from "vitest";
import type { ObjectDetails } from "../api";
import { ObjectDrawer } from "./ObjectDrawer";

afterEach(cleanup);

const snapshots = Array.from({ length: 12 }, (_, i) => ({
  id: String(9007199254741999n - BigInt(i)),
  timestampMs: 1700000000000,
  operation: "append",
  rowCount: 3,
  current: i === 0,
}));
const details: ObjectDetails = {
  kind: "table",
  database: "db-1",
  databaseName: "grid",
  shared: false,
  namespace: ["raw"],
  name: "meters",
  formatVersion: 2,
  description: null,
  columns: [],
  snapshots,
  snapshotCount: 1000,
  refs: [],
  producer: null,
  viewSql: null,
  viewDialect: null,
  viewVersion: null,
};

it("shows how many snapshots the table has, lists the ones it got and travels to an exact id", () => {
  const onRunSql = vi.fn();
  const noop = () => {};
  render(
    <ObjectDrawer
      expert
      onPreview={noop}
      onBuild={noop}
      details={details}
      loading={false}
      error={null}
      onClose={noop}
      onRunSql={onRunSql}
      onInsertSql={noop}
    />,
  );
  expect(screen.getByRole("heading", { name: "Snapshots (1000)" })).toBeTruthy();
  const travel = screen.getAllByRole("button", { name: "Time travel" });
  expect(travel).toHaveLength(12);
  fireEvent.click(travel[11]);
  expect(onRunSql.mock.calls[0][0]).toContain(`AT (VERSION => ${snapshots[11].id})`);
});
