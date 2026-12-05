import { useEffect, useRef, useState } from "react";
import { api, metricName, RUN_KINDS, RUN_STATES, runTone, VERDICTS, type Plan, type Run } from "../api";
import { Notice } from "./Icon";

// show_plan: the plan in plain words. The person approves it with the button in the plan panel next to the
// conversation (PlanDock), which stays in place while the agent writes; the agent cannot approve.
const SPLITS: Record<string, string> = {
  time: "the latest rows are the test part, so the model is tested on the future",
  group: "whole groups go to the test part, so no entity is on both sides",
  random: "a random part is the test part, with each class in its share",
};

export function useRun(id?: string, onFinished?: (run: Run) => void) {
  const [run, setRun] = useState<Run>();
  const told = useRef(false);
  useEffect(() => {
    if (!id) return;
    let live = true;
    const poll = (wait: number) => api<Run>(`/api/v1/runs/${id}?wait=${wait}`).then((found) => {
      if (!live) return;
      setRun(found);
      if (found.status === "queued" || found.status === "running") void poll(20);
      else if (!told.current) { told.current = true; onFinished?.(found); }
    }, () => live && setTimeout(() => void poll(5), 3000));
    void poll(0);
    return () => { live = false; };
  }, [id, onFinished]);
  return run;
}

export function RunLine({ run }: { run?: Run }) {
  if (!run) return null;
  const verdict = run.summary?.verdict as string | undefined;
  return (
    <p className={`run-line status-${run.status}`} role="status">
      <span className={`status-dot ${runTone(run.status)}`} aria-hidden="true" />
      <span>{RUN_KINDS[run.kind] ?? run.kind}</span>
      <span className="run-state">{RUN_STATES[run.status] ?? run.status}</span>
      {run.status === "success" && verdict && <span>· {VERDICTS[verdict] ?? verdict}</span>}
      {run.error && <span>· {run.error}</span>}
    </p>
  );
}

export function PlanCard({ plan: id, version, current }: {
  plan?: string; version?: number;
  // The plan and version the dock shows: when this card is about another one, it says it is older.
  current?: { plan?: string; version?: number };
}) {
  const [plan, setPlan] = useState<Plan>();
  const [error, setError] = useState<string>();
  useEffect(() => {
    if (!id || !/^plan-[a-f0-9]{24}$/.test(id)) return;
    let live = true;
    setError(undefined);
    api<Plan>(`/api/v1/plans/${id}`).then((found) => live && setPlan(found), (e: Error) => live && setError(e.message));
    return () => { live = false; };
  }, [id, version]);
  if (error) return <section className="gen-card problem"><Notice error>{error}</Notice></section>;
  if (!plan) return <section className="gen-card"><p className="loading">Loading the plan…</p></section>;
  const d = plan.document;
  const shown = version ?? plan.version;
  const older = (current?.plan && current.plan !== plan.id) ||
    (current?.version !== undefined && current.plan === plan.id && current.version > shown);
  const writer = ["writer", "admin", "bucket-admin"].includes(plan.role ?? "");
  return (
    <section className="gen-card plan" aria-label="Plan">
      <div className="gen-head">
        <h3 className="gen-title">{plan.name}</h3>
        <span className="eyebrow">Plan, version {shown}</span>
      </div>
      <ul className="plain">
        <li>Predict <code>{d.target}</code>{d.targetRule ? ` above ${d.targetRule.above}` : ""} ({d.problem}){d.row ? `, for ${d.row}` : ""}.</li>
        <li>From {d.features.include.length} columns:{" "}
          <span className="code-list">{d.features.include.map((c) => <code key={c}>{c}</code>)}</span>
        </li>
        {d.features.exclude.length > 0 && (
          <li>Left out:{" "}
            <span className="code-list">{d.features.exclude.map((e) => <code key={e.column}>{e.column}</code>)}</span>
          </li>
        )}
        <li>Split: {SPLITS[d.split.kind]}{d.split.column ? <> (by <code>{d.split.column}</code>)</> : null}, {Math.round(d.split.test * 100)}% kept apart to test the model on rows it never saw.</li>
        <li>Candidates: always guessing (the baseline), a linear model and gradient boosting, judged by {metricName(d.metric, "the default metric")}.</li>
        {d.costs && <li>A false alarm costs {d.costs.falsePositive}, a miss {d.costs.falseNegative}.</li>}
        {d.currentPractice
          ? <li>Compared with what you do today: <code>{d.currentPractice.column}</code>, on the same test rows.</li>
          : <li>Compared with always guessing only: the plan names no column with what you do today.</li>}
      </ul>
      <details><summary>The plan as a document</summary><pre>{JSON.stringify(d, null, 2)}</pre></details>
      {older
        ? <p className="notice plan-older">This is an older version. The plan next to the conversation is the one you approve.</p>
        : writer
          ? <p className="hint">Approve it with the button next to the conversation, or tell the agent what to change.</p>
          : <p className="hint">A writer of the team approves the plan, next to the conversation.</p>}
    </section>
  );
}
