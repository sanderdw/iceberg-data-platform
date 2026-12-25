import { describe, expect, it, vi } from "vitest";
import { updateDraft } from "./components/ResultTools";
import {
  comparator,
  compareRuns,
  compareValues,
  duplicates,
  equality,
  filterRows,
  queryDraft,
  summarize,
  viewCsv,
  type Result,
} from "./resultData";

const result: Result = {
  id: "run",
  team: "demo",
  environment: "development",
  ownerName: "User",
  ownerId: "1",
  defaultDatabase: null,
  mode: "read",
  status: "success",
  sql: "SELECT * FROM readings LIMIT 5;",
  affectedRows: null,
  error: null,
  errorCode: null,
  summary: null,
  durationMs: 2,
  rowCount: 5,
  truncated: true,
  startedAt: "",
  finishedAt: "",
  statementCount: 1,
  statements: [{ index: 1, kind: "read", summary: "Select", durationMs: 2 }],
  columns: [
    { name: "feeder", type: "VARCHAR" },
    { name: 'reading "MW"', type: "DOUBLE" },
    { name: "quality", type: "VARCHAR" },
  ],
  rows: [
    ["A", 10, "ok"],
    ["A", 11, "ok"],
    ["A", 11, "ok"],
    ["B", null, "missing"],
    ["O'Brien", null, "missing"],
  ],
};

describe("Loaded result analysis", () => {
  it("counts repeated keys separately from exact rows and extra occurrences", () => {
    expect(duplicates(result.rows, [0, 1, 2], false)).toMatchObject({ groups: [[1, 2]], participating: 2, extra: 1 });
    expect(duplicates(result.rows, [0, 2], false)).toMatchObject({ groups: [[0, 1, 2]], participating: 3, extra: 2 });
    expect(duplicates(result.rows, [1], false).groups).toEqual([
      [1, 2],
      [3, 4],
    ]);
    expect(duplicates(result.rows, [1], true).groups).toEqual([[1, 2]]);
    expect(duplicates(result.rows, [], false).groups).toEqual([]);
  });

  it("does not collide on delimiters, stringified numbers or NULL", () => {
    const rows = [
      ["A|B", "C"],
      ["A", "B|C"],
      [1, "C"],
      ["1", "C"],
      [null, "C"],
      ["null", "C"],
    ];
    expect(duplicates(rows, [0, 1], false).distinct).toBe(6);
    expect(compareValues("9223372036854775806", "9223372036854775807", "BIGINT")).toBeLessThan(0);
    expect(compareValues("-9999999999999999.1", "-9999999999999999.2", "DECIMAL(20,1)")).toBeGreaterThan(0);
  });

  it("combines text, null and numeric filters without changing the source", () => {
    expect(filterRows(result, [{ column: 1, op: "ne", value: 11 }])).toEqual([0, 3, 4]);
    expect(filterRows(result, [{ column: 0, op: "starts", value: "O'" }, equality(1, null)])).toEqual([4]);
    expect(
      filterRows(result, [
        { column: 1, op: "ge", value: "11" },
        { column: 2, op: "contains", value: "k" },
      ]),
    ).toEqual([1, 2]);
    expect(result.rows).toHaveLength(5);
  });

  it("profiles equal values, empty scopes and skewed distributions", () => {
    expect(summarize(result.rows, 1, "DOUBLE")).toMatchObject({ count: 3, nulls: 2, min: 10, median: 11, max: 11 });
    expect(summarize([[86.3], [86.6]], 0, "DOUBLE").median).toBe(86.45);
    expect(summarize([["86.30"], ["86.60"]], 0, "DECIMAL(8,2)")).toMatchObject({ mean: 86.45, median: 86.45 });
    expect(summarize([[null], [null]], 0, "DOUBLE")).toMatchObject({ nulls: 2, distinct: 0, buckets: [] });
    expect(summarize([], 0, "VARCHAR").distinct).toBe(0);
    const data = [...Array.from({ length: 100 }, (_, i) => [i]), [5000]];
    const { buckets } = summarize(data, 0, "INTEGER");
    expect(buckets.at(-1)).toMatchObject({ low: 5000, high: 5000, count: 1 });
    expect(buckets.reduce((n, b) => n + b.count, 0)).toBe(data.length);
  });

  it("compares timestamp offsets and keeps microsecond precision", () => {
    expect(compareValues("2026-03-01T10:00:00+01:00", "2026-03-01T09:00:00Z", "TIMESTAMP WITH TIME ZONE")).toBe(0);
    expect(compareValues("2026-03-01 10:00:00.123001", "2026-03-01T10:00:00.123002", "TIMESTAMP")).toBe(-1);
    expect(compareValues("16:00", "16:00:00", "TIME")).toBe(0);
  });

  it("sorts mixed columns as compareValues does, parsing each date once", () => {
    const pool = [
      "2026-03-01T10:00:00+01:00",
      "2026-03-01T09:00:00Z",
      "2026-03-01 09:00:00.000001",
      "2026-03-01 09:00:00",
      "1969-12-31 23:59:59.999999",
      "2026-03-01",
      "16:00",
      "16:00:00",
      "infinity",
      "not a date",
      "",
      null,
      undefined,
      0,
      "10",
      "9.50",
      9.5,
      NaN,
      true,
    ];
    // Repeat every value in a scattered order, so equal keys show whether the sort is stable.
    const rows = Array.from({ length: 500 }, (_, i) => ({ i, value: pool[(i * 7 + (i >> 3)) % pool.length] }));
    for (const type of ["TIMESTAMP", "TIMESTAMP WITH TIME ZONE", "DATE", "TIME", "DECIMAL(18,2)", "DOUBLE", "VARCHAR"]) {
      const compare = comparator(type);
      const cached = rows.toSorted((a, b) => compare(a.value, b.value));
      const direct = rows.toSorted((a, b) => compareValues(a.value, b.value, type));
      expect(cached.map((r) => r.i)).toEqual(direct.map((r) => r.i));
    }

    const parse = vi.spyOn(Date, "parse");
    const times = Array.from({ length: 200 }, (_, i) => `2026-03-01 09:00:00.${String((i * 37) % 200).padStart(6, "0")}`);
    expect(times.sort(comparator("TIMESTAMP"))[0]).toBe("2026-03-01 09:00:00.000000");
    expect(parse).toHaveBeenCalledTimes(200);
    parse.mockRestore();
  });

  it("exports only visible columns in view order, with CSV quoting", async () => {
    const csv = viewCsv(result.columns, [1, 0], [{ original: ['A,"B"', null, "ok"] }]);
    expect(await csv.text()).toBe('"reading ""MW""",feeder\r\n,"A,""B"""\r\n');
  });

  it("matches runs by composite keys and avoids pairing duplicate keys", () => {
    expect(compareRuns(result.rows, [...result.rows].reverse(), [0]).differences).toEqual([]);
    const changed = [
      ["A", 11, "changed"],
      ["A", 10, "ok"],
      ["B", null, "ok"],
      ["C", 9, "new"],
    ];
    expect(compareRuns(result.rows, changed, [0, 1])).toMatchObject({ ambiguous: 1, changed: 1, removed: 1, added: 1 });
  });

  it("quotes SQL literals and identifiers and preserves existing limits", () => {
    const sql = queryDraft(result, [equality(0, "O'Brien"), equality(1, null)], [1, 0], "duplicates");
    expect(sql).toContain("SELECT * FROM readings LIMIT 5\n) AS result");
    expect(sql).toContain(`"feeder" = 'O''Brien'`);
    expect(sql).toContain('"reading ""MW""" IS NULL');
    expect(sql).toContain('GROUP BY "reading ""MW""", "feeder"\nHAVING count(*) > 1');
    expect(queryDraft({ ...result, sql: "-- Worksheet\nSELECT * FROM readings;" }, [], [0], "view")).toContain("FROM readings");
    expect(queryDraft({ ...result, sql: "SELECT 1; SELECT 2" }, [], [0], "view")).toBeNull();
    expect(queryDraft({ ...result, columns: [result.columns[0], result.columns[0]] }, [], [0], "view")).toBeNull();
    expect(queryDraft({ ...result, statements: [] }, [], [0], "view")).toBeNull();
  });

  it("guards draft edits with the original values and a single-match check", () => {
    const sql = updateDraft(result, "grid.ops.readings", 4, 0, "it's changed");
    expect(sql).toContain(`SET "feeder" = 'it''s changed'`);
    expect(sql).toContain(`WHERE "feeder" = 'O''Brien'`);
    expect(sql).toContain('"reading ""MW""" IS NULL');
    expect(sql).toContain("(SELECT count(*) FROM grid.ops.readings");
    expect(sql).toMatch(/\) = 1;$/);
    expect(updateDraft(result, "t", 0, 1, "1; SELECT 1")).toBeNull();
    expect(updateDraft(result, "t", 0, 0, "a… [cut]")).toBeNull();
  });

  it("uses the exact decimal in both edit predicates and refuses already rounded results", () => {
    const readings = {
      ...result,
      columns: [{ name: "amount", type: "DECIMAL(20,18)" }, result.columns[0]],
      rows: [
        ["0.100000000000000001", "A"],
        ["0.100000000000000000", "A"],
      ],
    };
    const sql = updateDraft(readings, "t", 0, 1, "B");
    expect(sql?.split(`"amount" = CAST('0.100000000000000001' AS DECIMAL(20,18))`)).toHaveLength(3);
    expect(filterRows(readings, [equality(0, readings.rows[0][0])])).toEqual([0]);
    expect(summarize(readings.rows, 0, "DECIMAL(20,18)")).toMatchObject({ distinct: 2, mean: undefined });
    expect(updateDraft({ ...readings, rows: [[0.1, "A"]] }, "t", 0, 1, "B")).toBeNull();
    expect(updateDraft({ ...readings, rows: [[null, "A"]] }, "t", 0, 0, "0.12")).toContain('"amount" IS NULL');
  });

  it("keeps scale 38 out of floating-point SQL comparisons", () => {
    const amount = "0." + "1".repeat(38);
    const readings = { ...result, columns: [{ name: "amount", type: "DECIMAL(38,38)" }], rows: [[amount]] };
    expect(updateDraft(readings, "t", 0, 0, "0")).toContain(`CAST('${amount}' AS DECIMAL(38,38))`);
  });
});
