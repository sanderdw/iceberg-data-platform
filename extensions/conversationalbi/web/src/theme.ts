// Light and dark as equals, like the platform portals; Chart.js on the Iceberg Data Platform Design System
// (docs/develop/design-system.md, Charts): six categorical colours in a fixed order, then grey for Other, a hairline
// grid, Space Grotesk ticks at 12px, 2px lines, bars with 4px top corners and no animation. The colours come from the
// design system's tokens (--series-1 to --series-6, --series-other, --grid, --axis and the text and surface tokens),
// read from the page, so design-system.css stays the one source of truth.
import type { ChartOptions } from "chart.js";
import { useEffect, useState } from "react";

export type Theme = "dark" | "light";
const KEY = "iceberg-theme";

export type Palette = {
  series: string[]; other: string; grid: string; axis: string;
  display: string; primary: string; secondary: string; surface: string; borderVisible: string;
};

// The contract's values (contracts/design-system/v1/design-system.css), for where the stylesheet is not loaded, such as
// the tests; chart.test.ts checks they match the contract.
export const TOKENS: Record<Theme, Palette> = {
  dark: {
    series: ["#2a96e0", "#f07422", "#e45cb0", "#3fb156", "#9b80f5", "#14b3a0"], other: "#7a7a7a",
    grid: "#1f1f1f", axis: "#4a4a4a", display: "#fff", primary: "#e8e8e8", secondary: "#999", surface: "#111",
    borderVisible: "#333",
  },
  light: {
    series: ["#1a86d0", "#e8650a", "#d6409f", "#2f9e44", "#7c5ce6", "#00a693"], other: "#8a8a8a",
    grid: "#eee", axis: "#bdbdbd", display: "#000", primary: "#1a1a1a", secondary: "#666", surface: "#fff",
    borderVisible: "#ccc",
  },
};

// At most six series; the rest is grouped as Other.
export const MAX_SERIES = 6;

export function currentTheme(): Theme {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

// The page starts in the saved theme (public/assets/theme.js); this switches it and saves the choice. Charts listen to
// the event and draw again with the new theme's tokens.
export function applyTheme(theme: Theme) {
  const root = document.documentElement;
  root.dataset.theme = theme;
  root.classList.toggle("dark", theme === "dark"); // CopilotKit's dark variant
  document.querySelector('meta[name="theme-color"]')?.setAttribute("content", theme === "light" ? "#f5f5f5" : "#000000");
  try {
    localStorage.setItem(KEY, theme);
  } catch {
    /* The choice lasts for this page only. */
  }
  window.dispatchEvent(new Event("cbi-theme"));
}

export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(currentTheme);
  useEffect(() => {
    const update = () => setTheme(currentTheme());
    window.addEventListener("cbi-theme", update);
    return () => window.removeEventListener("cbi-theme", update);
  }, []);
  return [theme, () => applyTheme(theme === "dark" ? "light" : "dark")];
}

// The theme's chart tokens as the page defines them, or the contract's values where the page has no stylesheet or shows
// the other theme.
export function palette(theme: Theme): Palette {
  const fallback = TOKENS[theme];
  if (typeof document === "undefined" || currentTheme() !== theme) return fallback;
  const style = getComputedStyle(document.documentElement);
  const token = (name: string, value: string) => style.getPropertyValue(name).trim() || value;
  return {
    series: fallback.series.map((value, i) => token(`--series-${i + 1}`, value)),
    other: token("--series-other", fallback.other),
    grid: token("--grid", fallback.grid),
    axis: token("--axis", fallback.axis),
    display: token("--text-display", fallback.display),
    primary: token("--text-primary", fallback.primary),
    secondary: token("--text-secondary", fallback.secondary),
    surface: token("--surface", fallback.surface),
    borderVisible: token("--border-visible", fallback.borderVisible),
  };
}

// A series' colour by its place: blue, orange, magenta, green, violet, teal, whatever the data; Other is grey.
export function seriesColor(index: number, theme: Theme, other = false): string {
  const p = palette(theme);
  return other || index >= p.series.length ? p.other : p.series[index];
}

// A colour at an opacity, for an area or a range band (15%).
export function alpha(color: string, opacity: number): string {
  const hex = color.replace("#", "");
  const full = hex.length === 3 ? [...hex].map((c) => c + c).join("") : hex;
  const n = parseInt(full, 16);
  if (!/^[0-9a-f]{6}$/i.test(full)) return color;
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${opacity})`;
}

export const BODY = "'Space Grotesk', system-ui, sans-serif";

export function baseOptions(theme: Theme): ChartOptions {
  const c = palette(theme);
  const font = { family: BODY, size: 12 };
  const ticks = { color: c.secondary, font, maxRotation: 0, autoSkipPadding: 12 };
  return {
    responsive: true,
    maintainAspectRatio: false,
    animation: false,
    interaction: { mode: "index", intersect: false },
    layout: { padding: { top: 8, right: 8 } },
    scales: {
      x: { ticks, grid: { display: false }, border: { color: c.axis } },
      y: { ticks, grid: { color: c.grid }, border: { display: false } },
    },
    plugins: {
      // The card draws the legend in HTML (.chart-legend), from two series.
      legend: { display: false },
      tooltip: {
        backgroundColor: c.surface,
        borderColor: c.borderVisible,
        borderWidth: 1,
        cornerRadius: 8,
        titleColor: c.display,
        bodyColor: c.primary,
        titleFont: { ...font, weight: 500 },
        bodyFont: font,
        padding: 10,
        boxPadding: 4,
        usePointStyle: true,
      },
    },
  };
}
