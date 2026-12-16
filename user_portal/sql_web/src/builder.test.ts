import { afterEach, describe, expect, it, vi } from "vitest";
import {
  compile,
  detailsPlan,
  fromCell,
  initialPlan,
  outputFields,
  previewPlan,
  reconcile,
  renameCalculation,
  resolvePlan,
  serialize,
  valueQuery,
  type QueryPlan,
  type Source,
} from "./builder";

const readings: Source = {
  database: "db-1",
  databaseName: "grid",
  namespace: ["ops", "hourly"],
  name: "readings",
  kind: "table",
  columns: [
    { name: "feeder", type: "STRING" },
    { name: "time", type: "TIMESTAMP" },
    { name: "load", type: "DECIMAL(8, 1)" },
    { name: "valid", type: "BOOLEAN" },
  ],
};
const base = initialPlan(readings, 1000);
const duplicate: QueryPlan = {
  ...base,
  filters: [{ key: "r:valid", op: "eq", value: "true" }],
  groups: ["r:feeder", "r:time"],
  measures: [{ fn: "count" }],
  having: [{ key: "m:count:", op: "gt", value: "1" }],
  sort: { key: "m:count:", desc: true },
};
const capacity: QueryPlan = {
  ...base,
  join: {
    kind: "left",
    table: { ...readings, name: "limits", kind: "view", columns: [readings.columns[0], { name: "kw", type: "INT" }] },
    left: "feeder",
    right: "feeder",
  },
  calculation: { name: "usage", op: "percent", left: "r:load", right: "j:kw" },
  fields: ["r:feeder", "j:kw", "c:usage"],
  filters: [{ key: "c:usage", op: "present" }],
  groups: ["r:feeder"],
  measures: [
    { fn: "max", field: "c:usage" },
    { fn: "avg", field: "r:load" },
  ],
  sort: { key: "m:max:c:usage", desc: true },
  having: [{ key: "m:max:c:usage", op: "gt", value: "100" }],
};
afterEach(() => vi.unstubAllGlobals());

describe("visual query compilation", () => {
  it("uses typed row filters, composite keys, group filters and sorting in order", () => {
    expect(compile(duplicate)).toBe(`SELECT
  r."feeder",
  r."time",
  COUNT(*) AS "row_count"
FROM "grid"."ops.hourly"."readings" AS r
WHERE r."valid" = TRUE
GROUP BY r."feeder", r."time"
HAVING COUNT(*) > 1
ORDER BY 3 DESC NULLS LAST
LIMIT 1000;`);
    expect(compile(fromCell(duplicate, { column: 0, op: "eq", value: "D'03" }))).toContain(
      "AND r.\"feeder\" = 'D''03'",
    );
    expect(compile(fromCell(duplicate, { column: 2, op: "le", value: 5 }))).toContain("AND COUNT(*) <= 5");
  });

  it("bounds previews and removes later steps without changing the saved plan", () => {
    const original = compile(duplicate);
    expect(compile(previewPlan(duplicate, "data"))).not.toMatch(/WHERE|COUNT|ORDER BY/);
    expect(compile(previewPlan(duplicate, "summary"))).toContain("COUNT(*)");
    expect(compile(previewPlan(duplicate, "summary"))).not.toContain("GROUP BY");
    expect(compile(previewPlan(duplicate, "groups"))).toContain("GROUP BY");
    expect(compile(previewPlan(duplicate, "groups"))).not.toMatch(/HAVING|ORDER BY/);
    expect(compile(previewPlan(duplicate, "having"))).toMatch(/HAVING COUNT\(\*\) > 1\nLIMIT 10;/);
    expect(previewPlan({ ...duplicate, limit: 3 }, "sort").limit).toBe(3);
    expect(compile(duplicate)).toBe(original);
  });

  it("omits LIMIT when removed, preserving the sort and bounded previews after reopening", async () => {
    vi.stubGlobal("fetch", async () => new Response(JSON.stringify(readings)));
    const saved = JSON.parse(JSON.stringify(serialize({ ...duplicate, limit: undefined })));
    expect(saved).not.toHaveProperty("limit");
    const reopened = await resolvePlan(saved, 10000);
    expect(compile(reopened)).toBe(compile(duplicate).replace("\nLIMIT 1000", ""));
    expect(compile(previewPlan(reopened, "sort"))).toMatch(/ORDER BY 3 DESC NULLS LAST\nLIMIT 10;$/);
    expect(compile({ ...base, limit: undefined })).toMatch(/"readings" AS r;$/);
    expect(() => compile({ ...base, limit: 0 })).toThrow(/positive row limit/);
  });

  it("recreates NULL and timestamp keys and keeps original row filters in drill-down", () => {
    const sql = compile(detailsPlan(duplicate, [null, "2026-12-14T08:00:00.123456", 2], 200));
    expect(sql).toContain(`WHERE r."valid" = TRUE
  AND r."feeder" IS NULL
  AND r."time" = CAST('2026-12-14T08:00:00.123456' AS TIMESTAMP)
LIMIT 200;`);
    expect(sql).not.toMatch(/GROUP BY|HAVING|COUNT/);
    expect(() => compile(detailsPlan(duplicate, ["cut… [cut]", null, 2], 100))).toThrow(/represented/);
  });

  it("quotes source names and values and rejects invalid numbers, operators and dates", () => {
    const quoted = { ...base, source: { ...readings, name: 'a".b' } };
    expect(compile(fromCell(quoted, { column: 0, op: "contains", value: "a'b" }))).toContain(
      `FROM "grid"."ops.hourly"."a"".b" AS r\nWHERE contains(r."feeder", 'a''b')`,
    );
    expect(() => compile(fromCell(base, { column: 2, op: "gt", value: "1 OR 1=1" }))).toThrow(/valid number/);
    expect(() => compile(fromCell(base, { column: 2, op: "starts", value: "12" }))).toThrow(/valid condition/);
    expect(() => compile(fromCell(base, { column: 1, op: "eq", value: "x" }))).toThrow(/date/);
    expect(() => compile({ ...base, limit: 1.2 })).toThrow(/row limit/);
    expect(() => compile({ ...base, calculation: { name: "a", left: "r:load", op: "+", constant: "1,2" } })).toThrow(
      /number/,
    );
  });

  it("supports left joins, zero-safe percentages, aggregate aliases and linked detail rows", () => {
    const sql = compile(capacity);
    expect(sql).toContain('LEFT JOIN "grid"."ops.hourly"."limits" AS j ON r."feeder" = j."feeder"');
    expect(sql).toContain('HAVING MAX((ROUND(100.0 * r."load" / NULLIF(j."kw", 0), 2))) > 100');
    expect(sql).toContain('ROUND(AVG(r."load"), 2) AS "avg_load"');
    const details = compile(detailsPlan(capacity, ["D-03", 121.44], 100));
    expect(details).toContain('j."kw" AS "joined_kw"');
    expect(details).toContain("ORDER BY 3 DESC");
    expect(details).not.toContain("HAVING");
    expect(compile(previewPlan(capacity, "data"))).not.toMatch(/JOIN|usage/);
    const removed = reconcile({ ...capacity, join: undefined });
    expect(removed.calculation).toBeUndefined();
    expect(removed.sort).toBeUndefined();
    expect(removed.having).toEqual([]);
    expect(outputFields(removed).map((f) => f.name)).toEqual(["feeder", "avg_load"]);
    expect(() => compile({ ...capacity, join: { ...capacity.join!, right: "kw" } })).toThrow(/compatible/);
  });

  it("preserves dependent fields, filters, measures and ordering on a calculation rename", () => {
    const renamed = renameCalculation(capacity, "pct");
    expect(renamed.filters[0].key).toBe("c:pct");
    expect(renamed.having[0].key).toBe("m:max:c:pct");
    expect(renamed.sort?.key).toBe("m:max:c:pct");
    expect(compile(renamed)).toBe(compile(capacity).replace("max_usage", "max_pct"));
  });

  it("stores identifiers only and fails closed on schema drift or a lower worker limit", async () => {
    const saved = JSON.parse(JSON.stringify(serialize(capacity)));
    expect(saved.source).not.toHaveProperty("columns");
    expect(saved.join.table).not.toHaveProperty("databaseName");
    const mock = vi.fn(
      async (url: string) =>
        new Response(
          JSON.stringify(
            new URL(url, "https://test").searchParams.get("name") === "limits" ? capacity.join!.table : readings,
          ),
        ),
    );
    vi.stubGlobal("fetch", mock);
    expect(compile(await resolvePlan(saved, 1000))).toEqual(compile(capacity));
    await expect(resolvePlan(saved, 100)).rejects.toThrow(/maximum/);
    await expect(resolvePlan({ ...saved, fields: ["r:missing"] }, 1000)).rejects.toThrow(/missing/);
    const query = await valueQuery(capacity, "j:feeder");
    expect(query).toEqual({
      mode: "read",
      defaultDatabase: "grid",
      limit: 25,
      sql: 'SELECT DISTINCT r."feeder" FROM "grid"."ops.hourly"."limits" AS r WHERE r."feeder" IS NOT NULL LIMIT 25;',
    });
  });
});
