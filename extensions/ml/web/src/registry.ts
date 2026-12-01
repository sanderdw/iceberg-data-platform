import { useEffect, useState } from "react";
import type { Finding } from "./api";

// Every finding the page has loaded (from profiles and model reports), by id, so a citation such as
// [F-3a9c1d-4] in the agent's text can show its evidence. Components register what they load.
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
