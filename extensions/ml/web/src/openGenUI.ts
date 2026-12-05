import type { SandboxFunction } from "@copilotkit/react-core/v2";
import { useMemo } from "react";
import { z } from "zod";
import { api, type ModelDetail, type Run } from "./api";
import { ink } from "./theme";

const MODEL_ID = z.object({
  modelId: z.string().regex(/^model-[a-f0-9]{24}$/).describe("The trained model id (model-...)."),
});

const RUN_ID = z.object({
  runId: z.string().regex(/^run-[a-f0-9]{24}$/).describe("The completed scoring run id (run-...)."),
});

const EMPTY = z.object({});

// The palette of Charts.tsx, read from the page's tokens (theme.ts): the categorical series in their fixed order, the
// sequential and diverging ramps, and the status colours for a judged value only.
function currentTheme() {
  const p = ink();
  return {
    mode: p.mode,
    fonts: { body: p.body, mono: p.mono },
    colors: {
      bg: p.surface,
      surface: p.surfaceRaised,
      border: p.border,
      textDisplay: p.display,
      textPrimary: p.primary,
      textSecondary: p.secondary,
      grid: p.grid,
      axis: p.axis,
      series: p.series,
      other: p.other,
      sequential: p.sequential,
      diverging: p.diverging,
      success: p.success,
      warning: p.warning,
      fail: p.fail,
    },
  };
}

const SANDBOX_FUNCTIONS: SandboxFunction[] = [
  {
    name: "getModelReport",
    description:
      "Load a trained model's full report, real test-set inspection series (actual vs predicted + 10%-90% band for regression, or probability histogram/calibration/time trend for classification), feature importance, candidates, local chartJsUrl, and current UI theme.",
    parameters: MODEL_ID,
    handler: async (args) => {
      const { modelId } = MODEL_ID.parse(args);
      const model = await api<ModelDetail>(`/api/v1/models/${modelId}`);
      return {
        id: model.id,
        name: model.name,
        environment: model.environment,
        problem: model.problem,
        target: model.target,
        candidate: model.candidate,
        verdict: model.verdict,
        metric: model.metric,
        testScore: model.testScore,
        baselineScore: model.baselineScore,
        skill: model.skill,
        threshold: model.threshold,
        report: model.report,
        theme: currentTheme(),
        chartJsUrl: `${window.location.origin}/assets/chart.umd.min.js`,
      };
    },
  },
  {
    name: "getScoreRun",
    description:
      "Load a completed scoring run's real prediction series (with optional 10%-90% band and realized values when present), summary, top drivers, local chartJsUrl, and current UI theme.",
    parameters: RUN_ID,
    handler: async (args) => {
      const { runId } = RUN_ID.parse(args);
      const run = await api<Run>(`/api/v1/runs/${runId}`);
      return {
        id: run.id,
        status: run.status,
        model: run.model,
        output: run.output,
        summary: run.summary,
        inspection: run.inspection ?? null,
        theme: currentTheme(),
        chartJsUrl: `${window.location.origin}/assets/chart.umd.min.js`,
      };
    },
  },
  {
    name: "getTheme",
    description: "Get the current light/dark theme mode, the colour palette (categorical series in their fixed order, Other, sequential, diverging, grid, axis and the status colours for judged values), the fonts, and the local chartJsUrl.",
    parameters: EMPTY,
    handler: async () => ({
      ...currentTheme(),
      chartJsUrl: `${window.location.origin}/assets/chart.umd.min.js`,
    }),
  },
];

function buildDesignSkill(origin: string): string {
  const chartUrl = `${origin}/assets/chart.umd.min.js`;
  return `When generating visual inspection UIs with generateSandboxedUi, follow these strict rules:

1. CHART.JS ONLY — LOCAL ASSET:
- Always visualize data with Chart.js loaded from the local extension asset "${chartUrl}".
- NEVER load scripts, fonts, or stylesheets from external CDNs (unpkg, jsdelivr, cdnjs, googleapis, etc.) — they are blocked by Content Security Policy.
- Load Chart.js dynamically inside jsFunctions with an async helper that resolves immediately if window.Chart exists, otherwise appends <script src="${chartUrl}"> and awaits onload.

2. REAL COMPUTED DATA ONLY — NEVER HARDCODE DATA POINTS:
- Always fetch real data via Websandbox.connection.remote.getModelReport({ modelId }) or Websandbox.connection.remote.getScoreRun({ runId }).
- Never invent, approximate, or paste synthetic series arrays into HTML/JS. Every plotted point and KPI must come from the returned object.

3. VISUAL STYLE (ICEBERG DATA PLATFORM DESIGN SYSTEM):
- Read every colour from the returned data.theme.colors (dark and light follow automatically). Use no other colours.
- Categorical series take colors.series in its fixed order: the first series colors.series[0] (blue), the second colors.series[1] (orange), and so on, whatever the data. At most six series; group the rest as "Other" in colors.other. A scatter plot uses at most three series. One series is always colors.series[0]: never colour the bars of one series by category.
- A range band, such as the 10%-90% band, is its series colour at 15% opacity. A reference line (perfect match, perfect calibration) is colors.axis, dashed.
- colors.success, colors.warning and colors.fail only for a judged value, such as a gauge or a passed/failed bar, never as a series colour. colors.sequential is one blue ramp for a heatmap; colors.diverging (low, mid, high) is for a change or a residual.
- On init, set document.documentElement.style.colorScheme = data.theme.mode, document.documentElement.style.background = data.theme.colors.bg, and document.body.style.background = data.theme.colors.bg so there are no white corner slivers around the card.
- The card: colors.bg, a 1px colors.border border, 16px border-radius, 16px padding, no shadows, no coloured borders or left bars. Font data.theme.fonts.body for all text; data.theme.fonts.mono only for column names and code.
- Every chart has a title in sentence case, its unit and source below it in colors.textSecondary, a legend when it has two series or more (none for one series), and a "Show the data" button that shows a table with the same numbers. Sentence case everywhere: no capitals, no text in brackets.
- Chart.js: grid lines colors.grid, axis lines colors.axis, tick labels colors.textSecondary at 12px, lines 2px, points only on hover or for fewer than a dozen values, bars with 4px top corners (borderRadius: { topLeft: 4, topRight: 4 }, borderSkipped: false), no animation, Chart.js legend off (draw the legend in HTML).
- Give every chart wrapper a fixed pixel height in CSS (e.g., .chart-wrap { position: relative; height: 320px; width: 100%; }) so the iframe measures its final height cleanly and Chart.js renders with { responsive: true, maintainAspectRatio: false }.

4. CHART RECIPES FOR END-RESULT INSPECTION:
- Regression (Forecast / Predicted vs Actuals):
  - Default view: Line chart with X-axis = formatted timestamps/row labels (maxTicksLimit: 8) and Y-axis = target name.
  - Plot datasets in this order so the shaded 10%-90% prediction band works cleanly in Chart.js:
    1. Low bound (series.map(p => p.low)): borderWidth: 0, pointRadius: 0, fill: false, label hidden from legend.
    2. High bound (series.map(p => p.high)): borderWidth: 0, pointRadius: 0, fill: '-1', backgroundColor: colors.series[0] at 15% opacity, label: inspection.bandLabel || '10%–90% band'.
    3. Predicted / Forecast (series.map(p => p.predicted)): borderColor: colors.series[0], borderWidth: 2, pointRadius: 0, tension: 0.15.
    4. Realized / Actual (series.map(p => p.actual), when present): borderColor: colors.series[1], borderWidth: 2, pointRadius: 0, tension: 0.15.
    5. Always guessing (series.map(p => p.baseline), optional): borderColor: colors.series[2], borderWidth: 1.5, pointRadius: 0.
  - Provide view tabs as pill buttons in sentence case (e.g. "Forecast and actuals", "Residuals", "Feature importance") that destroy the previous Chart instance and redraw on the same canvas.
- Classification (Binary / Multiclass):
  - Default view: Predicted probability distribution split by actual class (grouped bars from inspection.probabilityHistogram: colors.series[0] for the positive class, colors.series[1] for the other) or time trend (inspection.timeSeries) when available, plus interactive tabs for "Calibration" (report.calibration.bins vs ideal y=x) and "Feature importance" (report.importance).
- Feature importance (report.importance) and the per-class accuracy are one series: bars in colors.series[0]; the axis names the columns or classes.
- Always destroy any previous Chart instance before creating a new one on tab switch, and format numbers cleanly (max 3 decimals) in tooltips and KPI tiles.
- Initialize directly in the first jsExpressions entry (e.g. init()); never wait for DOMContentLoaded or window.onload.`;
}

export function useOpenGenerativeUIConfig() {
  return useMemo(() => {
    const origin = typeof window !== "undefined" ? window.location.origin : "";
    return {
      designSkill: buildDesignSkill(origin),
      sandboxFunctions: SANDBOX_FUNCTIONS,
    };
  }, []);
}
