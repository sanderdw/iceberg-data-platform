import Chart, { type ChartConfiguration, type ChartDataset, type ChartOptions } from "chart.js/auto";
import { useEffect, useMemo, useRef, useState } from "react";
import { figure, type ModelDetail, type ModelInspection } from "../api";
import { band, BAR, baseOptions, ink, pointRadius, series as seriesColor, type Ink } from "../theme";

type TabKey = "main" | "secondary" | "tertiary";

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

type DataTable = { columns: string[]; rows: (string | number | null | undefined)[][] };
const percent = (value: number) => +(value * 100).toFixed(1);

// The numbers behind the chart in view, for "Show the data": the chart's text alternative.
function dataTable(model: ModelDetail, inspection: ModelInspection, tab: TabKey): DataTable {
  if (inspection.kind === "regression") {
    const series = inspection.series;
    if (tab === "main") {
      return {
        columns: [inspection.xLabel, `${model.candidate ?? "Model"} predicted`, "Realized", "Always guessing",
          `${inspection.bandLabel}: low`, `${inspection.bandLabel}: high`],
        rows: series.map((pt) => [formatTooltipLabel(pt.x, inspection.isTime), pt.predicted, pt.actual, pt.baseline, pt.low, pt.high]),
      };
    }
    if (tab === "secondary") {
      return { columns: [`Realized ${inspection.yLabel}`, `Predicted ${inspection.yLabel}`],
        rows: series.map((pt) => [pt.actual, pt.predicted]) };
    }
    return { columns: ["Residual (realized − predicted)", "Test rows"],
      rows: inspection.residualHistogram.map((b) => [`${figure(b.from, 2)} to ${figure(b.to, 2)}`, b.count]) };
  }
  if (inspection.kind === "binary") {
    const hasTime = inspection.timeSeries.length > 1;
    if (tab === "main" && hasTime) {
      return { columns: ["Time", "Predicted probability (%)", `Realized ${inspection.positiveClass} rate (%)`, "Test rows"],
        rows: inspection.timeSeries.map((pt) => [formatTooltipLabel(pt.x, true), percent(pt.predictedRate), percent(pt.actualRate), pt.rows]) };
    }
    if (tab === "main" || tab === "secondary") {
      return { columns: ["Predicted probability", `Actual: ${inspection.positiveClass}`, "Actual: other"],
        rows: inspection.probabilityHistogram.map((b) => [b.label, b.positive, b.negative]) };
    }
    return { columns: ["Predicted (%)", "Observed rate (%)"],
      rows: (model.report.calibration?.bins ?? []).map((b) => [percent(b.predicted), percent(b.observed)]) };
  }
  const { classes, matrix } = inspection.confusion;
  return { columns: ["Class", "Correct on test part (%)", "Test rows"],
    rows: matrix.map((row, idx) => {
      const total = row.reduce((a, b) => a + b, 0);
      return [classes[idx], total ? +((row[idx] / total) * 100).toFixed(1) : 0, total];
    }) };
}

function DataTableView({ table, label }: { table: DataTable; label: string }) {
  return (
    <div className="table-scroll" role="region" aria-label={label} tabIndex={0}>
      <table>
        <thead><tr>{table.columns.map((c, i) => <th key={c} className={i ? "number" : undefined}>{c}</th>)}</tr></thead>
        <tbody>{table.rows.map((row, r) => (
          <tr key={r}>{row.map((v, i) => <td key={i} className={i ? "number" : undefined}>{typeof v === "number" ? figure(v) : v ?? "—"}</td>)}</tr>
        ))}</tbody>
      </table>
    </div>
  );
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


type LegendItem = { label: string; color: string; kind: "line" | "bar" | "band" | "reference" | "point" };
type View = { config: ChartConfiguration; legend: LegendItem[]; unit: string };
type Axes = {
  x?: string; y?: string; yMin?: number; yMax?: number; percent?: boolean; maxTicks?: number; rotate?: number;
  linearX?: boolean; title?: (index: number) => string;
};

// The base options of theme.ts with this chart's axes.
function options(p: Ink, a: Axes): ChartOptions {
  const base = baseOptions(p, { x: a.x, y: a.y });
  const scales = base.scales as Record<"x" | "y", Record<string, unknown> & { ticks: Record<string, unknown> }>;
  const x = { ...scales.x, ...(a.linearX ? { type: "linear", grid: { color: p.grid, tickColor: p.axis } } : {}),
    ticks: { ...scales.x.ticks, ...(a.maxTicks ? { maxTicksLimit: a.maxTicks } : {}), ...(a.rotate ? { maxRotation: a.rotate } : {}) } };
  const y = { ...scales.y, ...(a.yMin !== undefined ? { min: a.yMin } : {}), ...(a.yMax !== undefined ? { max: a.yMax } : {}),
    ticks: { ...scales.y.ticks, ...(a.percent ? { callback: (v: number | string) => `${v}%` } : {}) } };
  const tooltip = { ...base.plugins?.tooltip,
    ...(a.title ? { callbacks: { title: (items: { dataIndex: number }[]) => a.title!(items[0]?.dataIndex ?? 0) } } : {}) };
  return { ...base, scales: { x, y }, plugins: { ...base.plugins, tooltip } } as ChartOptions;
}

// A line of one series: its colour in the fixed order, 2px, points only for fewer than a dozen values.
function line(label: string, data: (number | null)[], color: string): ChartDataset<"line"> {
  return { type: "line", label, data, borderColor: color, backgroundColor: color, borderWidth: 2,
    pointRadius: pointRadius(data.length), pointHoverRadius: 4, tension: 0 };
}

// A reference line, such as a perfect match: the axis colour, dashed, never a series colour.
function reference(label: string, data: (number | { x: number; y: number })[], p: Ink): ChartDataset<"line"> {
  return { type: "line", label, data, borderColor: p.axis, backgroundColor: p.axis, borderDash: [5, 5],
    borderWidth: 1.5, pointRadius: 0, pointHoverRadius: 0 };
}

function bars(label: string, data: number[], color: string): ChartDataset<"bar"> {
  return { type: "bar", label, data, backgroundColor: color, hoverBackgroundColor: color, ...BAR };
}

function inspectionView(model: ModelDetail, inspection: ModelInspection, tab: TabKey, p: Ink): View {
  if (inspection.kind === "regression") {
    const points = inspection.series;
    if (tab === "main") {
      // The range band is the predicted series' colour at 15%.
      const predicted = seriesColor(0, p), realized = seriesColor(1, p), baseline = seriesColor(2, p);
      const name = `${model.candidate ?? "Model"} predicted`;
      return {
        unit: inspection.yLabel,
        legend: [
          { label: name, color: predicted, kind: "line" },
          { label: "Realized", color: realized, kind: "line" },
          { label: "Always guessing", color: baseline, kind: "line" },
          { label: inspection.bandLabel, color: band(predicted), kind: "band" },
        ],
        config: {
          type: "line",
          data: {
            labels: points.map((pt) => formatAxisLabel(pt.x, inspection.isTime)),
            datasets: [
              { label: "", data: points.map((pt) => pt.low), borderWidth: 0, pointRadius: 0, pointHoverRadius: 0, fill: false },
              { label: inspection.bandLabel, data: points.map((pt) => pt.high), borderWidth: 0, pointRadius: 0, pointHoverRadius: 0,
                fill: "-1", backgroundColor: band(predicted) },
              line(name, points.map((pt) => pt.predicted), predicted),
              line("Realized", points.map((pt) => pt.actual), realized),
              { ...line("Always guessing", points.map((pt) => pt.baseline), baseline), borderWidth: 1.5 },
            ],
          },
          options: options(p, { x: inspection.xLabel, y: inspection.yLabel, maxTicks: 8,
            title: (i) => (points[i] ? formatTooltipLabel(points[i].x, inspection.isTime) : "") }),
        },
      };
    }
    if (tab === "secondary") {
      const vals = points.flatMap((pt) => [pt.actual, pt.predicted]);
      const lo = vals.length ? Math.min(...vals) : 0;
      const hi = vals.length ? Math.max(...vals) : 1;
      const color = seriesColor(0, p);
      const scatter = options(p, { x: `Realized ${inspection.yLabel}`, y: `Predicted ${inspection.yLabel}`, linearX: true });
      return {
        unit: inspection.yLabel,
        legend: [
          { label: "A test row", color, kind: "point" },
          { label: "Perfect match", color: p.axis, kind: "reference" },
        ],
        config: {
          type: "scatter",
          data: {
            datasets: [
              { type: "scatter", label: "A test row", data: points.map((pt) => ({ x: pt.actual, y: pt.predicted })),
                backgroundColor: color, borderColor: color, pointRadius: 3, pointHoverRadius: 4 },
              reference("Perfect match", [{ x: lo, y: lo }, { x: hi, y: hi }], p),
            ],
          },
          options: { ...scatter, interaction: { mode: "nearest", intersect: true } },
        },
      };
    }
    const hist = inspection.residualHistogram;
    return {
      unit: "Test rows",
      legend: [],
      config: {
        type: "bar",
        data: {
          labels: hist.map((b) => `${figure(b.from, 2)} to ${figure(b.to, 2)}`),
          datasets: [bars("Test rows", hist.map((b) => b.count), seriesColor(0, p))],
        },
        options: options(p, { x: "Residual (realized − predicted)", y: "Test rows", rotate: 35 }),
      },
    };
  }

  if (inspection.kind === "binary") {
    const showTime = tab === "main" && inspection.timeSeries.length > 1;
    const showProb = (tab === "main" && inspection.timeSeries.length <= 1) || tab === "secondary";
    if (showTime) {
      const ts = inspection.timeSeries;
      const predicted = seriesColor(0, p), realized = seriesColor(1, p);
      const actual = `Realized ${inspection.positiveClass} rate`;
      return {
        unit: "Rate (%)",
        legend: [{ label: "Predicted probability", color: predicted, kind: "line" }, { label: actual, color: realized, kind: "line" }],
        config: {
          type: "line",
          data: {
            labels: ts.map((pt) => formatAxisLabel(pt.x, true)),
            datasets: [
              line("Predicted probability", ts.map((pt) => percent(pt.predictedRate)), predicted),
              line(actual, ts.map((pt) => percent(pt.actualRate)), realized),
            ],
          },
          options: options(p, { y: "Rate (%)", percent: true, maxTicks: 8 }),
        },
      };
    }
    if (showProb) {
      const bins = inspection.probabilityHistogram;
      const positive = seriesColor(0, p), negative = seriesColor(1, p);
      return {
        unit: "Test rows",
        legend: [
          { label: `Actual: ${inspection.positiveClass}`, color: positive, kind: "bar" },
          { label: "Actual: other", color: negative, kind: "bar" },
        ],
        config: {
          type: "bar",
          data: {
            labels: bins.map((b) => b.label),
            datasets: [
              bars(`Actual: ${inspection.positiveClass}`, bins.map((b) => b.positive), positive),
              bars("Actual: other", bins.map((b) => b.negative), negative),
            ],
          },
          options: options(p, { x: "Predicted probability", y: "Test rows" }),
        },
      };
    }
    const cal = model.report.calibration?.bins ?? [];
    const observed = seriesColor(0, p);
    return {
      unit: "Observed rate (%)",
      legend: [
        { label: "Observed rate", color: observed, kind: "line" },
        { label: "Perfect calibration", color: p.axis, kind: "reference" },
      ],
      config: {
        type: "line",
        data: {
          labels: cal.map((b) => `${Math.round(b.predicted * 100)}%`),
          datasets: [
            line("Observed rate", cal.map((b) => percent(b.observed)), observed),
            reference("Perfect calibration", cal.map((b) => percent(b.predicted)), p),
          ],
        },
        options: options(p, { x: "Predicted", y: "Observed (%)", yMin: 0, yMax: 100, percent: true }),
      },
    };
  }

  const { classes, matrix } = inspection.confusion;
  const totals = matrix.map((row) => row.reduce((a, b) => a + b, 0));
  const correct = matrix.map((row, idx) => (totals[idx] ? percent(row[idx] / totals[idx]) : 0));
  // One series: blue, whatever the class; the axis names the classes.
  return {
    unit: "Correct on the test part (%)",
    legend: [],
    config: {
      type: "bar",
      data: { labels: classes, datasets: [bars("Correct on test part (%)", correct, seriesColor(0, p))] },
      options: options(p, { y: "Correct (%)", yMin: 0, yMax: 100, percent: true }),
    },
  };
}

function Legend({ items }: { items: LegendItem[] }) {
  // A legend from two series; one series is named by the title.
  if (items.length < 2) return null;
  return (
    <div className="chart-legend">
      {items.map((item) => (
        <span key={item.label}>
          <i className={`swatch ${item.kind}`} style={{ [item.kind === "reference" ? "borderColor" : "background"]: item.color }}
            aria-hidden="true" />
          {item.label}
        </span>
      ))}
    </div>
  );
}

export function ModelInspectionChart({ model }: { model: ModelDetail }) {
  const inspection: ModelInspection | undefined = model.report.inspection;
  const themeVersion = useThemeVersion();
  const [tab, setTab] = useState<TabKey>("main");
  const [showData, setShowData] = useState(false);

  const tabs = useMemo(() => {
    if (!inspection) return [];
    if (inspection.kind === "regression") {
      return [
        { key: "main" as TabKey, label: inspection.isTime ? "Forecast and actuals" : "Predicted and actuals" },
        { key: "secondary" as TabKey, label: "Actual against predicted" },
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
    return [{ key: "main" as TabKey, label: "Correct per class" }];
  }, [inspection, model.report.calibration]);

  // Read the tokens again when the theme changes, so the chart follows the switch.
  const view = useMemo(() => (inspection ? inspectionView(model, inspection, tab, ink()) : null), [inspection, model, tab, themeVersion]);

  if (!inspection || !view) return null;
  const title = tabs.find((item) => item.key === tab)?.label ?? "Chart";
  const table = dataTable(model, inspection, tab);
  const rows = figure(inspection.totalPoints);
  // The canvas names its view and its series; the numbers are in the table under "Show the data".
  const names = (view.config.data.datasets as { label?: string }[]).map((d) => d.label).filter(Boolean).join(", ");
  const description = `${title} for ${model.name}, on ${rows} test rows: ${names}. "Show the data" lists the numbers as a table.`;

  return (
    <section className="chart-card chart-panel" aria-label="Visual inspection">
      <div className="chart-head">
        <div>
          <h3 className="chart-title">{title}</h3>
          <p className="chart-subtitle">{view.unit} · the test part of {model.name}, {rows} rows the model never saw</p>
        </div>
        {tabs.length > 1 && (
          <div className="segmented" role="group" aria-label="Chart views">
            {tabs.map((item) => (
              <button key={item.key} type="button" aria-pressed={tab === item.key} onClick={() => setTab(item.key)}>
                {item.label}
              </button>
            ))}
          </div>
        )}
      </div>
      <Legend items={view.legend} />
      <ChartCanvas config={view.config} label={description} />
      <div className="chart-foot">
        <button type="button" className="button ghost small" aria-expanded={showData} onClick={() => setShowData(!showData)}>
          {showData ? "Hide the data" : "Show the data"}
        </button>
      </div>
      {showData && <DataTableView table={table} label={`${title}: the data`} />}
      {/* The line and the scatter draw a sample of the test rows; only the line has the band. The residuals count all. */}
      {inspection.kind === "regression" && tab !== "tertiary" && (
        <p className="hint">
          Showing {figure(inspection.series.length)} of {rows} test rows{tab === "main" && <>
            {" "}in {inspection.isTime ? "time order" : "test order"}. The shaded band is the {inspection.bandLabel}</>}.
        </p>
      )}
    </section>
  );
}
