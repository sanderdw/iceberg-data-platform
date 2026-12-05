// Light and dark as equals, like the platform portals, and the chart palette of the Iceberg Data Platform Design
// System (docs/develop/design-system.md, Charts). Every colour is read from the tokens of design-system.css, so the
// stylesheet stays the one source of truth and a chart follows the theme switch: six categorical series in a fixed
// order, then grey for Other; a sequential blue; a diverging orange and blue; grid, axis and tick colours.
import type { ChartOptions } from "chart.js";
import { useEffect, useState } from "react";

export type Theme = "dark" | "light";
const KEY = "iceberg-theme";

export function currentTheme(): Theme {
  return document.documentElement.dataset.theme === "light" ? "light" : "dark";
}

// The page starts in the saved theme (public/assets/theme.js); this switches it and saves the choice.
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
  window.dispatchEvent(new Event("ml-theme"));
}

export function useTheme(): [Theme, () => void] {
  const [theme, setTheme] = useState<Theme>(currentTheme);
  useEffect(() => {
    const update = () => setTheme(currentTheme());
    window.addEventListener("ml-theme", update);
    return () => window.removeEventListener("ml-theme", update);
  }, []);
  return [theme, () => applyTheme(theme === "dark" ? "light" : "dark")];
}

export type Ink = {
  mode: Theme;
  surface: string; surfaceRaised: string; border: string;
  display: string; primary: string; secondary: string;
  // Six categorical colours in their fixed order, and Other.
  series: string[]; other: string;
  sequential: string[]; diverging: { low: string; mid: string; high: string };
  grid: string; axis: string;
  // Only for a judged value, such as a gauge or a passed/failed bar; never a series colour.
  success: string; warning: string; fail: string;
  body: string; mono: string;
};

// Only reached when the stylesheet is not loaded (unit tests): a neutral grey, never a value of its own.
const MISSING = "#888888";

// The palette as the page's tokens give it now.
export function ink(): Ink {
  const style = typeof getComputedStyle === "function" ? getComputedStyle(document.documentElement) : undefined;
  const token = (name: string, fallback = MISSING) => style?.getPropertyValue(`--${name}`).trim() || fallback;
  return {
    mode: currentTheme(),
    surface: token("surface"), surfaceRaised: token("surface-raised"), border: token("border"),
    display: token("text-display"), primary: token("text-primary"), secondary: token("text-secondary"),
    series: [1, 2, 3, 4, 5, 6].map((n) => token(`series-${n}`)), other: token("series-other"),
    sequential: [1, 2, 3, 4, 5, 6, 7, 8].map((n) => token(`sequential-${n}`)),
    diverging: { low: token("diverging-low"), mid: token("diverging-mid"), high: token("diverging-high") },
    grid: token("grid"), axis: token("axis"),
    success: token("success"), warning: token("warning"), fail: token("fail"),
    body: token("body", "'Space Grotesk', system-ui, sans-serif"), mono: token("mono", "'Space Mono', ui-monospace, monospace"),
  };
}

// The colour of the series at `index`, in the fixed order: blue, orange, magenta, green, violet, teal, then grey
// for everything after the sixth, grouped as Other. One series is blue.
export function series(index: number, palette: Ink = ink()): string {
  return index < palette.series.length ? palette.series[index] : palette.other;
}

// A colour at a given opacity, such as a range band: the series colour at 15%.
export function band(color: string, opacity = 0.15): string {
  const hex = color.replace("#", "");
  const full = hex.length === 3 ? [...hex].map((c) => c + c).join("") : hex;
  if (!/^[0-9a-f]{6}$/i.test(full)) return `color-mix(in srgb, ${color} ${Math.round(opacity * 100)}%, transparent)`;
  const [r, g, b] = [0, 2, 4].map((at) => parseInt(full.slice(at, at + 2), 16));
  return `rgba(${r}, ${g}, ${b}, ${opacity})`;
}

// Points only on hover, or when there are fewer than a dozen values.
export function pointRadius(values: number): number {
  return values < 12 ? 3 : 0;
}

// Bars with 4px top corners, at most 48px wide, as in Conversational BI.
export const BAR = { borderRadius: { topLeft: 4, topRight: 4, bottomLeft: 0, bottomRight: 0 }, borderSkipped: false,
  barPercentage: 0.92, categoryPercentage: 0.8, maxBarThickness: 48 } as const;

// Chart.js on the tokens: grid lines in --grid, axis lines and ticks in --axis, tick labels in --text-secondary at
// 12px, Space Grotesk, lines 2px, no animation. The legend is the card's own (.chart-legend), so Chart.js draws none.
export function baseOptions(palette: Ink = ink(), { x, y }: { x?: string; y?: string } = {}): ChartOptions {
  const font = { family: palette.body, size: 12 };
  const ticks = { color: palette.secondary, font, maxRotation: 0, autoSkipPadding: 12 };
  const title = (text?: string) => ({ display: Boolean(text), text: text ?? "", color: palette.secondary, font });
  return {
    responsive: true,
    maintainAspectRatio: false,
    animation: false,
    interaction: { mode: "index", intersect: false },
    layout: { padding: { top: 8, right: 8 } },
    elements: {
      line: { borderWidth: 2, tension: 0 },
      point: { radius: 0, hoverRadius: 4, hitRadius: 6 },
      bar: { borderRadius: 4 },
    },
    scales: {
      x: { ticks, grid: { display: false }, border: { color: palette.axis }, title: title(x) },
      y: { ticks, grid: { color: palette.grid, tickColor: palette.axis }, border: { display: false }, title: title(y) },
    },
    plugins: {
      legend: { display: false },
      tooltip: {
        backgroundColor: palette.surface,
        borderColor: palette.border,
        borderWidth: 1,
        cornerRadius: 8,
        titleColor: palette.display,
        bodyColor: palette.primary,
        titleFont: { ...font, weight: 500 },
        bodyFont: font,
        padding: 10,
        boxPadding: 4,
        usePointStyle: true,
      },
    },
  };
}
