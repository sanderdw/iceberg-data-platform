import Chart, { type ChartConfiguration } from "chart.js/auto";
import { useEffect, useMemo, useRef, useState } from "react";
import { figure, type ModelDetail, type ModelInspection } from "../api";

type TabKey = "main" | "secondary" | "tertiary";

function readPalette() {
  const light = typeof document !== "undefined" && document.documentElement.dataset.theme === "light";
  return light
    ? {
        text: "#1a1a1a",
        muted: "#666666",
        grid: "rgba(0, 0, 0, 0.08)",
        actual: "#d71921",
        predicted: "#2563eb",
        band: "rgba(37, 99, 235, 0.16)",
        baseline: "#888888",
        positive: "#d71921",
        negative: "#52525b",
        bar: "#1a1a1a",
      }
    : {
        text: "#e8e8e8",
        muted: "#999999",
        grid: "rgba(255, 255, 255, 0.08)",
        actual: "#ef4444",
        predicted: "#3b82f6",
        band: "rgba(59, 130, 246, 0.22)",
        baseline: "#737373",
        positive: "#ef4444",
        negative: "#60a5fa",
        bar: "#e8e8e8",
      };
}

function formatAxisLabel(raw: string, isTime: boolean): string {
  if (!isTime) return raw;
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw.slice(0, 16);
  return d.toLocaleDateString("en", { month: "short", day: "numeric", timeZone: "UTC" });
}

function formatTooltipLabel(raw: string, isTime: boolean): string {
  if (!isTime) return raw;
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw;
  return d.toISOString().replace("T", " ").slice(0, 16) + " UTC";
}

function ChartCanvas({ config, label }: { config: ChartConfiguration; label: string }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const chart = new Chart(canvas, config);
    return () => chart.destroy();
  }, [config]);
  return (
    <div className="chart-box">
      <canvas ref={canvasRef} role="img" aria-label={label} />
    </div>
  );
}

function useThemeVersion() {
  const [version, setVersion] = useState(0);
  useEffect(() => {
    if (typeof MutationObserver === "undefined") return;
    const observer = new MutationObserver(() => setVersion((v) => v + 1));
    observer.observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    return () => observer.disconnect();
  }, []);
  return version;
}

export function ModelInspectionChart({ model }: { model: ModelDetail }) {
  const inspection: ModelInspection | undefined = model.report.inspection;
  const themeVersion = useThemeVersion();
  const [tab, setTab] = useState<TabKey>("main");

  const tabs = useMemo(() => {
    if (!inspection) return [];
    if (inspection.kind === "regression") {
      return [
        { key: "main" as TabKey, label: inspection.isTime ? "Forecast vs actuals" : "Predicted vs actuals" },
        { key: "secondary" as TabKey, label: "Actual vs predicted" },
        ...(inspection.residualHistogram.length > 0 ? [{ key: "tertiary" as TabKey, label: "Residuals" }] : []),
      ];
    }
    if (inspection.kind === "binary") {
      return [
        ...(inspection.timeSeries.length > 1
          ? [{ key: "main" as TabKey, label: "Over time" }]
          : [{ key: "main" as TabKey, label: "Probability distribution" }]),
        ...(inspection.timeSeries.length > 1
          ? [{ key: "secondary" as TabKey, label: "Probability distribution" }]
          : []),
        ...(model.report.calibration?.bins?.length ? [{ key: "tertiary" as TabKey, label: "Calibration" }] : []),
      ];
    }
    return [{ key: "main" as TabKey, label: "Per-class accuracy" }];
  }, [inspection, model.report.calibration]);

  const config = useMemo<ChartConfiguration | null>(() => {
    if (!inspection) return null;
    const p = readPalette();
    const font = { family: "'Space Mono', monospace", size: 11 };
    const commonPlugins = {
      legend: { labels: { color: p.text, font, boxWidth: 14, filter: (item: { text: string }) => Boolean(item.text) } },
      tooltip: { mode: "index" as const, intersect: false },
    };

    if (inspection.kind === "regression") {
      const series = inspection.series;
      if (tab === "main") {
        return {
          type: "line",
          data: {
            labels: series.map((pt) => formatAxisLabel(pt.x, inspection.isTime)),
            datasets: [
              {
                label: "",
                data: series.map((pt) => pt.low),
                borderWidth: 0,
                pointRadius: 0,
                fill: false,
              },
              {
                label: inspection.bandLabel,
                data: series.map((pt) => pt.high),
                borderWidth: 0,
                pointRadius: 0,
                fill: "-1",
                backgroundColor: p.band,
              },
              {
                label: `${model.candidate ?? "Model"} predicted`,
                data: series.map((pt) => pt.predicted),
                borderColor: p.predicted,
                backgroundColor: p.predicted,
                borderWidth: 2,
                pointRadius: 0,
                tension: 0.15,
              },
              {
                label: "Realized",
                data: series.map((pt) => pt.actual),
                borderColor: p.actual,
                backgroundColor: p.actual,
                borderWidth: 1.6,
                pointRadius: 0,
                tension: 0.1,
              },
              {
                label: "Baseline",
                data: series.map((pt) => pt.baseline),
                borderColor: p.baseline,
                borderDash: [5, 5],
                borderWidth: 1.2,
                pointRadius: 0,
                hidden: true,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            interaction: { mode: "index", intersect: false },
            plugins: {
              ...commonPlugins,
              tooltip: {
                mode: "index",
                intersect: false,
                callbacks: {
                  title: (items) => {
                    const idx = items[0]?.dataIndex ?? 0;
                    return series[idx] ? formatTooltipLabel(series[idx].x, inspection.isTime) : "";
                  },
                },
              },
            },
            scales: {
              x: {
                ticks: { color: p.muted, font, maxTicksLimit: 8, maxRotation: 0 },
                grid: { color: p.grid },
                title: { display: true, text: inspection.xLabel, color: p.muted, font },
              },
              y: {
                ticks: { color: p.muted, font },
                grid: { color: p.grid },
                title: { display: true, text: inspection.yLabel, color: p.muted, font },
              },
            },
          },
        };
      }
      if (tab === "secondary") {
        const vals = series.flatMap((pt) => [pt.actual, pt.predicted]);
        const lo = vals.length ? Math.min(...vals) : 0;
        const hi = vals.length ? Math.max(...vals) : 1;
        return {
          type: "scatter",
          data: {
            datasets: [
              {
                label: "Test rows (actual vs predicted)",
                data: series.map((pt) => ({ x: pt.actual, y: pt.predicted })),
                backgroundColor: p.predicted,
                pointRadius: 3,
              },
              {
                type: "line",
                label: "Perfect match",
                data: [{ x: lo, y: lo }, { x: hi, y: hi }],
                borderColor: p.actual,
                borderDash: [5, 5],
                borderWidth: 1.5,
                pointRadius: 0,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { labels: { color: p.text, font } } },
            scales: {
              x: {
                ticks: { color: p.muted, font },
                grid: { color: p.grid },
                title: { display: true, text: `Realized ${inspection.yLabel}`, color: p.muted, font },
              },
              y: {
                ticks: { color: p.muted, font },
                grid: { color: p.grid },
                title: { display: true, text: `Predicted ${inspection.yLabel}`, color: p.muted, font },
              },
            },
          },
        };
      }
      const hist = inspection.residualHistogram;
      return {
        type: "bar",
        data: {
          labels: hist.map((b) => `${figure(b.from, 2)}..${figure(b.to, 2)}`),
          datasets: [{ label: "Test rows", data: hist.map((b) => b.count), backgroundColor: p.predicted }],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { labels: { color: p.text, font } } },
          scales: {
            x: {
              ticks: { color: p.muted, font, maxRotation: 35 },
              grid: { color: p.grid },
              title: { display: true, text: "Residual (realized − predicted)", color: p.muted, font },
            },
            y: {
              ticks: { color: p.muted, font },
              grid: { color: p.grid },
              title: { display: true, text: "Test rows", color: p.muted, font },
            },
          },
        },
      };
    }

    if (inspection.kind === "binary") {
      const showTime = tab === "main" && inspection.timeSeries.length > 1;
      const showProb = (tab === "main" && inspection.timeSeries.length <= 1) || tab === "secondary";
      if (showTime) {
        const ts = inspection.timeSeries;
        return {
          type: "line",
          data: {
            labels: ts.map((pt) => formatAxisLabel(pt.x, true)),
            datasets: [
              {
                label: "Predicted probability",
                data: ts.map((pt) => +(pt.predictedRate * 100).toFixed(1)),
                borderColor: p.predicted,
                borderWidth: 2,
                pointRadius: 2,
                tension: 0.2,
              },
              {
                label: `Realized ${inspection.positiveClass} rate`,
                data: ts.map((pt) => +(pt.actualRate * 100).toFixed(1)),
                borderColor: p.actual,
                borderWidth: 2,
                pointRadius: 2,
                tension: 0.15,
              },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: commonPlugins,
            scales: {
              x: { ticks: { color: p.muted, font, maxTicksLimit: 8 }, grid: { color: p.grid } },
              y: {
                ticks: { color: p.muted, font, callback: (v) => `${v}%` },
                grid: { color: p.grid },
                title: { display: true, text: "Rate (%)", color: p.muted, font },
              },
            },
          },
        };
      }
      if (showProb) {
        const bins = inspection.probabilityHistogram;
        return {
          type: "bar",
          data: {
            labels: bins.map((b) => b.label),
            datasets: [
              { label: `Actual: ${inspection.positiveClass}`, data: bins.map((b) => b.positive), backgroundColor: p.positive },
              { label: "Actual: other", data: bins.map((b) => b.negative), backgroundColor: p.negative },
            ],
          },
          options: {
            responsive: true,
            maintainAspectRatio: false,
            plugins: { legend: { labels: { color: p.text, font } } },
            scales: {
              x: {
                ticks: { color: p.muted, font },
                grid: { color: p.grid },
                title: { display: true, text: "Predicted probability", color: p.muted, font },
              },
              y: {
                ticks: { color: p.muted, font },
                grid: { color: p.grid },
                title: { display: true, text: "Test rows", color: p.muted, font },
              },
            },
          },
        };
      }
      const cal = model.report.calibration?.bins ?? [];
      return {
        type: "line",
        data: {
          labels: cal.map((b) => `${Math.round(b.predicted * 100)}%`),
          datasets: [
            {
              label: "Observed rate",
              data: cal.map((b) => +(b.observed * 100).toFixed(1)),
              borderColor: p.predicted,
              backgroundColor: p.predicted,
              borderWidth: 2,
              pointRadius: 4,
            },
            {
              label: "Perfect calibration",
              data: cal.map((b) => +(b.predicted * 100).toFixed(1)),
              borderColor: p.baseline,
              borderDash: [5, 5],
              borderWidth: 1.5,
              pointRadius: 0,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: commonPlugins,
          scales: {
            x: { ticks: { color: p.muted, font }, grid: { color: p.grid }, title: { display: true, text: "Predicted", color: p.muted, font } },
            y: {
              min: 0,
              max: 100,
              ticks: { color: p.muted, font, callback: (v) => `${v}%` },
              grid: { color: p.grid },
              title: { display: true, text: "Observed (%)", color: p.muted, font },
            },
          },
        },
      };
    }

    const { classes, matrix } = inspection.confusion;
    const totals = matrix.map((row) => row.reduce((a, b) => a + b, 0));
    const correct = matrix.map((row, idx) => (totals[idx] ? +((row[idx] / totals[idx]) * 100).toFixed(1) : 0));
    return {
      type: "bar",
      data: {
        labels: classes,
        datasets: [{ label: "Correct on test part (%)", data: correct, backgroundColor: p.predicted }],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { labels: { color: p.text, font } } },
        scales: {
          x: { ticks: { color: p.muted, font }, grid: { color: p.grid } },
          y: { min: 0, max: 100, ticks: { color: p.muted, font, callback: (v) => `${v}%` }, grid: { color: p.grid } },
        },
      },
    };
  }, [inspection, model.candidate, model.report.calibration, tab, themeVersion]);

  if (!inspection || !config) return null;

  return (
    <section className="gen-card chart-panel" aria-label="Visual inspection">
      <div className="gen-head">
        <div className="eyebrow">
          TEST-SET VISUALIZATION · {figure(inspection.totalPoints)} TEST ROWS
        </div>
        {tabs.length > 1 && (
          <div className="chart-tabs" role="tablist" aria-label="Chart views">
            {tabs.map((item) => (
              <button
                key={item.key}
                type="button"
                role="tab"
                aria-selected={tab === item.key}
                className={tab === item.key ? "chart-tab active" : "chart-tab"}
                onClick={() => setTab(item.key)}
              >
                {item.label}
              </button>
            ))}
          </div>
        )}
      </div>
      <ChartCanvas config={config} label={`${model.name} test-set chart`} />
      {inspection.kind === "regression" && (
        <p className="hint">
          Showing {figure(inspection.series.length)} of {figure(inspection.totalPoints)} held-out test rows in{" "}
          {inspection.isTime ? "time order" : "test order"}. Shaded area is the {inspection.bandLabel}.
        </p>
      )}
    </section>
  );
}
