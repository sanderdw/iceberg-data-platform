import { useEffect, useMemo, useState } from "react";
import { api, figure, glossary, share, VERDICTS, type Finding, type Glossary, type ModelDetail } from "../api";
import { lookup, remember } from "../registry";
import { evidenceLines } from "./Findings";

export function useModel(id?: string) {
  const [model, setModel] = useState<ModelDetail>();
  const [error, setError] = useState<string>();
  const load = () => {
    if (!id || !/^model-[a-f0-9]{24}$/.test(id)) return;
    setError(undefined);
    api<ModelDetail>(`/api/v1/models/${id}`).then((found) => { setModel(found); remember(found.findings); },
      (e: Error) => setError(e.message));
  };
  useEffect(load, [id]);
  return { model, error, reload: load };
}

// show_concept: a fixed explanation of a term, with the person's own finding as the example.
export function ConceptCard({ concept, finding }: { concept?: string; finding?: string }) {
  const [found, setFound] = useState<Glossary>();
  useEffect(() => { glossary().then(setFound, () => undefined); }, []);
  const card = found?.concepts.find((c) => c.concept === concept);
  if (!card) return <section className="gen-card"><p className="eyebrow">[ {concept ?? "CONCEPT"} ]</p></section>;
  const example: Finding | undefined = finding ? lookup(finding) : undefined;
  return (
    <section className="gen-card concept" aria-label={card.title}>
      <div className="eyebrow">CONCEPT</div>
      <h3>{card.title}</h3>
      <p>{card.text}</p>
      {example && (
        <p className="example">In your data: <strong>{example.code}</strong>{example.column && <> on <code>{example.column}</code></>}
          {" — "}{evidenceLines(example).slice(0, 3).map(([k, v]) => `${k} ${v}`).join(", ")}.</p>
      )}
    </section>
  );
}

// show_comparison: the ladder of candidates and the rule that chose.
export function Comparison({ model: id }: { model?: string }) {
  const { model, error } = useModel(id);
  if (error) return <section className="gen-card problem"><p>{error}</p></section>;
  if (!model) return <section className="gen-card"><p className="eyebrow">[ LOADING MODEL ]</p></section>;
  const report = model.report;
  return (
    <section className="gen-card comparison" aria-label="Why this model">
      <div className="eyebrow">WHY THIS MODEL · {report.metric.name}{report.metric.higherIsBetter ? " · HIGHER IS BETTER" : " · LOWER IS BETTER"}</div>
      <p className={`verdict verdict-${model.verdict}`}>{VERDICTS[model.verdict] ?? model.verdict}</p>
      <table>
        <thead><tr><th>Candidate</th><th className="num">Cross-validated</th><th className="num">Test part</th><th className="num">Skill</th></tr></thead>
        <tbody>
          {report.candidates.map((c) => (
            <tr key={c.candidate} className={c.candidate === report.choice.chosen ? "chosen" : undefined}>
              <td>{c.label}{c.candidate === report.choice.chosen && <span className="chip metric">chosen</span>}</td>
              <td className="num">{figure(c.cv.mean)} ± {figure(c.cv.std)}</td>
              <td className="num">{figure(c.test[report.metric.name])}</td>
              <td className="num">{figure(c.skill, 2)}</td>
            </tr>
          ))}
        </tbody>
      </table>
      <p className="hint">The rule: {report.choice.rule}. Skill is 0 for guessing and 1 for perfect.</p>
      <a href={`#/models/${model.id}`}>Open the full report</a>
    </section>
  );
}

// show_threshold: move the cut-off and see, in counts of real test rows, what the model flags, gets wrong and misses.
export function Threshold({ model: id, editable = true }: { model?: string; editable?: boolean }) {
  const { model, error, reload } = useModel(id);
  const [cut, setCut] = useState<number>();
  const [saved, setSaved] = useState<string>();
  const [failed, setFailed] = useState<string>();
  const curve = model?.report.threshold?.curve;
  const value = cut ?? model?.threshold ?? model?.report.threshold?.suggested ?? 0.5;
  const point = useMemo(() => curve?.points.reduce((best, p) =>
    Math.abs(p.threshold - value) < Math.abs(best.threshold - value) ? p : best, curve.points[0]), [curve, value]);
  if (error) return <section className="gen-card problem"><p>{error}</p></section>;
  if (!model) return <section className="gen-card"><p className="eyebrow">[ LOADING MODEL ]</p></section>;
  if (!curve || !point) return <section className="gen-card"><p className="hint">This model predicts a number: it has no threshold.</p></section>;
  const save = async () => {
    setSaved(undefined);
    setFailed(undefined);
    try {
      await api(`/api/v1/models/${model.id}/threshold`, { method: "PUT", body: JSON.stringify({ threshold: value }) });
    } catch (e) {
      setFailed((e as Error).message);
      return;
    }
    setSaved(`Saved: scoring uses ${figure(value, 2)}.`);
    reload();
  };
  return (
    <section className="gen-card threshold" aria-label="The threshold">
      <div className="eyebrow">THE THRESHOLD · ON {figure(curve.rows)} TEST ROWS, {figure(curve.positives)} OF THEM YES</div>
      <label className="slider">
        <span>Cut-off <strong className="mono">{figure(value, 2)}</strong></span>
        <input type="range" min={0.01} max={0.99} step={0.01} value={value} aria-label="Cut-off"
          onChange={(e) => { setCut(Number(e.target.value)); setSaved(undefined); setFailed(undefined); }} />
      </label>
      <div className="counts">
        <div><span className="kpi-value">{figure(point.flagged)}</span><span>flagged</span></div>
        <div><span className="kpi-value">{figure(point.correct)}</span><span>right</span></div>
        <div><span className="kpi-value">{figure(point.wrong)}</span><span>false alarms</span></div>
        <div><span className="kpi-value">{figure(point.missed)}</span><span>missed</span></div>
      </div>
      <p className="hint">Of the {figure(point.flagged)} rows flagged, {point.flagged ? share(point.correct / point.flagged) : "—"} are right
        (precision); of the {figure(curve.positives)} real cases, {curve.positives ? share(point.correct / curve.positives) : "—"} are found
        (recall). The costs you gave suggest {figure(model.report.threshold?.suggested, 2)}.</p>
      {editable && (
        <div className="actions">
          <button type="button" className="quiet" onClick={save} disabled={value === model.threshold}>Use this threshold</button>
          {saved && <span className="hint" role="status">{saved}</span>}
        </div>
      )}
      {failed && <p className="notice-error" role="alert">{failed}</p>}
    </section>
  );
}
