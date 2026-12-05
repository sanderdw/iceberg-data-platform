import { useCallback, useEffect, useRef, useState } from "react";
import { api, environmentName, metricName, RUN_STATES, runTone, type Plan, type Run } from "../api";
import { Notice } from "./Icon";

// The plan the conversation is about, in the column left of the chat, so the chat keeps its full height and width
// and the button never moves while the agent writes. The person approves here, and then follows the training run:
// a bar of its six steps, the step it is in and how long it has run, with every step and the log on request. The
// agent cannot approve: only this button starts training.

type Stage = { key: string; label: string; starts: RegExp; detail?: (line: string) => string | undefined };
export type StageState = { key: string; label: string; state: "done" | "active" | "pending" | "failed"; detail?: string };

// The runner's log lines (runner/train.py), each marking where a stage starts. A stage is done when the next starts.
const STAGES: Stage[] = [
  { key: "read", label: "Reading your table", starts: /^Reading /,
    detail: (line) => line.match(/^Read ([\d,]+) of ([\d,]+) rows/)?.[1]?.concat(" rows") },
  { key: "split", label: "Setting rows aside to test the model on later", starts: /^Read [\d,]+ of /,
    detail: (line) => {
      const m = line.match(/^Training part ([\d,]+) rows, test part ([\d,]+) rows/);
      return m ? `${m[1]} to learn from, ${m[2]} to test on` : undefined;
    } },
  { key: "simple", label: "Trying the simple models", starts: /^Training part / },
  { key: "boost", label: "Searching for the best gradient boosting settings", starts: /^Linear model: /,
    detail: (line) => line.match(/^XGBoost: (\d+) trials/)?.[1]?.concat(" settings tried") },
  { key: "sure", label: "Checking how sure the results are", starts: /^XGBoost: / },
  { key: "save", label: "Saving the results to your database", starts: /^Writing the results/ },
];
const DONE = /^Done: /;
const ACTIVE = ["queued", "running"];
const STATUS: Record<Run["status"], string> = {
  queued: "Waiting to start", running: "Training your model. You can keep talking to the agent meanwhile", success: "Finished", failed: "Stopped with a problem",
  error: "Stopped with a problem", cancelled: "Cancelled",
};

// "[1m05s] Reading ns.table" → "Reading ns.table".
export function logText(line: string): string {
  return line.replace(/^\[\d+m\d{2}s\]\s*/, "");
}

export function stages(lines: string[], status: Run["status"]): StageState[] {
  const texts = lines.map(logText);
  const started = STAGES.map((s) => texts.findIndex((t) => s.starts.test(t)));
  const finished = status === "success" || texts.some((t) => DONE.test(t));
  // The last stage that started; before the first log line a running run is reading.
  let current = -1;
  started.forEach((at, i) => { if (at >= 0) current = i; });
  if (current < 0 && status === "running") current = 0;
  return STAGES.map((stage, i) => {
    const detail = stage.detail ? texts.map(stage.detail).find(Boolean) : undefined;
    let state: StageState["state"] = "pending";
    if (finished || i < current) state = "done";
    else if (i === current) state = ACTIVE.includes(status) ? "active" : "failed";
    return { key: stage.key, label: stage.label, state, detail };
  });
}

export function elapsed(from?: string | null, to?: string | null, now = Date.now()): string {
  if (!from) return "";
  const seconds = Math.max(0, Math.round(((to ? Date.parse(to) : now) - Date.parse(from)) / 1000));
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, "0")}s`;
}

// Follows one run until it ends, with its log; `onFinished` hears once, and only of a run seen while it ran.
export function useRunMonitor(id: string | undefined, onFinished?: (run: Run) => void) {
  const [run, setRun] = useState<Run>();
  const [lines, setLines] = useState<string[]>([]);
  const [now, setNow] = useState(Date.now());
  const sawActive = useRef(false);
  const told = useRef(false);
  const finished = useRef(onFinished);
  finished.current = onFinished;
  useEffect(() => {
    setRun(undefined);
    setLines([]);
    sawActive.current = false;
    told.current = false;
    if (!id) return;
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const logs = () => api<{ lines: string[] }>(`/api/v1/runs/${id}/logs?limit=500`)
      .then((found) => live && setLines(found.lines), () => undefined);
    const poll = (wait: number) => api<Run>(`/api/v1/runs/${id}?wait=${wait}`).then((found) => {
      if (!live) return;
      setRun(found);
      void logs();
      if (ACTIVE.includes(found.status)) {
        sawActive.current = true;
        timer = setTimeout(() => void poll(5), 1500);
      } else if (sawActive.current && !told.current) {
        told.current = true;
        finished.current?.(found);
      }
    }, () => { if (live) timer = setTimeout(() => void poll(5), 3000); });
    void poll(0);
    return () => { live = false; if (timer) clearTimeout(timer); };
  }, [id]);
  const active = run ? ACTIVE.includes(run.status) : false;
  useEffect(() => {
    if (!active) return;
    const tick = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(tick);
  }, [active]);
  return { run, lines, now };
}

const STATE_WORD: Record<StageState["state"], string> = { done: "Done", active: "Running", failed: "Stopped", pending: "Not yet" };
// One segment per step: done, the current one, or still to come. A failed run turns the bar red, a finished one green.
const SEGMENT: Record<StageState["state"], string> = { done: "done", active: "current", failed: "done", pending: "" };
const BAR: Partial<Record<Run["status"], string>> = { success: "success", failed: "fail", error: "fail" };

// The run in a few lines: its status and time, a bar of its steps and the step it is in. The steps and the log
// open on request.
export function RunMonitor({ run, lines, now, writer, onCancel }: {
  run: Run; lines: string[]; now: number; writer: boolean; onCancel?: () => void;
}) {
  const [open, setOpen] = useState<"steps" | "log" | null>(null);
  const active = ACTIVE.includes(run.status);
  const steps = stages(lines, run.status);
  const at = steps.findIndex((s) => s.state === "active" || s.state === "failed");
  const current = at >= 0 ? steps[at] : undefined;
  const words = run.status === "queued" ? "Waiting for room to start"
    : current ? `${current.label} (step ${at + 1} of ${steps.length})` : STATUS[run.status];
  const toggle = (which: "steps" | "log") => setOpen(open === which ? null : which);
  return (
    <div className={`run-monitor status-${run.status}`}>
      {/* The time changes every second, so only the words below are a live region: they change with the step. */}
      <p className="run-status">
        <span className={`status-dot ${runTone(run.status)}`} aria-hidden="true" />
        <span>Training run · <span className="run-state">{RUN_STATES[run.status]}</span></span>
        <span className="run-time">{elapsed(run.startedAt ?? run.createdAt, active ? null : run.finishedAt, now)}</span>
      </p>
      <div className={`progress-segments ${BAR[run.status] ?? ""}`.trim()} aria-hidden="true">
        {steps.map((s) => <span key={s.key} className={SEGMENT[s.state] || undefined} />)}
      </div>
      <p className="run-words" role="status">{words}</p>
      {run.error && <Notice error>{run.error}</Notice>}
      {open === "steps" && (
        <ol className="dock-stages">
          {steps.map((s) => (
            <li key={s.key} className={`stage-${s.state}`}>
              <span>{s.label}{s.detail && <span className="stage-detail">{s.detail}</span>}</span>
              <span className="stage-state">{STATE_WORD[s.state]}</span>
            </li>
          ))}
        </ol>
      )}
      {open === "log" && <pre className="run-log">{lines.map(logText).join("\n")}</pre>}
      <div className="run-actions">
        {run.status !== "queued" && (
          <button type="button" className="button ghost small" aria-expanded={open === "steps"} onClick={() => toggle("steps")}>
            {open === "steps" ? "Hide the steps" : "Steps"}
          </button>
        )}
        {lines.length > 0 && (
          <button type="button" className="button ghost small" aria-expanded={open === "log"} onClick={() => toggle("log")}>
            {open === "log" ? "Hide the log" : "Log"}
          </button>
        )}
        {active && writer && onCancel && <button type="button" className="button ghost small" onClick={onCancel}>Cancel training</button>}
      </div>
      {run.status === "success" && run.model && <a className="button primary" href={`#/models/${run.model}`}>Open the report</a>}
    </div>
  );
}

const WRITERS = ["writer", "admin", "bucket-admin"];

export function PlanDockView({ plan: id, version, onFinished }: {
  plan?: string; version?: number; onFinished?: (run: Run) => void;
}) {
  const [plan, setPlan] = useState<Plan>();
  const [error, setError] = useState<string>();
  const [started, setStarted] = useState<string>();
  const [busy, setBusy] = useState(false);
  const valid = Boolean(id && /^plan-[a-f0-9]{24}$/.test(id));
  const load = useCallback(() => {
    if (!valid) return;
    api<Plan>(`/api/v1/plans/${id}`).then(setPlan, (e: Error) => setError(e.message));
  }, [id, valid]);
  useEffect(() => {
    setPlan(undefined);
    setError(undefined);
    setStarted(undefined);
    load();
  }, [load]);
  // The agent saved a newer version: read the plan again (an older version never triggers a read).
  useEffect(() => { if (version !== undefined && plan && version > plan.version) load(); }, [version, plan, load]);
  const finished = useCallback((run: Run) => { load(); onFinished?.(run); }, [load, onFinished]);
  // The run to follow: the one started here, or a training run of this plan that is still going.
  const last = plan?.lastRun;
  const following = started ?? (last && last.kind === "train" && ACTIVE.includes(last.status) ? last.id : undefined);
  const { run, lines, now } = useRunMonitor(following, finished);
  if (!valid) return null;
  if (!plan) return error ? <section className="plan-dock" aria-label="Plan"><Notice error>{error}</Notice></section> : null;
  const current = version ?? plan.version;
  const d = plan.document;
  const writer = WRITERS.includes(plan.role ?? "");
  // A finished run of an older version gives way to the plan as it is now.
  const showRun = run && (ACTIVE.includes(run.status) || run.planVersion === current);
  const canApprove = writer && (!showRun || !ACTIVE.includes(run!.status));
  const approve = async () => {
    setBusy(true);
    setError(undefined);
    try {
      const found = await api<Run>(`/api/v1/plans/${plan.id}/train`, { method: "POST", body: JSON.stringify({ version: current }) });
      setStarted(found.id);
    } catch (e) {
      setError((e as Error).message);
    }
    setBusy(false);
  };
  const cancel = async () => {
    if (!run) return;
    try {
      await api(`/api/v1/runs/${run.id}/cancel`, { method: "POST" });
    } catch (e) {
      setError((e as Error).message);
    }
  };
  const again = showRun && run && !ACTIVE.includes(run.status);
  return (
    <section className="plan-dock" aria-label="Plan and training">
      <div className="dock-title">
        <span className="eyebrow">This conversation's plan</span>
        <strong>{plan.name}</strong>
        <span className="hint">Version {current} · {environmentName(plan.environment)}</span>
      </div>
      <p className="dock-summary">
        Predicts <code>{d.target}</code> from {d.features.include.length} column{d.features.include.length === 1 ? "" : "s"}
        {d.metric ? <>, judged by {metricName(d.metric)}</> : null}.
      </p>
      {canApprove && (!showRun || (again && run!.status !== "success")) && (
        <button type="button" className="button primary approve" disabled={busy} onClick={approve}>{again ? "Approve and train again" : "Approve and train"}</button>
      )}
      {!writer && !showRun && <p className="hint">A writer of the team approves the plan.</p>}
      {showRun && run && <RunMonitor run={run} lines={lines} now={now} writer={writer} onCancel={cancel} />}
      {error && <Notice error>{error}</Notice>}
    </section>
  );
}
