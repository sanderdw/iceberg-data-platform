import { describe, expect, it } from "vitest";
import type { Result } from "./api";
// The design system as the page loads it, unchanged from contracts/design-system/v1.
import contract from "./design-system.css?raw";
import { chartConfig } from "./components/ResultChart";
import { formatAsOf, formatLabel, toCsv } from "./results";
import { MAX_SERIES, seriesColor, TOKENS } from "./theme";

// WCAG relative luminance and contrast of two #rrggbb colours.
const luminance = (hex: string) => {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((c) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
};
const contrast = (a: string, b: string) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};

const result: Result = {
  id: "res-" + "a".repeat(24), modelName: "Flights", shared: true, sql: "SELECT 1", elapsedMs: 5, truncated: false,
  joinPaths: {}, rowCount: 4,
  columns: [
    { name: "FLIGHT.date:week", kind: "dimension", label: "date (week)", grain: "week" },
    { name: "CARRIER.name", kind: "dimension", label: "name" },
    { name: "average_departure_delay", kind: "metric", label: "average departure delay", unit: "minutes" },
  ],
  metrics: [{ name: "average_departure_delay", description: "Mean delay. Unit: minutes.", expression: "avg(x)", unit: "minutes" }],
  rows: [["2026-01-05", "A", 10], ["2026-01-05", "B", 12.5], ["2026-01-12", "A", 9], ["2026-01-12", "B", null]],
};

describe("charts bind to result columns, never to numbers from the LLM", () => {
  it("builds one series per metric", () => {
    const { config } = chartConfig(result, { resultId: result.id, kind: "bar", x: "CARRIER.name", y: ["average_departure_delay"] });
    expect(config?.type).toBe("bar");
    expect(config?.data.datasets[0].data).toEqual([10, 12.5, 9, null]);
  });

  it("pivots a second dimension into series", () => {
    const { config } = chartConfig(result, {
      resultId: result.id, kind: "line", x: "FLIGHT.date:week", y: ["average_departure_delay"], series: "CARRIER.name",
    });
    expect(config?.data.labels).toEqual(["5 Jan 2026", "12 Jan 2026"]);
    expect(config?.data.datasets.map((d) => [d.label, d.data])).toEqual([["A", [10, 9]], ["B", [12.5, null]]]);
  });

  it("keeps the same day of different years apart", () => {
    const years: Result = { ...result, rows: [["2025-01-05", "A", 1], ["2026-01-05", "A", 2]] };
    const { config } = chartConfig(years, {
      resultId: years.id, kind: "line", x: "FLIGHT.date:week", y: ["average_departure_delay"], series: "CARRIER.name",
    });
    expect(config?.data.labels).toEqual(["5 Jan 2025", "5 Jan 2026"]);
    expect(config?.data.datasets[0].data).toEqual([1, 2]);
  });

  it("leaves rows without both coordinates out of a scatter chart", () => {
    const points: Result = {
      ...result,
      columns: [{ name: "x", kind: "metric", label: "x" }, { name: "y", kind: "metric", label: "y" }],
      rows: [[1, 2], [null, 3], [4, null], [5, 6]],
    };
    const { config } = chartConfig(points, { resultId: points.id, kind: "scatter", x: "x", y: ["y"] });
    expect(config?.data.datasets[0].data).toEqual([{ x: 1, y: 2 }, { x: 5, y: 6 }]);
  });

  it("refuses columns the result does not have, and text as values", () => {
    expect(chartConfig(result, { resultId: result.id, kind: "bar", x: "CARRIER.name", y: ["invented"] }).problem)
      .toMatch(/no column invented/);
    expect(chartConfig(result, { resultId: result.id, kind: "bar", x: "FLIGHT.date:week", y: ["CARRIER.name"] }).problem)
      .toMatch(/must be numbers/);
  });
});

describe("exports", () => {
  it("formats grains", () => {
    expect(formatLabel("2026-03-01", "month")).toBe("Mar 2026");
    expect(formatLabel("2026-04-01", "quarter")).toBe("Q2 2026");
    expect(formatLabel("2026-03-01", "day")).toBe("1 Mar 2026");
  });

  it("never lets a spreadsheet evaluate a value", () => {
    const csv = toCsv({ ...result, rows: [["=HYPERLINK(\"x\")", "B", 1]] });
    expect(csv.split("\n")[1]).toBe(`"'=HYPERLINK(""x"")",B,1`);
  });

  it("keeps negative numbers numbers, and escapes text that starts like one", () => {
    const csv = toCsv({ ...result, rows: [["-1+1", "B", -3.5]] });
    expect(csv.split("\n")[1]).toBe("'-1+1,B,-3.5");
  });
});

describe("chart variants", () => {
  const counts: Result = {
    ...result,
    columns: [
      { name: "AIRPORT.name", kind: "dimension", label: "name" },
      { name: "CARRIER.name", kind: "dimension", label: "name" },
      { name: "flights", kind: "metric", label: "flights", additive: true },
      { name: "average_departure_delay", kind: "metric", label: "average departure delay", unit: "minutes" },
    ],
    rows: [["Amsterdam Schiphol", "A", 3, 10], ["Amsterdam Schiphol", "B", 4, 12], ["Rotterdam The Hague", "A", 2, 8]],
  };

  it("draws horizontal bars with the value axis at the bottom", () => {
    const { config, height } = chartConfig(counts, { resultId: counts.id, kind: "bar", x: "AIRPORT.name", y: ["flights"], horizontal: true });
    const options = config?.options as { indexAxis?: string; scales: Record<string, { grid?: { display?: boolean } }> };
    expect(options.indexAxis).toBe("y");
    expect(options.scales.y.grid?.display).toBe(false);
    expect(height).toBeGreaterThanOrEqual(300);
  });

  it("stacks metrics that add up", () => {
    const { config, note } = chartConfig(counts, { resultId: counts.id, kind: "bar", x: "AIRPORT.name", y: ["flights"], series: "CARRIER.name", stacked: true });
    const scales = (config?.options as { scales: Record<string, { stacked?: boolean }> }).scales;
    expect([scales.x.stacked, scales.y.stacked]).toEqual([true, true]);
    expect(note).toBeUndefined();
  });

  it("never stacks averages", () => {
    const { config, note } = chartConfig(counts, {
      resultId: counts.id, kind: "bar", x: "AIRPORT.name", y: ["average_departure_delay"], series: "CARRIER.name", stacked: true,
    });
    expect((config?.options as { scales: Record<string, { stacked?: boolean }> }).scales.y.stacked).toBe(false);
    expect(note).toMatch(/does not add up/);
  });
});

describe("series", () => {
  it("uses the design system's six colours in a fixed order, then Other, each at least 3:1 against the card", () => {
    for (const theme of ["dark", "light"] as const) {
      const all = Array.from({ length: MAX_SERIES }, (_, i) => seriesColor(i, theme));
      expect(all).toEqual(TOKENS[theme].series);
      expect(new Set(all).size).toBe(MAX_SERIES);
      expect(seriesColor(MAX_SERIES, theme)).toBe(TOKENS[theme].other);
      for (const color of [...all, TOKENS[theme].other]) {
        const full = color.length === 4 ? "#" + [...color.slice(1)].map((c) => c + c).join("") : color;
        const surface = TOKENS[theme].surface.length === 4 ? "#" + [...TOKENS[theme].surface.slice(1)].map((c) => c + c).join("") : TOKENS[theme].surface;
        expect(contrast(full, surface)).toBeGreaterThanOrEqual(3);
      }
    }
  });

  it("falls back to exactly the contract's tokens", () => {
    const css = contract;
    const block = (selector: RegExp) => css.slice(css.search(selector), css.indexOf("}", css.search(selector)));
    const value = (text: string, name: string) => text.match(new RegExp(`${name}:\\s*([^;]+);`))?.[1].trim();
    for (const [theme, selector] of [["dark", /^:root \{/m], ["light", /^:root\[data-theme='light'\] \{/m]] as const) {
      const text = block(selector);
      const tokens = TOKENS[theme];
      expect(tokens.series.map((_, i) => value(text, `--series-${i + 1}`))).toEqual(tokens.series);
      for (const [name, expected] of [["--series-other", tokens.other], ["--grid", tokens.grid], ["--axis", tokens.axis],
        ["--surface", tokens.surface], ["--text-display", tokens.display], ["--text-primary", tokens.primary],
        ["--text-secondary", tokens.secondary], ["--border-visible", tokens.borderVisible]]) {
        expect(value(text, name), `${theme} ${name}`).toBe(expected);
      }
    }
  });

  it("colours one series blue and shows no legend for it", () => {
    const { config, legend } = chartConfig(result, { resultId: result.id, kind: "bar", x: "CARRIER.name", y: ["average_departure_delay"] }, "light");
    expect(config?.data.datasets[0].backgroundColor).toBe(TOKENS.light.series[0]);
    expect(legend).toBeUndefined();
  });

  it("shows a legend from two series, in the palette's order", () => {
    const { legend } = chartConfig(result, {
      resultId: result.id, kind: "line", x: "FLIGHT.date:week", y: ["average_departure_delay"], series: "CARRIER.name",
    });
    expect(legend).toEqual([{ label: "A", color: TOKENS.dark.series[0] }, { label: "B", color: TOKENS.dark.series[1] }]);
  });

  it("groups more than six series as Other when the metric adds up, and keeps the six largest when it does not", () => {
    const carriers = "ABCDEFGH".split("");
    const many: Result = {
      ...result,
      columns: [
        { name: "AIRPORT.name", kind: "dimension", label: "airport" },
        { name: "CARRIER.name", kind: "dimension", label: "carrier" },
        { name: "flights", kind: "metric", label: "flights", additive: true },
        { name: "average_departure_delay", kind: "metric", label: "average departure delay", unit: "minutes" },
      ],
      rows: carriers.map((c, i) => ["AMS", c, 10 - i, i]),
    };
    const summed = chartConfig(many, { resultId: many.id, kind: "bar", x: "AIRPORT.name", y: ["flights"], series: "CARRIER.name" });
    expect(summed.config?.data.datasets.map((d) => d.label)).toEqual(["A", "B", "C", "D", "E", "Other"]);
    expect(summed.config?.data.datasets.at(-1)?.data).toEqual([5 + 4 + 3]);
    expect(summed.config?.data.datasets.at(-1)?.backgroundColor).toBe(TOKENS.dark.other);
    expect(summed.note).toMatch(/Other adds up the 3 smallest of 8 carrier values/);
    const averaged = chartConfig(many, { resultId: many.id, kind: "bar", x: "AIRPORT.name", y: ["average_departure_delay"], series: "CARRIER.name" });
    expect(averaged.config?.data.datasets).toHaveLength(6);
    expect(averaged.note).toMatch(/Showing the 6 largest of 8 carrier values/);
  });
});

describe("freshness", () => {
  it("dates an answer by its snapshot, in UTC", () => {
    // As the API gives it: RFC 3339 in UTC with milliseconds.
    expect(formatAsOf("2026-09-01T08:00:00.000Z")).toBe("1 Sep 2026 08:00 UTC");
    expect(formatAsOf(null)).toBeUndefined();
  });
});
