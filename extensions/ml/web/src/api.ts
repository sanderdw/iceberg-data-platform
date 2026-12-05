// Same-origin calls to the gateway with the session cookie. Writes carry the CSRF header.
export const CSRF = { "X-Iceberg-Ml": "1" };

export class ApiError extends Error {
  constructor(message: string, readonly code: string, readonly status: number) {
    super(message);
  }
}

export async function api<T>(path: string, init: RequestInit = {}): Promise<T> {
  const response = await fetch(path, {
    ...init,
    credentials: "same-origin",
    headers: { Accept: "application/json", ...(init.body ? { "Content-Type": "application/json" } : {}), ...CSRF, ...init.headers },
  });
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new ApiError(body.error ?? `Request failed (${response.status}).`, body.code ?? "error", response.status);
  return body as T;
}

export type Finding = {
  id: string;
  code: string;
  stage: "data" | "plan" | "training" | "evaluation" | "scoring";
  severity: "high" | "medium" | "low" | "info";
  column: string | null;
  evidence: Record<string, unknown>;
  suggestion: Record<string, unknown> | null;
  // What the code concluded from the evidence, in plain words.
  reading?: string;
};

// A figure's likely range with other test rows of the same kind.
export type Range = { low: number | null; high: number | null };
export type Counts = { flagged: number; correct: number; wrong: number; missed: number; rows: number };

export type RegressionPoint = {
  x: string;
  actual: number;
  predicted: number;
  baseline: number;
  low: number;
  high: number;
};

export type HistogramBin = { from: number; to: number; count: number; label?: string };

export type ModelInspection =
  | {
      kind: "regression";
      xLabel: string;
      isTime: boolean;
      yLabel: string;
      totalPoints: number;
      bandLabel: string;
      residualQuantiles: { q10: number; q50: number; q90: number };
      series: RegressionPoint[];
      residualHistogram: HistogramBin[];
    }
  | {
      kind: "binary";
      xLabel: string;
      isTime: boolean;
      yLabel: string;
      positiveClass: string;
      totalPoints: number;
      probabilityHistogram: { from: number; to: number; label: string; positive: number; negative: number }[];
      timeSeries: { x: string; actualRate: number; predictedRate: number; rows: number }[];
    }
  | {
      kind: "multiclass";
      xLabel: string;
      isTime: boolean;
      yLabel: string;
      classes: string[];
      totalPoints: number;
      confusion: { classes: string[]; matrix: number[][] };
    };

export type ScoreInspection = {
  kind: "classification" | "regression";
  xLabel: string;
  isTime: boolean;
  yLabel: string;
  totalPoints: number;
  hasActual: boolean;
  hasBand: boolean;
  bandLabel?: string;
  series: {
    x: string;
    predicted: number | string;
    actual?: number | string;
    low?: number;
    high?: number;
    probability?: number;
    topDriver?: string;
  }[];
  topDrivers: { column: string; count: number; share: number }[];
  predictionHistogram?: HistogramBin[];
  probabilityHistogram?: HistogramBin[];
  classCounts?: { class: string; count: number; share: number }[];
  stats?: { min: number; mean: number; median: number; max: number };
};

export type Run = {
  id: string;
  kind: "profile" | "train" | "score" | "delete";
  team: string;
  environment: string;
  status: "queued" | "running" | "success" | "failed" | "error" | "cancelled";
  source: { database: string; databaseName?: string | null; namespace: string[]; table: string } | null;
  plan: string | null;
  planVersion: number | null;
  model: string | null;
  output: { namespace: string[]; table: string } | null;
  summary: Record<string, unknown>;
  inspection?: ScoreInspection | null;
  error: string | null;
  createdAt: string;
  startedAt?: string | null;
  finishedAt: string | null;
};

export type Column = {
  name: string;
  type: string;
  kind: string;
  role: string;
  missing: number;
  distinct: number | null;
  examples: string[];
  description: string;
  stats: Record<string, unknown>;
  relation?: { measure: string; value: number };
};

export type Profile = {
  run: Run;
  table: { kind: string; rows: number; rowsProfiled: number; sampled: boolean; description: string; columns: number } | null;
  columns: Column[];
  target: { name: string; problem: string | null; classes?: { value: string; count: number; share: number }[] } | null;
  findings: Finding[];
  draft: Record<string, unknown> | null;
};

export type PlanDocument = {
  problem: string;
  target: string;
  row?: string;
  targetRule?: { above: number };
  positiveClass?: string;
  predictionTime?: string;
  source?: { database: string; namespace: string[]; table: string };
  features: { include: string[]; exclude: { column: string; finding?: string; code?: string; reason?: string }[] };
  keys: string[];
  split: { kind: "random" | "group" | "time"; column?: string; test: number };
  candidates: string[];
  search: { minutes: number };
  metric?: string;
  costs?: { falsePositive: number; falseNegative: number };
  currentPractice?: { column: string };
};

export type Model = {
  id: string;
  name: string;
  team: string;
  environment: string;
  plan: string;
  planVersion: number;
  run: string;
  database: string;
  databaseName: string | null;
  problem: "classification" | "regression";
  target: string | null;
  candidate: string | null;
  verdict: "usable" | "weak" | "suspicious" | "not_better_than_baseline" | "not_better_than_current_practice";
  metric: string | null;
  testScore: number | null;
  baselineScore: number | null;
  skill: number | null;
  threshold: number | null;
  thresholdBy: string | null;
  createdAt: string;
  url: string;
};

export type Plan = {
  id: string;
  name: string;
  team: string;
  environment: string;
  database: string;
  databaseName: string | null;
  version: number;
  document: PlanDocument;
  interview: Record<string, string>;
  promotedFrom: string | null;
  role: string | null;
  lastRun: Run | null;
  latestModel: Model | null;
  versions?: { version: number; createdAt: string; createdBy: string }[];
  models?: Model[];
};

export type Candidate = {
  candidate: string;
  label: string;
  params: Record<string, unknown>;
  cv: { mean: number | null; std: number | null; folds: number[] };
  test: Record<string, number | null>;
  skill: number | null;
};

export type ThresholdPoint = { threshold: number; flagged: number; correct: number; wrong: number; missed: number };

export type Report = {
  data: {
    rows: number; rowsUsed: number; sampled: boolean; target: string; problem: string; classes: string[];
    positiveClass: string | null; classShares: { value: string; count: number; share: number }[] | null;
    row?: string | null; trainRows: number; testRows: number; split: Record<string, unknown>;
    columns: { name: string; kind: string; role: string; used: boolean;
      because: { code: string | null; finding: string | null; reason: string | null } | null }[];
  };
  metric: { name: string; higherIsBetter: boolean; reason: string };
  candidates: Candidate[];
  choice: { chosen: string; best: string; tolerance: number; rule: string };
  verdict: string;
  test: { metric: string; value: number | null; baseline: number | null; skill: number | null; all: Record<string, number | null>;
    atThreshold?: Record<string, number | null>; rows?: number; interval?: Range | null;
    lead?: (Range & { value: number }) | null; sure?: { level: number; redraws: number; units: string } };
  // The model next to what is done today, when the plan names that column.
  currentPractice?: {
    column: string; measure: string; higherIsBetter: boolean; model: number; practice: number; rows: number;
    testRows: number; gap: Range & { value: number }; shown: boolean; level: number;
    costs?: { falsePositive: number; falseNegative: number }; threshold?: number;
    counts?: { model: Counts; practice: Counts };
  } | null;
  importance: { column: string; share: number }[];
  calibration?: { bins: { from: number; to: number; predicted: number; observed: number; rows: number }[]; error: number };
  threshold?: { suggested: number; costs: { falsePositive: number; falseNegative: number };
    curve: { rows: number; positives: number; points: ThresholdPoint[] };
    atSuggested: { flagged: number; correct: number; wrong: number; missed: number; rows: number } };
  segments: { column: string; level: string; rows: number; value: number }[];
  learningCurve: { rows: number; value: number }[];
  inspection?: ModelInspection;
  published?: { namespace: string; tables: string[]; semanticModel: string } | null;
};

export type ModelDetail = Model & {
  report: Report;
  findings: Finding[];
  comparison: { model: string; environment: string; verdict: string; metric: string | null; testScore: number | null;
    skill: number | null; skillDifference: number | null; clearDifference: boolean } | null;
};

export type Glossary = {
  concepts: { concept: string; title: string; text: string; example: string | null }[];
  findings: { code: string; meaning: string }[];
};

let glossaryCache: Promise<Glossary> | null = null;
export function glossary(): Promise<Glossary> {
  glossaryCache ??= api<Glossary>("/api/v1/glossary").catch((e) => { glossaryCache = null; throw e; });
  return glossaryCache;
}

export const VERDICTS: Record<string, string> = {
  usable: "Usable", weak: "Weak", suspicious: "Suspicious: too good to be true",
  not_better_than_baseline: "Not better than guessing",
  not_better_than_current_practice: "Not better than what you do today",
};

// A run's kind and status in words, and the status colour of the dot beside them: running is amber, done green,
// failed red; anything else is grey.
export const RUN_KINDS: Record<Run["kind"], string> = { profile: "Profile", train: "Training", score: "Scoring", delete: "Deleting" };
export const RUN_STATES: Record<Run["status"], string> = {
  queued: "Queued", running: "Running", success: "Done", failed: "Failed", error: "Failed", cancelled: "Cancelled",
};
export function runTone(status: Run["status"]): "success" | "warning" | "fail" | "" {
  if (status === "success") return "success";
  if (status === "queued" || status === "running") return "warning";
  if (status === "failed" || status === "error") return "fail";
  return "";
}

// An environment by its name, as the platform writes it: "Development".
const ENVIRONMENT_NAMES: Record<string, string> = { development: "Development", acceptance: "Acceptance", production: "Production" };
export const environmentName = (environment: string) => ENVIRONMENT_NAMES[environment] ?? environment;

// A metric or measure by its usual name: abbreviations keep their capitals (AUC, MAE), the rest is in words.
const METRIC_NAMES: Record<string, string> = {
  auc: "AUC", roc_auc: "ROC AUC", pr_auc: "PR AUC", log_loss: "log loss", f1: "F1", macro_f1: "macro F1",
  mae: "MAE", rmse: "RMSE", r2: "R²",
};
export function metricName(metric: unknown, fallback = ""): string {
  if (typeof metric !== "string" || !metric) return fallback;
  return METRIC_NAMES[metric.toLowerCase()] ?? metric.replace(/_/g, " ");
}

// The finding that carries each verdict.
export const VERDICT_FINDINGS: Record<string, string> = {
  usable: "BEATS_BASELINE", weak: "WEAK_MODEL", suspicious: "TOO_GOOD_TO_BE_TRUE",
  not_better_than_baseline: "NOT_BETTER_THAN_BASELINE",
  not_better_than_current_practice: "NOT_BETTER_THAN_CURRENT_PRACTICE",
};

export function figure(value: unknown, digits = 3): string {
  if (typeof value !== "number" || !Number.isFinite(value)) return "—";
  const number = Math.abs(value) < 5e-5 ? 0 : value;  // no "-0"
  if (Number.isInteger(number)) return number.toLocaleString("en");
  return number.toLocaleString("en", { maximumFractionDigits: digits });
}

export const share = (value: number | null | undefined) =>
  typeof value === "number" ? `${(value * 100).toLocaleString("en", { maximumFractionDigits: 1 })}%` : "—";
