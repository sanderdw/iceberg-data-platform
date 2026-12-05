import {
  BarController,
  BarElement,
  CategoryScale,
  Chart,
  type ChartConfiguration,
  Filler,
  LinearScale,
  LineController,
  LineElement,
  PointElement,
  ScatterController,
  Tooltip,
} from "chart.js";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Result } from "../api";
import { columnIndex, formatLabel, formatValue, useResult } from "../results";
import { alpha, baseOptions, MAX_SERIES, palette, seriesColor, type Theme, useTheme } from "../theme";
import { Frame, Problem, sentence } from "./Frame";
import { ResultTable } from "./ResultTable";

Chart.register(BarController, BarElement, LineController, LineElement, PointElement, ScatterController, CategoryScale, LinearScale, Tooltip, Filler);

export type ChartKind = "bar" | "line" | "area" | "scatter";
export type ChartProps = {
  resultId: string; kind: ChartKind; x: string; y: string[]; series?: string; title?: string; horizontal?: boolean; stacked?: boolean;
};
export type LegendEntry = { label: string; color: string };
export type BuiltChart = {
  config?: ChartConfiguration; problem?: string; note?: string; height?: number; legend?: LegendEntry[];
};

const OTHER = "Other";
// Points only for fewer than a dozen values; otherwise on hover.
const FEW_POINTS = 12;

// Build the Chart.js configuration from a result and the columns the agent named.
export function chartConfig(result: Result, props: ChartProps, theme: Theme = "dark"): BuiltChart {
  const xi = columnIndex(result, props.x);
  const yi = props.y.map((name) => columnIndex(result, name));
  const si = props.series ? columnIndex(result, props.series) : -1;
  const missing = [props.x, ...props.y, props.series].filter((name): name is string => !!name && columnIndex(result, name) < 0);
  if (missing.length) return { problem: `This result has no column ${missing.join(", ")}.` };
  if (yi.some((i) => result.rows.some((r) => r[i] !== null && typeof r[i] !== "number"))) {
    return { problem: "A chart's values must be numbers; use show_table for this result." };
  }
  const xColumn = result.columns[xi];
  const options = baseOptions(theme);
  const numeric = (v: unknown) => (typeof v === "number" ? v : null);
  let note: string | undefined;
  type Line = { label: string; values: (number | null)[]; other?: boolean };
  let labels: string[];
  let lines: Line[];
  if (props.kind === "scatter") {
    if (result.rows.some((r) => r[xi] !== null && typeof r[xi] !== "number")) return { problem: "A scatter chart needs a numeric x column." };
    // A row without both coordinates is not a point; plotting it at 0 would invent data.
    const data = result.rows.flatMap((r) => { const x = numeric(r[xi]), y = numeric(r[yi[0]]); return x === null || y === null ? [] : [{ x, y }]; });
    const color = seriesColor(0, theme);
    return {
      config: {
        type: "scatter",
        data: { datasets: [{ label: result.columns[yi[0]].label, data, backgroundColor: alpha(color, 0.8), pointRadius: 3, pointHoverRadius: 5 }] },
        options: { ...options, scales: { ...options.scales, x: { ...options.scales!.x, type: "linear" } } } as ChartConfiguration["options"],
      },
    };
  }
  if (si >= 0) {
    labels = [...new Set(result.rows.map((r) => formatLabel(r[xi], xColumn.grain)))];
    const totals = new Map<string, number>();
    for (const r of result.rows) totals.set(formatValue(r[si]), (totals.get(formatValue(r[si])) ?? 0) + (numeric(r[yi[0]]) ?? 0));
    const keys = [...totals.entries()].sort((a, b) => b[1] - a[1]).map(([k]) => k);
    // Per series value, per label; null where the result has no number.
    const cells = new Map<string, Map<string, number | null>>();
    for (const r of result.rows) {
      const key = formatValue(r[si]);
      if (!cells.has(key)) cells.set(key, new Map());
      cells.get(key)!.set(formatLabel(r[xi], xColumn.grain), numeric(r[yi[0]]));
    }
    const values = (wanted: (key: string) => boolean) => labels.map((label) => {
      const found = [...cells.entries()].filter(([key]) => wanted(key)).map(([, byLabel]) => byLabel.get(label) ?? null)
        .filter((v): v is number => v !== null);
      return found.length ? found.reduce((a, b) => a + b, 0) : null;
    });
    if (keys.length > MAX_SERIES && result.columns[yi[0]].additive) {
      // At most six series: the five largest, then the rest added up as Other, in grey.
      const shown = keys.slice(0, MAX_SERIES - 1);
      lines = [...shown.map((key) => ({ label: key, values: values((k) => k === key) })),
        { label: OTHER, values: values((k) => !shown.includes(k)), other: true }];
      note = `${OTHER} adds up the ${keys.length - shown.length} smallest of ${keys.length} ${result.columns[si].label} values.`;
    } else {
      // A metric that does not add up, such as an average, cannot be grouped: the six largest only.
      if (keys.length > MAX_SERIES) note = `Showing the ${MAX_SERIES} largest of ${keys.length} ${result.columns[si].label} values.`;
      lines = keys.slice(0, MAX_SERIES).map((key) => ({ label: key, values: values((k) => k === key) }));
    }
  } else {
    labels = result.rows.map((r) => formatLabel(r[xi], xColumn.grain));
    lines = yi.map((i) => ({ label: result.columns[i].label, values: result.rows.map((r) => numeric(r[i])) }));
  }
  const type = props.kind === "bar" ? "bar" : "line";
  // Stacked bars add values up, so only metrics that add up (a SUM or COUNT) stack; averages never do.
  const unstackable = yi.map((i) => result.columns[i]).filter((c) => !c.additive);
  const stacked = type === "bar" && !!props.stacked && lines.length > 1 && unstackable.length === 0;
  if (type === "bar" && props.stacked && unstackable.length) {
    note = [note, `Bars side by side: ${unstackable.map((c) => c.label).join(", ")} does not add up across groups.`].filter(Boolean).join(" ");
  }
  const horizontal = type === "bar" && !!props.horizontal;
  const surface = palette(theme).surface;
  // One series is blue: the axis already names the categories, so bars are never coloured by category.
  const colors = lines.map((line, index) => seriesColor(index, theme, line.other));
  const datasets = lines.map((line, index) => {
    const color = colors[index];
    if (type === "bar") {
      // 4px corners at the bar's end (the top of a stack); a 2px gap, in the card's colour, between bars of a group.
      const end = horizontal ? { topRight: 4, bottomRight: 4 } : { topLeft: 4, topRight: 4 };
      const rounded = !stacked || index === lines.length - 1;
      const gap = lines.length > 1 && !stacked ? 1 : 0;
      return {
        label: line.label, data: line.values, backgroundColor: color, maxBarThickness: 48, borderSkipped: "start",
        borderRadius: rounded ? end : 0, borderColor: surface,
        borderWidth: horizontal ? { top: gap, bottom: gap } : { left: gap, right: gap },
      };
    }
    return {
      label: line.label, data: line.values, borderColor: color, borderWidth: 2, spanGaps: true, tension: 0,
      pointRadius: labels.length < FEW_POINTS ? 3 : 0, pointHoverRadius: 4, pointBackgroundColor: color, pointBorderWidth: 0,
      fill: props.kind === "area" ? "origin" : false, backgroundColor: alpha(color, 0.15),
    };
  });
  const category = { ...options.scales!.x, stacked };
  const value = { ...options.scales!.y, stacked };
  options.scales = { x: category, y: value };
  let height: number | undefined;
  if (horizontal) {
    // Categories run down the side, so long names stay readable; the value axis and its grid move to the bottom.
    options.indexAxis = "y";
    options.interaction = { ...options.interaction, axis: "y" };
    options.scales = { x: value, y: category };
    height = Math.max(300, labels.length * (stacked ? 1 : lines.length) * 24 + 64);
  }
  // A legend from two series.
  const legend = lines.length > 1 ? lines.map((line, i) => ({ label: line.label, color: colors[i] })) : undefined;
  return { config: { type, data: { labels, datasets }, options } as ChartConfiguration, note, height, legend };
}

export function ResultChart(props: Partial<ChartProps>) {
  // While the agent is still streaming the tool call, its arguments arrive in pieces.
  if (!props.resultId || !props.kind || !props.x || !Array.isArray(props.y) || !props.y.length) return <Frame what="chart" title={props.title} status="loading" />;
  return <LoadedChart {...(props as ChartProps)} />;
}

function LoadedChart(props: ChartProps) {
  const { result, error } = useResult(props.resultId);
  const canvas = useRef<HTMLCanvasElement>(null);
  const [showData, setShowData] = useState(false);
  // Drawn again when the theme switches, with that theme's tokens.
  const [theme] = useTheme();
  const built = useMemo(() => (result ? chartConfig(result, props, theme) : undefined), [result, props.kind, props.x, props.y.join(), props.series, props.horizontal, props.stacked, theme]);

  useEffect(() => {
    if (!built?.config || !canvas.current) return;
    let chart: Chart | undefined;
    let live = true;
    // Canvas text uses the fonts at draw time: wait until Space Grotesk is loaded.
    document.fonts.ready.then(() => {
      if (live && canvas.current) chart = new Chart(canvas.current, built.config!);
    });
    return () => {
      live = false;
      chart?.destroy();
    };
  }, [built]);

  if (error) return <Problem text={error} />;
  if (!result || !built) return <Frame what="chart" title={props.title} status="loading" />;
  if (built.problem) return <Problem text={built.problem} />;
  const label = (name: string) => result.columns[columnIndex(result, name)]?.label ?? name;
  const measured = `${props.y.map(label).join(", ")} by ${label(props.x)}${props.series ? ` and ${label(props.series)}` : ""}`;
  const units = [...new Set(props.y.map((name) => result.columns[columnIndex(result, name)]?.unit).filter(Boolean))];
  const summary = `${props.title ?? "Chart"}: ${measured}, ${result.rowCount} ${result.rowCount === 1 ? "row" : "rows"}.`;
  return (
    <Frame what="chart" title={props.title ?? sentence(measured)} subtitle={[units.join(", "), result.modelName].filter(Boolean).join(" · ")}
      result={result} note={built.note}
      actions={<button type="button" className="text-button" aria-expanded={showData} onClick={() => setShowData(!showData)}>
        {showData ? "Hide the data" : "Show the data"}</button>}>
      {built.legend && (
        <div className="chart-legend">
          {built.legend.map((entry) => (
            <span key={entry.label}><i className={`swatch${props.kind === "bar" ? "" : " line"}`} style={{ background: entry.color }} aria-hidden="true" />{entry.label}</span>
          ))}
        </div>
      )}
      <div className="chart-box" style={built.height ? { height: built.height } : undefined}>
        <canvas ref={canvas} role="img" aria-label={summary} />
      </div>
      {showData && <ResultTable resultId={props.resultId} embedded />}
    </Frame>
  );
}
