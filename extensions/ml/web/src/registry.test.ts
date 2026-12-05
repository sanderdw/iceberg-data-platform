import { afterEach, describe, expect, it, vi } from "vitest";
import { fromToolResult, lookup } from "./registry";

afterEach(() => vi.unstubAllGlobals());

const finding = { id: "F-0c0ffe-2", code: "STRONG_PREDICTOR", stage: "data", severity: "high", column: "x",
  evidence: {}, reading: "x predicts the target well." };

describe("findings from the agent's tools", () => {
  it("loads the profile a tool read, once, so a citation of its findings can open", async () => {
    const fetch = vi.fn(async (_path: string) => new Response(JSON.stringify({ findings: [finding] })));
    vi.stubGlobal("fetch", fetch);
    const result = JSON.stringify({ profile: "run-0000000000000000000c0ffe", findings: [{ id: finding.id }] });
    fromToolResult(result);
    fromToolResult(result);
    await vi.waitFor(() => expect(lookup(finding.id)?.reading).toBe(finding.reading));
    expect(fetch).toHaveBeenCalledTimes(1);
    expect(String(fetch.mock.calls[0][0])).toBe("/api/v1/profiles/run-0000000000000000000c0ffe");
  });

  it("waits for a profile that is still running, and ignores results without findings", () => {
    const fetch = vi.fn();
    vi.stubGlobal("fetch", fetch);
    fromToolResult(JSON.stringify({ table: "ns.t", profile: "run-0000000000000000000c0ffd", status: "queued" }));
    fromToolResult("not json");
    fromToolResult(undefined);
    expect(fetch).not.toHaveBeenCalled();
  });
});
