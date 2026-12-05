import { useEffect, useState } from "react";
import { api, type Finding } from "./api";

// Every finding the page has loaded (from profiles and model reports), by id, so a citation such as
// [F-3a9c1d-4] in the agent's text can show its evidence. Components register what they load, and so does
// every agent tool that read a profile or a model report (`fromToolResult`), shown as a card or not.
const findings = new Map<string, Finding>();
const listeners = new Set<() => void>();

export function remember(items: Finding[] | undefined) {
  if (!items?.length) return;
  for (const item of items) findings.set(item.id, item);
  for (const listener of listeners) listener();
}

export function lookup(id: string): Finding | undefined {
  return findings.get(id);
}

export function useFinding(id: string): Finding | undefined {
  const [, setVersion] = useState(0);
  useEffect(() => {
    const changed = () => setVersion((v) => v + 1);
    listeners.add(changed);
    return () => { listeners.delete(changed); };
  }, []);
  return findings.get(id);
}

export function useFindings(ids: string[]): (Finding | undefined)[] {
  const [, setVersion] = useState(0);
  useEffect(() => {
    const changed = () => setVersion((v) => v + 1);
    listeners.add(changed);
    return () => { listeners.delete(changed); };
  }, []);
  return ids.map((id) => findings.get(id));
}

// The profiles and model reports already asked for, so a tool result read again on every render loads once.
const asked = new Set<string>();

// An agent tool's result names the profile or model report it read, with its findings when it is complete:
// load that one, so the findings the agent cites from it can open on the page.
export function fromToolResult(result: string | undefined) {
  let found: unknown;
  try {
    found = JSON.parse(result ?? "");
  } catch {
    return;
  }
  if (!found || typeof found !== "object" || !Array.isArray((found as { findings?: unknown }).findings)) return;
  const { profile, model } = found as { profile?: unknown; model?: unknown };
  const path = typeof profile === "string" && /^run-[a-f0-9]{24}$/.test(profile) ? `/api/v1/profiles/${profile}`
    : typeof model === "string" && /^model-[a-f0-9]{24}$/.test(model) ? `/api/v1/models/${model}` : undefined;
  if (!path || asked.has(path)) return;
  asked.add(path);
  api<{ findings?: Finding[] }>(path).then((loaded) => remember(loaded.findings), () => asked.delete(path));
}
