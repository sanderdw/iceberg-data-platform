import { useEffect, useState } from "react";
import { api, environmentName, figure, glossary, metricName, share, VERDICT_FINDINGS, VERDICTS, type Finding, type Glossary, type Plan, type Report as ModelReport,
  type Run } from "../api";
import { ModelInspectionChart } from "./Charts";
import { codeTitle, FindingCard, findingTitle } from "./Findings";
import { Notice } from "./Icon";
import { RunLine, useRun } from "./PlanCard";
import { Comparison, Threshold, useModel } from "./Teaching";

// The model report, the durable result of a conversation: 1. your data as ML sees it, 2. why this model,
// 3. how to read the results. Then using it: the threshold, scoring and promotion.
export function Report({ id }: { id: string }) {
  const { model, error, reload } = useModel(id);
  const [terms, setTerms] = useState<Glossary>();
  useEffect(() => { glossary().then(setTerms, () => undefined); }, []);
  if (error) return <Notice error>{error}</Notice>;
  if (!model) return <p className="loading">Loading the model report…</p>;
  const { report } = model;
  const data = report.data;
  const verdictFinding = model.findings.find((f) => f.code === VERDICT_FINDINGS[model.verdict]);
  const practiceFinding = model.findings.find((f) => ["BEATS_CURRENT_PRACTICE", "NOT_BETTER_THAN_CURRENT_PRACTICE"]
    .includes(f.code) && f.id !== verdictFinding?.id);
  const sure = report.test.interval;
  const used = data.columns.filter((c) => c.used);
  const left = data.columns.filter((c) => !c.used && c.role !== "target");
  const yesNo = !!report.threshold;
  const at = report.threshold?.atSuggested;
  return (
    <article className="report">
      <section className="workspace-heading">
        <div>
          <p className="eyebrow">Model report · {environmentName(model.environment)}</p>
          <h1>{model.name}</h1>
          <p className={`verdict verdict-${model.verdict}`}>{VERDICTS[model.verdict] ?? model.verdict}</p>
        </div>
        <div className="workspace-context">
          <div className="fact hero"><span className="eyebrow">{metricName(report.metric.name)} on the test part</span>
            <strong className="hero-number">{figure(report.test.value)}</strong>
            {sure && <span className="hint">likely {figure(sure.low)} to {figure(sure.high)}</span>}</div>
          <div className="fact"><span className="eyebrow">Predicts</span><strong><code>{data.target}</code></strong></div>
          <div className="fact"><span className="eyebrow">Always guessing</span><strong>{figure(report.test.baseline)}</strong></div>
          {report.currentPractice && (
            <div className="fact"><span className="eyebrow">What you do today · {practiceMeasure(report.currentPractice)}</span>
              <strong>{figure(report.currentPractice.practice)}</strong>
              <span className="hint">the model: {figure(report.currentPractice.model)}</span></div>
          )}
        </div>
      </section>
      {verdictFinding && <FindingCard finding={verdictFinding} />}
      {practiceFinding && <FindingCard finding={practiceFinding} />}
      {!report.currentPractice && (
        <p className="hint">The model is compared with always guessing only. To see whether it beats what you do today,
          name the column that holds today's answer in the plan.</p>
      )}
      {model.comparison && (model.comparison.clearDifference ? (
        <Notice>
          In {model.comparison.environment} the same plan reached skill {figure(model.comparison.skill, 2)}; here
          {" "}{figure(model.skill, 2)}: a clear difference. Check what differs in the data.
        </Notice>
      ) : (
        <p className="hint">
          In {model.comparison.environment} the same plan reached skill {figure(model.comparison.skill, 2)}; here
          {" "}{figure(model.skill, 2)}.
        </p>
      ))}

      <h2>1. Your data as machine learning sees it</h2>
      <p>{figure(data.rowsUsed)} rows with a target{data.sampled ? `, a random sample of ${figure(data.rows)}` : ""}
        {data.row ? `, one row is ${data.row}` : ""}. {figure(data.trainRows)} rows to learn from, {figure(data.testRows)} to test on.</p>
      {data.classShares && <div className="chips">{data.classShares.map((c) =>
        <span key={c.value} className="chip">{c.value} · {share(c.share)}</span>)}</div>}
      <p>Used: <span className="code-list">{used.map((c) => <code key={c.name}>{c.name}</code>)}</span></p>
      {left.length > 0 && <ul className="plain">{left.map((c) => (
        <li key={c.name}><code>{c.name}</code> left out{c.because?.code ? <> — {leftOutBecause(c.because, model.findings)}</>
          : c.because?.reason ? <> — {c.because.reason}</> : null}</li>))}</ul>}
      {model.findings.filter((f) => f.stage === "data" && f.severity === "high").map((f) => <FindingCard key={f.id} finding={f} />)}

      <h2>2. Why this model</h2>
      <Comparison model={model.id} />
      <h3>What it relies on</h3>
      <div className="table-scroll">
        <table aria-label="What the model relies on">
          <thead><tr><th>Column</th><th className="number">Share</th><th><span className="visually-hidden">Share as a bar</span></th></tr></thead>
          <tbody>{report.importance.slice(0, 10).map((i) => (
            <tr key={i.column}><td><code>{i.column}</code></td><td className="number">{share(i.share)}</td>
              <td className="bar"><span style={{ width: `${Math.round(i.share * 100)}%` }} /></td></tr>))}</tbody>
        </table>
      </div>
      <p className="hint">This shows what the model uses to predict, not what causes the outcome.</p>

      <h2>3. How to read the results</h2>
      {yesNo && at ? (
        <p>At the suggested threshold of {figure(report.threshold?.suggested, 2)} the model flags {figure(at.flagged)} of the
          {" "}{figure(at.rows)} test rows. Of those, {figure(at.correct)} are right and {figure(at.wrong)} are false alarms;
          it misses {figure(at.missed)}.</p>
      ) : model.problem === "classification" ? (
        <p>On the test part the model gets {share(report.test.all.accuracy)} of the rows right, against
          {" "}{share(report.candidates.find((c) => c.candidate === "baseline")?.test.accuracy)} for always guessing the most
          common class.</p>
      ) : (
        <p>On the test part the model is off by {figure(report.test.all.mae)} on average (mean absolute error), against
          {" "}{figure(report.candidates.find((c) => c.candidate === "baseline")?.test.mae)} for always guessing the average.</p>
      )}
      {sure && report.test.sure && (
        <p className="hint">How sure: the {metricName(report.metric.name)} of {figure(report.test.value)} comes from {figure(report.test.rows)} test
          rows. Other rows of the same kind would give another score, between {figure(sure.low)} and {figure(sure.high)}
          {" "}about {Math.round(report.test.sure.level * 100)} times in 100. A difference smaller than that range can be chance.</p>
      )}
      {yesNo && <Threshold model={model.id} />}
      <ModelInspectionChart model={model} />
      {report.calibration && <p className="hint">Calibration error {figure(report.calibration.error)}: when the model says 80%,
        the share that is yes differs from 80% by about that much on average.</p>}
      {report.learningCurve.length > 0 && (
        <p className="hint">Learning curve: {report.learningCurve.map((p) => `${figure(p.rows)} rows → ${figure(p.value)}`).join(", ")}.</p>
      )}
      <details><summary>Every finding ({model.findings.length})</summary>
        {model.findings.map((f) => <FindingCard key={f.id} finding={f} compact />)}</details>
      {terms && (
        <details><summary>Glossary</summary>
          <dl className="glossary">{terms.concepts.map((c) => <div key={c.concept}><dt>{c.title}</dt><dd>{c.text}</dd></div>)}</dl>
        </details>
      )}

      <h2>Use it</h2>
      <ScoreForm modelId={model.id} verdict={model.verdict} database={model.databaseName ?? model.database} onDone={reload} />
      <Promote planId={model.plan} environment={model.environment} />
    </article>
  );
}

function practiceMeasure(practice: NonNullable<ModelReport["currentPractice"]>) {
  return practice.measure === "cost" ? "cost per row" : practice.measure === "accuracy" ? "share right" : practice.measure;
}

function ScoreForm({ modelId, verdict, database, onDone }: { modelId: string; verdict: string; database: string; onDone: () => void }) {
  const [table, setTable] = useState("");
  const [namespace, setNamespace] = useState("");
  const [output, setOutput] = useState("predictions");
  const [accept, setAccept] = useState(false);
  const [started, setStarted] = useState<string>();
  const [error, setError] = useState<string>();
  const run = useRun(started, onDone);
  const usable = verdict === "usable";
  const score = async () => {
    setError(undefined);
    try {
      const found = await api<Run>(`/api/v1/models/${modelId}/score`, { method: "POST", body: JSON.stringify({
        database, namespace: namespace.split(".").filter(Boolean), table,
        output: { namespace: ["ml_predictions"], table: output }, ...(usable ? {} : { acceptVerdict: verdict }) }) });
      setStarted(found.id);
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return (
    <form className="gen-card score" onSubmit={(e) => { e.preventDefault(); void score(); }}>
      <div>
        <h3 className="gen-title">Score a table</h3>
        <p className="hint">The predictions go to <code>{database}.ml_predictions</code>.</p>
      </div>
      <label className="field">Namespace <input value={namespace} onChange={(e) => setNamespace(e.target.value)} placeholder="marts" required /></label>
      <label className="field">Table <input value={table} onChange={(e) => setTable(e.target.value)} placeholder="customers" required /></label>
      <label className="field">Predictions table <input value={output} onChange={(e) => setOutput(e.target.value)} required /></label>
      {!usable && (
        <label className="accept">
          <input type="checkbox" checked={accept} onChange={(e) => setAccept(e.target.checked)} />
          This model is {VERDICTS[verdict]?.toLowerCase() ?? verdict}. I read why, and use it anyway; the predictions table
          is marked with a warning.
        </label>
      )}
      <button type="submit" className={usable ? "button primary" : "button"} disabled={!usable && !accept}>{usable ? "Score" : "Use anyway"}</button>
      <RunLine run={run} />
      {error && <Notice error>{error}</Notice>}
    </form>
  );
}

const NEXT: Record<string, string> = { development: "acceptance", acceptance: "production" };

function Promote({ planId, environment }: { planId: string; environment: string }) {
  const [plan, setPlan] = useState<Plan>();
  const [result, setResult] = useState<{ plan: Plan; run: Run }>();
  const [error, setError] = useState<string>();
  useEffect(() => { api<Plan>(`/api/v1/plans/${planId}`).then(setPlan, () => undefined); }, [planId]);
  const next = NEXT[environment];
  if (!next || !plan) return null;
  const promote = async () => {
    setError(undefined);
    try {
      setResult(await api(`/api/v1/plans/${planId}/promote`, { method: "POST", body: JSON.stringify({}) }));
    } catch (e) {
      setError((e as Error).message);
    }
  };
  return (
    <section className="gen-card promote">
      <h3 className="gen-title">Promote to {environmentName(next)}</h3>
      <p>The plan moves; the model does not. {environmentName(next)} trains the same plan on its own data,
        in the team's database of the same name there.</p>
      {result ? <p role="status">Training started in {environmentName(next)}. Its model shows under <a href="#/models">Models</a> when it is done.</p> :
        <button type="button" className="button" onClick={promote}>Promote to {environmentName(next)}</button>}
      {error && <Notice error>{error}</Notice>}
    </section>
  );
}

// Why a column was left out, in words: the finding's title, never its id or code.
function leftOutBecause(because: { code: string | null; finding: string | null }, findings: Finding[]): string {
  const found = because.finding ? findings.find((f) => f.id === because.finding) : undefined;
  return found ? findingTitle(found) : codeTitle(because.code ?? "");
}
