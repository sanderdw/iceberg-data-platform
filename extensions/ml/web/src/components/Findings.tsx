import { useEffect, useState } from "react";
import { figure, glossary, metricName, share, type Finding } from "../api";
import { useFinding, useFindings } from "../registry";

// Human-readable titles for every finding code so evidence cards read like a briefing, not a log dump.
const TITLES: Record<string, string> = {
  TABLE_SUMMARY: "Table summary",
  TARGET_SUMMARY: "Target spread",
  RELATIONS: "Top predictors",
  IDENTIFIER: "Identifier column",
  CONSTANT_COLUMN: "Constant column",
  MOSTLY_MISSING: "Mostly missing",
  FREE_TEXT: "Free text column",
  HIGH_CARDINALITY: "Many categories",
  LEAKAGE_SUSPECT: "Leakage suspect",
  STRONG_PREDICTOR: "Strong predictor",
  KNOWN_AFTER_PREDICTION_TIME: "Known only afterwards",
  TIME_COLUMN: "Time order",
  CLASS_IMBALANCE: "Rare class",
  FEW_ROWS: "Few rows",
  DUPLICATE_ROWS: "Duplicate rows",
  REPEATED_ENTITY: "Repeated entity",
  TARGET_MISSING: "Missing targets",
  TARGET_UNUSABLE: "Unusable target",
  SAMPLED: "Sampled rows",
  TIME_SPLIT_CHOSEN: "Time split",
  GROUP_SPLIT_CHOSEN: "Group split",
  RANDOM_SPLIT_CHOSEN: "Random split",
  METRIC_CHOSEN: "Evaluation metric",
  COLUMN_LEFT_OUT: "Columns left out",
  MODEL_CHOSEN: "Model chosen",
  OVERFIT: "Overfitting",
  SEARCH_BUDGET_REACHED: "Search budget reached",
  TEST_RESULTS: "Test results",
  BEATS_BASELINE: "Beats baseline",
  NOT_BETTER_THAN_BASELINE: "Not better than guessing",
  WEAK_MODEL: "Weak model",
  TOO_GOOD_TO_BE_TRUE: "Too good to be true",
  BEATS_CURRENT_PRACTICE: "Better than what you do today",
  NOT_BETTER_THAN_CURRENT_PRACTICE: "Not better than what you do today",
  POORLY_CALIBRATED: "Poor calibration",
  WEAK_SEGMENT: "Weak segment",
  ONE_FEATURE_DOMINATES: "One feature dominates",
  MORE_ROWS_WOULD_HELP: "More rows would help",
  THRESHOLD_SUGGESTED: "Suggested cut-off",
  COLUMN_MISSING: "Missing column",
  UNSEEN_CATEGORY: "Unseen categories",
  DISTRIBUTION_SHIFTED: "Distribution shifted",
};

// Friendly labels for cleared checks inside TABLE_SUMMARY / TEST_RESULTS `clear` arrays.
const CLEAR_LABELS: Record<string, string> = {
  LEAKAGE_SUSPECT: "No leakage",
  STRONG_PREDICTOR: "No suspicious predictor",
  IDENTIFIER: "No identifiers",
  CONSTANT_COLUMN: "No constants",
  MOSTLY_MISSING: "No empty columns",
  FREE_TEXT: "No free text",
  HIGH_CARDINALITY: "Clean categories",
  DUPLICATE_ROWS: "No duplicates",
  REPEATED_ENTITY: "No repeated entities",
  FEW_ROWS: "Enough rows",
  TARGET_MISSING: "No missing targets",
  OVERFIT: "No overfitting",
  TOO_GOOD_TO_BE_TRUE: "Realistic score",
  WEAK_MODEL: "Clear signal",
  NOT_BETTER_THAN_BASELINE: "Beats baseline",
  ONE_FEATURE_DOMINATES: "Balanced inputs",
  WEAK_SEGMENT: "Even across segments",
  MORE_ROWS_WOULD_HELP: "Curve converged",
  POORLY_CALIBRATED: "Well calibrated",
  NOT_BETTER_THAN_CURRENT_PRACTICE: "Beats what you do today",
};

const LABELS: Record<string, string> = {
  value: "value", measure: "measure", missingShare: "missing", uniqueShare: "unique", distinct: "distinct values",
  minorityShare: "rare class", laterShare: "after prediction time", share: "share",
  test: "test score", baseline: "baseline", skill: "skill", threshold: "cut-off", rows: "rows",
  trainRows: "training rows", testRows: "test rows", metric: "metric", chosen: "chosen", rowsUsed: "rows used",
  rowsProfiled: "profiled", spanDays: "span (days)",
};

function shown(value: unknown): string {
  if (typeof value === "number") return Number.isInteger(value) ? value.toLocaleString("en")
    : value.toLocaleString("en", { maximumFractionDigits: 4 });
  if (typeof value === "string" || typeof value === "boolean") return String(value);
  return JSON.stringify(value);
}

function shortDate(raw: unknown): string {
  if (typeof raw !== "string") return "";
  const d = new Date(raw);
  if (Number.isNaN(d.getTime())) return raw.slice(0, 10);
  return d.toLocaleDateString("en", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
}

function num(value: unknown): number | undefined {
  return typeof value === "number" && Number.isFinite(value) ? value : undefined;
}

export function findingTitle(finding: Finding): string {
  return codeTitle(finding.code);
}

// A finding code in words, such as "Strong predictor" for STRONG_PREDICTOR.
export function codeTitle(code: string): string {
  const title = TITLES[code] ?? code.replace(/_/g, " ").toLowerCase();
  return title.charAt(0).toUpperCase() + title.slice(1);
}

// A finding's name for the person, such as "Strong predictor · Usage_kWh": never its id.
export function findingLabel(finding: Finding): string {
  return `${findingTitle(finding)}${finding.column ? " · " + finding.column : ""}`;
}

// Short headline value rendered right on collapsed smart citation chips.
export function findingSummaryValue(finding: Finding): string | undefined {
  const ev = finding.evidence ?? {};
  switch (finding.code) {
    case "TABLE_SUMMARY": {
      const r = num(ev.rows), c = num(ev.columns);
      return r !== undefined && c !== undefined ? `${figure(r, 0)} × ${c}` : undefined;
    }
    case "TIME_COLUMN": {
      const days = num(ev.spanDays);
      return days !== undefined ? `${Math.round(days)}d` : undefined;
    }
    case "TIME_SPLIT_CHOSEN":
    case "GROUP_SPLIT_CHOSEN":
    case "RANDOM_SPLIT_CHOSEN": {
      const tr = num(ev.trainShare), te = num(ev.testShare);
      return tr !== undefined && te !== undefined ? `${Math.round(tr * 100)}/${Math.round(te * 100)}` : undefined;
    }
    case "TARGET_SUMMARY": {
      const lo = num(ev.min), hi = num(ev.max);
      if (lo !== undefined && hi !== undefined) return `${figure(lo, 2)}..${figure(hi, 2)}`;
      const cls = ev.classes as Record<string, { share: number }> | undefined;
      if (cls) return `${Object.keys(cls).length} answers`;
      return undefined;
    }
    case "RELATIONS": {
      const cols = ev.columns as Record<string, number> | undefined;
      const top = cols ? Object.values(cols)[0] : undefined;
      const m = metricName(ev.measure);
      return top !== undefined ? `${figure(top, 2)} ${m}`.trim() : undefined;
    }
    case "LEAKAGE_SUSPECT":
    case "STRONG_PREDICTOR": {
      const v = num(ev.value);
      const m = metricName(ev.measure);
      return v !== undefined ? `${figure(v, 3)} ${m}`.trim() : undefined;
    }
    case "BEATS_BASELINE":
    case "WEAK_MODEL":
    case "NOT_BETTER_THAN_BASELINE":
    case "TOO_GOOD_TO_BE_TRUE":
    case "TEST_RESULTS": {
      const s = num(ev.skill);
      return s !== undefined ? `skill ${figure(s, 2)}` : undefined;
    }
    case "BEATS_CURRENT_PRACTICE":
    case "NOT_BETTER_THAN_CURRENT_PRACTICE": {
      const mine = num(ev.model), today = num(ev.currentPractice);
      return mine !== undefined && today !== undefined ? `${figure(mine, 2)} vs ${figure(today, 2)}` : undefined;
    }
    case "MODEL_CHOSEN":
      return typeof ev.chosen === "string" ? ev.chosen : undefined;
    case "METRIC_CHOSEN":
      return typeof ev.metric === "string" ? metricName(ev.metric) : undefined;
    case "THRESHOLD_SUGGESTED": {
      const th = num(ev.threshold);
      return th !== undefined ? figure(th, 2) : undefined;
    }
    case "MOSTLY_MISSING":
    case "CLASS_IMBALANCE":
    case "ONE_FEATURE_DOMINATES":
    case "KNOWN_AFTER_PREDICTION_TIME":
    case "UNSEEN_CATEGORY": {
      const s = num(ev.share ?? ev.missingShare ?? ev.minorityShare ?? ev.laterShare);
      return s !== undefined ? share(s) : undefined;
    }
    default:
      return undefined;
  }
}

export function evidenceLines(finding: Finding): [string, string][] {
  return Object.entries(finding.evidence ?? {})
    .filter(([, v]) => v !== null && (typeof v !== "object" || (Array.isArray(v) ? v.length < 6 : Object.keys(v as object).length < 6)))
    .slice(0, 8).map(([k, v]) => [LABELS[k] ?? k, shown(v)]);
}

export function useMeaning(code?: string) {
  const [meaning, setMeaning] = useState<string>();
  useEffect(() => {
    if (!code) return;
    let live = true;
    glossary().then((g) => live && setMeaning(g.findings.find((f) => f.code === code)?.meaning), () => undefined);
    return () => { live = false; };
  }, [code]);
  return meaning;
}

// The status colour of a finding's dot and words: what needs a look is amber and good news green; the rest is grey,
// as there is no info colour. Never red: a finding is not an error.
const DOT: Record<ReturnType<typeof dotTone>, string> = { bad: "warning", warn: "", ok: "success", info: "" };

function dotTone(finding: Finding): "ok" | "warn" | "bad" | "info" {
  if (finding.severity === "high") return "bad";
  if (finding.severity === "medium") return "warn";
  if (["BEATS_BASELINE", "TABLE_SUMMARY", "TEST_RESULTS", "MODEL_CHOSEN"].includes(finding.code)) return "ok";
  return "info";
}

function ClearPills({ codes }: { codes?: unknown }) {
  if (!Array.isArray(codes) || codes.length === 0) return null;
  const shownCodes = codes.filter((c): c is string => typeof c === "string").slice(0, 8);
  return (
    <div className="bento-checks">
      {shownCodes.map((code) => (
        <span key={code} className="check-pill">
          <span aria-hidden="true">✓</span> {CLEAR_LABELS[code] ?? code.replace(/_/g, " ").toLowerCase()}
        </span>
      ))}
    </div>
  );
}

// Tailored visual micro-widget per finding type, grounded strictly in `finding.evidence`. Without one of its own, a
// finding shows its evidence as key/value pairs, unless `plain` is false (the card then has "Show the numbers").
function FindingVisual({ finding, plain = true }: { finding: Finding; plain?: boolean }) {
  const ev = finding.evidence ?? {};

  if (finding.code === "TABLE_SUMMARY") {
    const rows = num(ev.rows);
    const cols = num(ev.columns);
    const profiled = num(ev.rowsProfiled);
    const pct = rows && profiled ? Math.min(100, Math.round((profiled / rows) * 100)) : 100;
    return (
      <div className="fv-stack">
        <div className="fv-kpis">
          <div className="fv-kpi"><span className="fv-num">{figure(rows, 0)}</span><span className="fv-lbl">Rows</span></div>
          <div className="fv-kpi"><span className="fv-num">{figure(cols, 0)}</span><span className="fv-lbl">Columns</span></div>
          <div className="fv-kpi"><span className="fv-num">{pct}%</span><span className="fv-lbl">Profiled</span></div>
        </div>
        <ClearPills codes={ev.clear} />
      </div>
    );
  }

  if (finding.code === "TIME_COLUMN" || finding.code === "TIME_SPLIT_CHOSEN") {
    const trainShare = num(ev.trainShare) ?? 0.8;
    const testShare = num(ev.testShare) ?? 0.2;
    const days = num(ev.spanDays);
    const from = shortDate(ev.from);
    const to = shortDate(ev.to);
    const testFrom = shortDate(ev.testFrom);
    return (
      <div className="fv-timeline">
        <div className="fv-row">
          <span>{from || (ev.trainRows ? `${figure(ev.trainRows, 0)} train rows` : "Earliest")}</span>
          <strong>{days !== undefined ? `${Math.round(days)} days` : testFrom ? `Test from ${testFrom}` : "Chronological"}</strong>
          <span>{to || (ev.testRows ? `${figure(ev.testRows, 0)} test rows` : "Latest")}</span>
        </div>
        <div className="fv-split-bar" aria-hidden="true">
          <div className="fv-split-train" style={{ width: `${Math.round(trainShare * 100)}%` }} />
          <div className="fv-split-test" style={{ width: `${Math.round(testShare * 100)}%` }} />
        </div>
        <div className="fv-legend">
          <span><i className="sw-train" />Train · {Math.round(trainShare * 100)}%</span>
          <span><i className="sw-test" />Test · {Math.round(testShare * 100)}%</span>
        </div>
      </div>
    );
  }

  if (finding.code === "TARGET_SUMMARY") {
    const classes = ev.classes as Record<string, { rows: number; share: number }> | undefined;
    if (classes && Object.keys(classes).length > 0) {
      const entries = Object.entries(classes);
      return (
        <div className="fv-stack">
          <div className="fv-split-bar" aria-hidden="true">
            {entries.map(([name, info], idx) => (
              <div key={name} className={`fv-seg-${Math.min(idx, 6)}`} style={{ width: `${Math.max(2, info.share * 100)}%` }} />
            ))}
          </div>
          <div className="fv-legend">
            {entries.map(([name, info], idx) => (
              <span key={name}><i className={`sw-${Math.min(idx, 6)}`} /><code>{name}</code> · {share(info.share)} ({figure(info.rows, 0)})</span>
            ))}
          </div>
        </div>
      );
    }
    const lo = num(ev.min), hi = num(ev.max), med = num(ev.median), mean = num(ev.mean);
    if (lo !== undefined && hi !== undefined && hi > lo) {
      const pos = (v: number) => `${Math.max(0, Math.min(100, ((v - lo) / (hi - lo)) * 100))}%`;
      const zeroIn = lo < 0 && hi > 0;
      const std = num(ev.std);
      const bandLo = mean !== undefined && std !== undefined ? Math.max(lo, mean - std) : lo;
      const bandHi = mean !== undefined && std !== undefined ? Math.min(hi, mean + std) : hi;
      return (
        <div className="fv-stack">
          <div className="fv-range-track" aria-hidden="true">
            {zeroIn && <div className="fv-zero" style={{ left: pos(0) }} />}
            {std !== undefined && (
              <div className="fv-band" style={{ left: pos(bandLo), width: `${Math.max(4, ((bandHi - bandLo) / (hi - lo)) * 100)}%` }} />
            )}
            {med !== undefined && <div className="fv-median" style={{ left: pos(med) }} title={`Median ${figure(med)}`} />}
            {mean !== undefined && <div className="fv-mean" style={{ left: pos(mean) }} title={`Mean ${figure(mean)}`} />}
          </div>
          <div className="fv-row">
            <span>Min <strong>{figure(lo, 2)}</strong></span>
            <span>
              {mean !== undefined && <><i className="fv-key sw-0" aria-hidden="true" />Mean <strong>{figure(mean, 2)}</strong></>}
              {mean !== undefined && med !== undefined && " · "}
              {med !== undefined && <><i className="fv-key sw-1" aria-hidden="true" />Median <strong>{figure(med, 2)}</strong></>}
            </span>
            <span>Max <strong>{figure(hi, 2)}</strong></span>
          </div>
        </div>
      );
    }
  }

  if (finding.code === "RELATIONS") {
    const cols = ev.columns as Record<string, number> | undefined;
    const measure = metricName(ev.measure, "score");
    if (cols && Object.keys(cols).length > 0) {
      const rows = Object.entries(cols).slice(0, 6);
      const maxVal = Math.max(1, ...rows.map(([, v]) => v));
      return (
        <div className="fv-bars">
          {rows.map(([name, val]) => (
            <div className="fv-bar-row" key={name}>
              <code title={name}>{name}</code>
              <div className="fv-bar-bg"><div className="fv-bar-fg" style={{ width: `${Math.max(3, Math.min(100, (val / maxVal) * 100))}%` }} /></div>
              <span className="fv-bar-num">{figure(val, 2)}</span>
            </div>
          ))}
          <span className="eyebrow">How well each column alone predicts the target ({measure})</span>
        </div>
      );
    }
  }

  if (finding.code === "LEAKAGE_SUSPECT" || finding.code === "STRONG_PREDICTOR" || finding.code === "ONE_FEATURE_DOMINATES") {
    const val = num(ev.value ?? ev.share);
    const measure = metricName(ev.measure, "share");
    if (val !== undefined) {
      // An AUC starts at 0.5 for guessing; R² and a share at 0.
      const auc = measure === "AUC" || measure === "ROC AUC";
      const from = auc ? 0.5 : 0;
      const pct = Math.max(2, Math.min(100, ((val - from) / (1 - from)) * 100));
      const danger = finding.code === "LEAKAGE_SUSPECT";
      const what = finding.code === "ONE_FEATURE_DOMINATES" ? "Its share of what the model relies on"
        : "How well this column alone predicts";
      return (
        <div className="fv-stack">
          <div className="fv-row">
            <span>{what} ({measure})</span>
            <strong className={danger ? "value-fail" : "value-warning"}>{figure(val, 3)}</strong>
          </div>
          <div className="fv-gauge-track" aria-hidden="true">
            <div className={`fv-gauge-fill ${danger ? "fill-bad" : "fill-warn"}`} style={{ width: `${pct}%` }} />
          </div>
          {finding.code !== "ONE_FEATURE_DOMINATES" && (
            <div className="fv-row fv-scale"><span>{auc ? "guessing" : "nothing"}</span><span>{auc ? "always right" : "everything"}</span></div>
          )}
        </div>
      );
    }
  }

  if (["BEATS_BASELINE", "WEAK_MODEL", "NOT_BETTER_THAN_BASELINE", "TOO_GOOD_TO_BE_TRUE", "TEST_RESULTS"].includes(finding.code)) {
    const testVal = num(ev.test), baseVal = num(ev.baseline), skillVal = num(ev.skill);
    const metric = metricName(ev.metric, "score");
    const skillPct = skillVal !== undefined ? Math.max(0, Math.min(100, Math.round(skillVal * 100))) : 0;
    const tone = finding.code === "TOO_GOOD_TO_BE_TRUE" ? "fill-bad"
      : finding.code === "BEATS_BASELINE" || finding.code === "TEST_RESULTS" ? "fill-ok" : "fill-warn";
    return (
      <div className="fv-stack">
        <div className="fv-kpis">
          <div className="fv-kpi"><span className="fv-num">{figure(testVal, 3)}</span><span className="fv-lbl">Model on unseen rows ({metric})</span></div>
          <div className="fv-kpi"><span className="fv-num">{figure(baseVal, 3)}</span><span className="fv-lbl">Always guessing</span></div>
          <div className="fv-kpi"><span className="fv-num">{figure(skillVal, 2)}</span><span className="fv-lbl">Better than guessing (skill)</span></div>
        </div>
        {skillVal !== undefined && (
          <div className="fv-gauge-track" aria-hidden="true">
            <div className={`fv-gauge-fill ${tone}`} style={{ width: `${skillPct}%` }} />
          </div>
        )}
        <ClearPills codes={ev.clear} />
      </div>
    );
  }

  if (finding.code === "MODEL_CHOSEN") {
    const cv = ev.cv as Record<string, { mean?: number | null; std?: number | null }> | undefined;
    const chosen = typeof ev.chosen === "string" ? ev.chosen : "";
    const metric = metricName(ev.metric, "score");
    if (cv) {
      const items = Object.entries(cv).filter(([, v]) => num(v?.mean) !== undefined);
      const maxVal = Math.max(1e-9, ...items.map(([, v]) => Math.abs(num(v?.mean) ?? 0)));
      return (
        <div className="fv-bars">
          {items.map(([name, info]) => {
            const mean = num(info.mean) ?? 0;
            const std = num(info.std);
            const active = name === chosen;
            return (
              <div className={`fv-bar-row${active ? " active" : ""}`} key={name}>
                <span className="fv-bar-name"><code>{name}</code>{active ? " · chosen" : ""}</span>
                <div className="fv-bar-bg">
                  <div className={`fv-bar-fg${active ? " fill-ok" : ""}`} style={{ width: `${Math.max(6, Math.min(100, (Math.abs(mean) / maxVal) * 100))}%` }} />
                </div>
                <span className="fv-bar-num">{figure(mean, 3)}{std !== undefined ? ` ±${figure(std, 2)}` : ""}</span>
              </div>
            );
          })}
          <span className="eyebrow">Cross-validated {metric}: the simplest model within one standard deviation of the best is chosen</span>
        </div>
      );
    }
  }

  if (finding.code === "METRIC_CHOSEN") {
    const metric = metricName(ev.metric, "—");
    const higher = ev.higherIsBetter === true;
    const reason = typeof ev.reason === "string" ? ev.reason : "";
    return (
      <div className="fv-stack">
        <div className="fv-kpis">
          <div className="fv-kpi"><span className="fv-num">{metric}</span><span className="fv-lbl">Metric</span></div>
          <div className="fv-kpi"><span className="fv-num">{higher ? "Higher ↑" : "Lower ↓"}</span><span className="fv-lbl">Better</span></div>
          <div className="fv-kpi"><span className="fv-num">{reason || "default"}</span><span className="fv-lbl">Rule</span></div>
        </div>
      </div>
    );
  }

  if (finding.code === "THRESHOLD_SUGGESTED") {
    return (
      <div className="fv-kpis fv-kpis-4">
        <div className="fv-kpi"><span className="fv-num">{figure(ev.flagged, 0)}</span><span className="fv-lbl">Flagged</span></div>
        <div className="fv-kpi"><span className="fv-num">{figure(ev.correct, 0)}</span><span className="fv-lbl">Right</span></div>
        <div className="fv-kpi"><span className="fv-num">{figure(ev.wrong, 0)}</span><span className="fv-lbl">False alarms</span></div>
        <div className="fv-kpi"><span className="fv-num">{figure(ev.missed, 0)}</span><span className="fv-lbl">Missed</span></div>
      </div>
    );
  }

  // Fallback for other findings: crisp key/value chips
  const lines = evidenceLines(finding);
  if (lines.length === 0 || !plain) return null;
  return (
    <dl className="evidence">
      {lines.map(([label, value]) => (
        <div key={label}><dt>{label}</dt><dd className="tabular">{value}</dd></div>
      ))}
    </dl>
  );
}

// How much a finding asks of the person, in words: the same four steps everywhere.
const ATTENTION: Record<ReturnType<typeof dotTone>, string> = {
  bad: "Look at this", warn: "Worth knowing", ok: "Good news", info: "Good to know",
};

// What follows from a finding, in plain words, from its suggestion (runner/findings.py actions).
export function nextStep(finding: Finding): string | undefined {
  const s = finding.suggestion ?? {};
  const column = typeof s.column === "string" ? s.column : finding.column ?? "the column";
  switch (s.action) {
    case "exclude":
      return s.keep === "key"
        ? `${column} is not learned from. It travels next to each prediction, so you can tell the rows apart.`
        : `${column} stays out of what the model learns from. Tell the agent if you know it in advance, and it can go back in.`;
    case "check_timing": return `Check that ${column} is known at the moment you predict. If it is not, leave it out.`;
    case "check_leakage": return "Check whether a column is only filled in after the outcome: a score this good usually means one is.";
    case "time_split": return "Test on the latest rows (a time split), as the model will be used: on what comes next.";
    case "group_split": return "Keep all rows of one entity on the same side of the test (a group split).";
    case "metric": return `Judge the model with a metric that looks at the rare answer${typeof s.metric === "string" ? `, such as ${s.metric}` : ""}.`;
    case "drop_rows": return "Rows without an answer are left out of learning and testing.";
    case "keep_top_levels": return "The model keeps the most common values and counts the rest as 'other'.";
    case "choose_target": return "Choose another column to predict, or ask the agent what could work.";
    case "group_classes": return "Group the answers into fewer, larger ones, then profile the table again.";
    case "check_grain": return "Check what one row is: the same row twice can make the test look better than it is.";
    case "more_rows": return "More rows would help: the same plan on more data is likely to do better.";
    case "more_signal": return "Add columns that say more about the outcome, then train again.";
    case "simpler_model": return "A simpler model, or more rows, would hold up better on new data.";
    case "reduce_columns": return "Leave out columns that add little.";
    case "longer_search": return "A longer search might find better settings.";
    case "read_as_ranking": return "Read its scores as a ranking (higher means more likely), not as exact chances.";
    case "keep_current_practice": return "Keep doing what you do today until a model does better.";
    case "retrain": return "Train the plan again on recent data.";
    case "add_column": return `Put ${column} back in the table, or change the plan.`;
    default: return undefined;
  }
}

// A finding as a card: the conclusion in plain words with its key figure, the picture, why it matters and what
// happens next; the other numbers behind "Show the numbers". Built only from the finding and the glossary.
export function FindingCard({ finding, compact = false }: { finding: Finding; compact?: boolean }) {
  const meaning = useMeaning(finding.code);
  const tone = dotTone(finding);
  const figureValue = findingSummaryValue(finding);
  const headline = finding.reading ?? meaning;
  const next = nextStep(finding);
  const lines = evidenceLines(finding);
  return (
    <article className={`finding finding-card tone-${tone}${compact ? " compact" : ""}`} data-finding={finding.id}>
      <header className="fc-top">
        <span className="eyebrow">{findingTitle(finding)}{finding.column ? ` · ${finding.column}` : ""}</span>
        <span className={`chip ${DOT[tone]}`.trim()}><span className={`status-dot ${DOT[tone]}`.trim()} aria-hidden="true" />{ATTENTION[tone]}</span>
      </header>
      {(figureValue || headline) && (
        <div className="fc-lead">
          {figureValue && <span className="fc-figure">{figureValue}</span>}
          {headline && <p className="fc-headline reading">{headline}</p>}
        </div>
      )}
      <div className="fc-visual"><FindingVisual finding={finding} plain={false} /></div>
      {((meaning && finding.reading) || next) && (
        <div className="fc-meaning">
          {meaning && finding.reading && <p><b>Why it matters:</b> {meaning}</p>}
          {next && <p><b>What happens next:</b> {next}</p>}
        </div>
      )}
      {lines.length > 0 && (
        <details className="fc-numbers">
          <summary>Show the numbers</summary>
          <dl className="evidence">
            {lines.map(([label, value]) => <div key={label}><dt>{label}</dt><dd className="tabular">{value}</dd></div>)}
          </dl>
        </details>
      )}
    </article>
  );
}

// Unified Bento Evidence drawer rendered below a cited paragraph (Option C).
export function EvidenceGroup({ ids }: { ids: string[] }) {
  const loaded = useFindings(ids);
  const [open, setOpen] = useState(false);
  const [selected, setSelected] = useState<string>("overview");
  const resolved = loaded.filter((f): f is Finding => Boolean(f));
  const multi = ids.length > 1;

  const toggle = (id: string) => {
    if (!open) {
      setSelected(multi ? "overview" : id);
      setOpen(true);
    } else if (!multi || selected === id) {
      setOpen(false);
    } else {
      setSelected(id);
    }
  };

  const activeFinding = selected === "overview" ? undefined : resolved.find((f) => f.id === selected);

  return (
    <div className="cite-group">
      <div className="based-on">
        <span className="eyebrow">Based on</span>
        {ids.map((id, idx) => {
          const f = loaded[idx];
          const val = f ? findingSummaryValue(f) : undefined;
          const tone = f ? dotTone(f) : "info";
          const isExpanded = open && (!multi || selected === id || selected === "overview");
          return (
            <button
              key={id}
              type="button"
              className={`chip cite-chip${open && (selected === id || (!multi && open)) ? " active" : ""}`}
              aria-expanded={isExpanded}
              onClick={() => toggle(id)}
              title={f ? `${findingTitle(f)}${f.column ? " · " + f.column : ""}` : undefined}
              data-finding={id}
            >
              <span className={`status-dot ${DOT[tone]}`.trim()} aria-hidden="true" />
              <span>{f ? findingTitle(f) : "Finding"}</span>
              {f?.column && !val && <span className="chip-meta">{f.column}</span>}
              {val && <span className="chip-meta">{val}</span>}
            </button>
          );
        })}
        {multi && (
          <button
            type="button"
            className={`chip cite-chip cite-toggle${open && selected === "overview" ? " active" : ""}`}
            aria-expanded={open}
            onClick={() => {
              if (open && selected === "overview") setOpen(false);
              else { setSelected("overview"); setOpen(true); }
            }}
          >
            {open ? "Hide evidence" : `Overview (${ids.length})`}
          </button>
        )}
      </div>

      {open && (
        <div className="cite bento-drawer">
          {resolved.length === 0 ? (
            <article className="finding severity-info compact">
              <p className="hint" style={{ display: "block" }}>This finding is not loaded on this page.</p>
            </article>
          ) : multi ? (
            <article className="finding bento-card" aria-label="Computed evidence">
              <header className="bento-head">
                <div className="bento-title">
                  <strong>Computed evidence</strong>
                  <span className="chip">{resolved.length} findings verified</span>
                </div>
                <div className="bento-tabs" role="group" aria-label="Evidence views">
                  <button
                    type="button"
                    aria-pressed={selected === "overview"}
                    className="bento-tab"
                    onClick={() => setSelected("overview")}
                  >
                    Overview
                  </button>
                  {resolved.map((f) => (
                    <button
                      key={f.id}
                      type="button"
                      aria-pressed={selected === f.id}
                      className="bento-tab"
                      onClick={() => setSelected(f.id)}
                      data-finding={f.id}
                    >
                      {findingLabel(f)}
                    </button>
                  ))}
                </div>
              </header>

              {selected === "overview" ? (
                <div className="bento-grid">
                  {resolved.map((f) => (
                    <section key={f.id} className={`bento-tile severity-${f.severity}`} data-finding={f.id}>
                      <div className="bento-tile-head">
                        <span className={`status-dot ${DOT[dotTone(f)]}`.trim()} aria-hidden="true" />
                        <strong>{findingTitle(f)}</strong>
                        {f.column && <code>{f.column}</code>}
                      </div>
                      <FindingVisual finding={f} />
                    </section>
                  ))}
                </div>
              ) : activeFinding ? (
                <FindingCard finding={activeFinding} />
              ) : null}
            </article>
          ) : (
            <FindingCard finding={resolved[0]} compact />
          )}
        </div>
      )}
    </div>
  );
}

// Standalone citation chip (used in tests and single-chip contexts).
export function FindingChip({ id }: { id: string }) {
  const finding = useFinding(id);
  const [open, setOpen] = useState(false);
  const val = finding ? findingSummaryValue(finding) : undefined;
  return (
    <span className="cite">
      <button type="button" className="chip cite-chip" aria-expanded={open} onClick={() => setOpen(!open)}
        data-finding={id}>
        {finding && <span className={`status-dot ${DOT[dotTone(finding)]}`.trim()} aria-hidden="true" />}
        {finding ? findingLabel(finding) : "Finding"}
        {val && <span className="chip-meta">{val}</span>}
      </button>
      {open && (finding ? <FindingCard finding={finding} compact /> :
        <span className="hint">This finding is not loaded on this page.</span>)}
    </span>
  );
}

export function FindingById({ id }: { id: string }) {
  const finding = useFinding(id);
  return finding ? <FindingCard finding={finding} /> : <p className="loading" data-finding={id}>Loading the finding…</p>;
}
