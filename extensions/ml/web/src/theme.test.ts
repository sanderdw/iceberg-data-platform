import { describe, expect, it } from "vitest";
import { band, ink, series } from "./theme";

describe("the chart palette", () => {
  it("keeps the fixed order, then Other, and makes a band of a series at 15%", () => {
    const palette = { ...ink(), series: ["#111111", "#222222", "#333333", "#444444", "#555555", "#666666"], other: "#7a7a7a" };
    expect([0, 1, 5].map((i) => series(i, palette))).toEqual(["#111111", "#222222", "#666666"]);
    expect(series(6, palette)).toBe("#7a7a7a");
    expect(series(9, palette)).toBe("#7a7a7a");
    expect(band("#2a96e0")).toBe("rgba(42, 150, 224, 0.15)");
  });

  it("reads the colours from the design system's tokens", () => {
    document.documentElement.style.setProperty("--series-1", "#2a96e0");
    expect(ink().series[0]).toBe("#2a96e0");
    document.documentElement.style.removeProperty("--series-1");
  });
});
