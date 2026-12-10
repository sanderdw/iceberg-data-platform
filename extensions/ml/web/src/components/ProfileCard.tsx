import { useEffect, useState } from "react";
import { api, figure, share, type Profile } from "../api";
import { remember } from "../registry";
import { FindingCard } from "./Findings";
import { Notice } from "./Icon";

// show_profile: the table as machine learning sees it. Loads the profile by its id; the numbers come from the API.
const ROLES: Record<string, string> = {
  feature: "input", target: "target", identifier: "identifier · left out", constant: "constant · left out",
  mostly_missing: "mostly missing · left out", text: "free text · left out", leakage: "leaks the answer · left out",
  known_after: "known only afterwards · left out", entity: "entity · for the split", unsupported: "not supported",
};

export function useProfile(id?: string) {
  const [profile, setProfile] = useState<Profile>();
  const [error, setError] = useState<string>();
  useEffect(() => {
    if (!id || !/^run-[a-f0-9]{24}$/.test(id)) return;
    let live = true;
    setError(undefined);
    const load = (wait: number) => api<Profile>(`/api/v1/profiles/${id}?wait=${wait}`).then((found) => {
      if (!live) return;
      setProfile(found);
      remember(found.findings);
      if (found.run.status === "queued" || found.run.status === "running") void load(30);
    }, (e: Error) => live && setError(e.message));
    void load(10);
    return () => { live = false; };
  }, [id]);
  return { profile, error };
}

export function ProfileCard({ profile: id }: { profile?: string }) {
  const { profile, error } = useProfile(id);
  if (error) return <section className="gen-card problem"><Notice error>{error}</Notice></section>;
  if (profile && !profile.table && profile.run.error) return <section className="gen-card problem"><Notice error>{profile.run.error}</Notice></section>;
  if (!profile || !profile.table) {
    const waiting = profile?.run.status === "queued";
    return <section className="gen-card"><p className="loading">{waiting ? "Waiting to profile the table…" : "Profiling the table…"}</p></section>;
  }
  const high = profile.findings.filter((f) => f.severity === "high");
  return (
    <section className="gen-card profile" aria-label="Profile">
      <h3 className="gen-title">Your data as machine learning sees it</h3>
      <div className="facts">
        <span><strong>{figure(profile.table.rows)}</strong> rows</span>
        <span><strong>{profile.table.columns}</strong> columns</span>
        {profile.table.sampled && <span>profiled on {figure(profile.table.rowsProfiled)} rows</span>}
        {profile.target && <span>target <code>{profile.target.name}</code> · {profile.target.problem ?? "unusable"}</span>}
      </div>
      {profile.target?.classes && (
        <div className="chips">
          {profile.target.classes.map((c) => <span key={c.value} className="chip">{c.value} · {share(c.share)}</span>)}
        </div>
      )}
      {high.map((f) => <FindingCard key={f.id} finding={f} />)}
      <details>
        <summary>Every column ({profile.columns.length})</summary>
        <div className="table-scroll">
          <table>
            <thead><tr><th>Column</th><th>Kind</th><th>Role</th><th className="number">Missing</th>
              <th className="number">Distinct</th><th className="number">Relation</th></tr></thead>
            <tbody>
              {profile.columns.map((c) => (
                <tr key={c.name}>
                  <td><code>{c.name}</code></td><td>{c.kind}</td><td>{ROLES[c.role] ?? c.role}</td>
                  <td className="number">{share(c.missing)}</td><td className="number">{figure(c.distinct)}</td>
                  <td className="number">{c.relation ? `${c.relation.measure} ${figure(c.relation.value)}` : "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
      {profile.findings.length > high.length && (
        <details>
          <summary>Other findings ({profile.findings.length - high.length})</summary>
          {profile.findings.filter((f) => f.severity !== "high").map((f) => <FindingCard key={f.id} finding={f} compact />)}
        </details>
      )}
    </section>
  );
}
