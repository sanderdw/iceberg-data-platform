import type { SandboxFunction } from "@copilotkit/react-core/v2";
import { useMemo } from "react";
import { z } from "zod";
import { api, type ModelDetail, type Run } from "./api";

const MODEL_ID = z.object({
  modelId: z.string().regex(/^model-[a-f0-9]{24}$/).describe("The trained model id (model-...)."),
});

const RUN_ID = z.object({
  runId: z.string().regex(/^run-[a-f0-9]{24}$/).describe("The completed scoring run id (run-...)."),
});

const EMPTY = z.object({});

// The palette of Charts.tsx and the page's tokens: every grey at least 3:1 against bg in its theme.
function currentTheme() {
  const light = document.documentElement.dataset.theme === "light";
  return {
    mode: light ? "light" : "dark",
    colors: light
      ? {
          bg: "#ffffff",
          surface: "#f0f0f0",
          border: "#e8e8e8",
          textDisplay: "#000000",
          textPrimary: "#1a1a1a",
          textSecondary: "#666666",
          grid: "rgba(0, 0, 0, 0.08)",
          actual: "#666666",
          predicted: "#000000",
          band: "rgba(0, 0, 0, 0.1)",
          baseline: "#888888",
          positive: "#000000",
          negative: "#888888",
          success: "#2a7340",
        }
      : {
          bg: "#111111",
          surface: "#1a1a1a",
          border: "#222222",
          textDisplay: "#ffffff",
          textPrimary: "#e8e8e8",
          textSecondary: "#999999",
          grid: "rgba(255, 255, 255, 0.08)",
          actual: "#999999",
          predicted: "#ffffff",
          band: "rgba(255, 255, 255, 0.12)",
          baseline: "#777777",
          positive: "#ffffff",
          negative: "#777777",
          success: "#4a9e5c",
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
    description: "Get the current Iceberg Machine Learning light/dark theme mode, color palette, and local chartJsUrl.",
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

3. VISUAL STYLE (NOTHING DESIGN SYSTEM):
- Read theme colors from the returned data.theme.colors (supports both dark and light mode automatically). Use no other colours.
- Monochrome: series are told apart by brightness and dash pattern, never by hue. No coloured boxes, borders, backgrounds or left bars; colors.success colours a value's text only.
- On init, set document.documentElement.style.colorScheme = data.theme.mode, document.documentElement.style.background = data.theme.colors.bg, and document.body.style.background = data.theme.colors.bg so there are no white corner slivers around the card.
- Flat, crisp surface: 1px solid border, 8px border-radius, zero drop shadows, clean sans-serif body + monospace uppercase eyebrows/KPI figures.
- Give every chart wrapper a fixed pixel height in CSS (e.g., .chart-wrap { position: relative; height: 320px; width: 100%; }) so the iframe measures its final height cleanly and Chart.js renders with { responsive: true, maintainAspectRatio: false }.

4. CHART RECIPES FOR END-RESULT INSPECTION:
- Regression (Forecast / Predicted vs Actuals):
  - Default view: Line chart with X-axis = formatted timestamps/row labels (maxTicksLimit: 8) and Y-axis = target name.
  - Plot datasets in this order so the shaded 10%-90% prediction band works cleanly in Chart.js:
    1. Low bound (series.map(p => p.low)): borderWidth: 0, pointRadius: 0, fill: false, label hidden from legend.
    2. High bound (series.map(p => p.high)): borderWidth: 0, pointRadius: 0, fill: '-1', backgroundColor: colors.band, label: inspection.bandLabel || '10%–90% band'.
    3. Predicted / Forecast (series.map(p => p.predicted)): borderColor: colors.predicted, borderWidth: 2, pointRadius: 0, tension: 0.15.
    4. Realized / Actual (series.map(p => p.actual), when present): borderColor: colors.actual, borderDash: [6, 4], borderWidth: 1.75, pointRadius: 0, tension: 0.1.
    5. Baseline (series.map(p => p.baseline), optional): borderColor: colors.baseline, borderDash: [2, 3], borderWidth: 1.25, pointRadius: 0.
  - Provide compact interactive view tabs (e.g. "Forecast vs actuals", "Residuals", "Feature importance") that destroy the previous Chart instance and redraw on the same canvas.
- Classification (Binary / Multiclass):
  - Default view: Predicted probability distribution split by actual class (grouped bars from inspection.probabilityHistogram) or time trend (inspection.timeSeries) when available, plus interactive tabs for "Calibration" (report.calibration.bins vs ideal y=x) and "Feature importance" (report.importance).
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
