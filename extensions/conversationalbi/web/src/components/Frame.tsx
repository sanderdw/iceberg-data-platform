import type { ReactNode } from "react";
import type { Result } from "../api";
import { formatAsOf } from "../results";
import { Notice } from "./Notice";

// The card every generative component renders in (.chart-card): a title, its unit and source in grey, the body, and
// where the numbers come from.
export function Frame(props: {
  what: "chart" | "table" | "KPI";
  title?: string;
  subtitle?: string;
  status?: "loading";
  result?: Result;
  note?: string;
  actions?: ReactNode;
  children?: ReactNode;
}) {
  // The model name is an identifier, such as grid_capacity: shown as written.
  const subtitle = props.subtitle ?? props.result?.modelName ?? "";
  return (
    <section className="chart-card result-card" aria-busy={props.status === "loading"}>
      {(props.title || subtitle || props.actions) && (
        <header className="result-head">
          <div className="result-heading">
            {props.title && <h3 className="chart-title">{props.title}</h3>}
            {subtitle && <p className="chart-subtitle">{subtitle}</p>}
          </div>
          {props.actions && <div className="result-actions">{props.actions}</div>}
        </header>
      )}
      {props.status === "loading" ? <p className="loading">Loading the {props.what}…</p> : props.children}
      {props.result && <Provenance result={props.result} note={props.note} />}
    </section>
  );
}

export const sentence = (text: string) => text.charAt(0).toUpperCase() + text.slice(1);
const rows = (n: number) => `${n} ${n === 1 ? "row" : "rows"}`;

export function Provenance({ result, note }: { result: Result; note?: string }) {
  const asOf = formatAsOf(result.dataAsOf);
  return (
    <footer className="provenance">
      <span>
        {result.metrics.map((m, i) => (
          <span key={m.name}>{i > 0 && ", "}<span className="mono">{m.name}</span>{m.unit ? ` in ${m.unit}` : ""}</span>
        ))}
      </span>
      <span>{rows(result.rowCount)}{result.truncated ? ", truncated" : ""}{result.shared ? " · Shared model" : ""}</span>
      {asOf && <span>Data as of {asOf}</span>}
      {note && <span>{note}</span>}
    </footer>
  );
}

export function Problem({ text }: { text: string }) {
  return (
    <Notice error title="Can't show this">{text}</Notice>
  );
}
