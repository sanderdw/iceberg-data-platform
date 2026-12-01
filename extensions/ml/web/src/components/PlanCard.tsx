import { useEffect, useRef, useState } from "react";
import { api, VERDICTS, type Plan, type Run } from "../api";

// show_plan: the plan in plain words, and the person's Approve and train button. The agent cannot approve: only
// this button starts training. When the run finishes, `onFinished` tells the agent, which then explains the report.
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
      <span className="eyebrow">{run.kind.toUpperCase()} · {run.status.toUpperCase()}</span>
      {run.status === "success" && verdict && <span> {VERDICTS[verdict] ?? verdict}</span>}
      {run.error && <span> {run.error}</span>}
    </p>
  );
}

export function PlanCard({ plan: id, version, onFinished }: {
  plan?: string; version?: number; onFinished?: (run: Run) => void;
}) {
  const [plan, setPlan] = useState<Plan>();
  const [error, setError] = useState<string>();
  const [started, setStarted] = useState<string>();
  const [busy, setBusy] = useState(false);
  const run = useRun(started, onFinished);
  useEffect(() => {
    if (!id || !/^plan-[a-f0-9]{24}$/.test(id)) return;
    let live = true;
    setError(undefined);
    api<Plan>(`/api/v1/plans/${id}`).then((found) => live && setPlan(found), (e: Error) => live && setError(e.message));
    return () => { live = false; };
  }, [id, version]);
  if (error) return <section className="gen-card problem"><p>{error}</p></section>;
  if (!plan) return <section className="gen-card"><p className="eyebrow">[ LOADING PLAN ]</p></section>;
  const d = plan.document;
  const approve = async () => {
    setBusy(true);
    setError(undefined);
    try {
      const found = await api<Run>(`/api/v1/plans/${plan.id}/train`, { method: "POST", body: JSON.stringify({ version: version ?? plan.version }) });
      setStarted(found.id);
    } catch (e) {
      setError((e as Error).message);
    }
    setBusy(false);
  };
  const writer = ["writer", "admin", "bucket-admin"].includes(plan.role ?? "");
  return (
    <section className="gen-card plan" aria-label="Plan">
      <div className="eyebrow">PLAN · {plan.name} · VERSION {version ?? plan.version}</div>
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
        <li>Split: {SPLITS[d.split.kind]}{d.split.column ? <> (by <code>{d.split.column}</code>)</> : null}, {Math.round(d.split.test * 100)}% for testing.</li>
        <li>Candidates: always guessing (the baseline), a linear model and gradient boosting, judged by {d.metric ?? "the default metric"}.</li>
        {d.costs && <li>A false alarm costs {d.costs.falsePositive}, a miss {d.costs.falseNegative}.</li>}
        {d.currentPractice
          ? <li>Compared with what you do today: <code>{d.currentPractice.column}</code>, on the same test rows.</li>
          : <li>Compared with always guessing only: the plan names no column with what you do today.</li>}
      </ul>
      <details><summary>The plan as a document</summary><pre>{JSON.stringify(d, null, 2)}</pre></details>
      {run ? <RunLine run={run} /> : writer ? (
        <div className="actions">
          <button type="button" disabled={busy} onClick={approve}>Approve and train</button>
          <span className="hint">Or tell the agent what to change.</span>
        </div>
      ) : <p className="hint">A writer of the team approves the plan.</p>}
      {run?.status === "success" && run.model && (
        <div className="actions">
          <a className="button" href={`#/models/${run.model}`}>Open the report</a>
        </div>
      )}
      {error && <p className="notice-error" role="alert">{error}</p>}
    </section>
  );
}
