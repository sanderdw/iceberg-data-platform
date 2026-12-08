import { cleanup, fireEvent, render, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { splitCitations } from "./citations";
import { EvidenceGroup, FindingChip } from "./components/Findings";
import { AskPerson } from "./components/Interview";
import { PlanCard } from "./components/PlanCard";
import { Threshold } from "./components/Teaching";
import { remember } from "./registry";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

describe("citations", () => {
  it("splits paragraphs and takes the markers out", () => {
    const parts = splitCitations("cancel_date gives the answer away [F-abc123-4].\n\nShall we go on?\n\nBoth [F-abc123-4, F-abc123-9] hold.");
    expect(parts).toEqual([
      { text: "cancel_date gives the answer away.", cites: ["F-abc123-4"] },
      { text: "Shall we go on?", cites: [] },
      { text: "Both hold.", cites: ["F-abc123-4", "F-abc123-9"] },
    ]);
  });

  it("shows a cited finding's evidence on request", () => {
    remember([{ id: "F-abc123-4", code: "LEAKAGE_SUSPECT", stage: "data", severity: "high", column: "cancel_date",
      evidence: { measure: "auc", value: 0.9991 }, suggestion: null,
      reading: "cancel_date alone predicts the target almost perfectly. It is left out." }]);
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ concepts: [], findings: [] }))));
    const { getByRole, container } = render(<FindingChip id="F-abc123-4" />);
    const chip = getByRole("button");
    expect(chip.textContent).toContain("Leakage suspect");
    expect(chip.textContent).toContain("cancel_date");
    fireEvent.click(chip);
    expect(container.textContent).toContain("0.9991");
    // What the code concluded, in words, under the citation.
    expect(container.querySelector("p.reading")?.textContent).toContain("It is left out.");
    // The person sees the finding's name, never its id.
    expect(container.textContent).not.toContain("F-abc123-4");
  });

  it("opens a unified Bento evidence card for multi-finding citations", () => {
    remember([
      {
        id: "F-aaa111-1", code: "TABLE_SUMMARY", stage: "data", severity: "info", column: null,
        evidence: { rows: 4320, columns: 15, rowsProfiled: 4320, clear: ["LEAKAGE_SUSPECT", "DUPLICATE_ROWS"] },
        suggestion: null,
      },
      {
        id: "F-aaa111-2", code: "TIME_COLUMN", stage: "data", severity: "medium", column: "timestamp",
        evidence: { from: "2024-03-01T00:00:00Z", to: "2024-04-14T23:45:00Z", spanDays: 44.99 },
        suggestion: null,
      },
    ]);
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify({ concepts: [], findings: [] }))));
    const { getByRole, container } = render(<EvidenceGroup ids={["F-aaa111-1", "F-aaa111-2"]} />);
    const overviewBtn = getByRole("button", { name: /Overview \(2\)/ });
    fireEvent.click(overviewBtn);
    expect(container.querySelectorAll(".bento-tile").length).toBe(2);
    expect(container.textContent).toContain("4,320");
    expect(container.textContent).toContain("No leakage");
    expect(container.textContent).toContain("45 days");
    // Switch to individual finding tab
    // Tabs name the finding, never its id.
    expect(container.textContent).not.toMatch(/F-aaa111/);
    fireEvent.click(getByRole("button", { name: "Time order · timestamp" }));
    expect(container.querySelector(".bento-tile")).toBeNull();
    expect(container.textContent).toContain("Time order");
  });
});

describe("the interview", () => {
  it("answers with the topic", async () => {
    const respond = vi.fn(async () => undefined);
    const { getByLabelText, getByRole } = render(<AskPerson status="executing" respond={respond}
      args={{ topic: "target", question: "What do you want to know in advance?", reason: "It decides the target." }} />);
    fireEvent.change(getByLabelText("Your answer"), { target: { value: "churned" } });
    fireEvent.click(getByRole("button", { name: "Answer" }));
    await waitFor(() => expect(respond).toHaveBeenCalledWith({ topic: "target", answer: "churned" }));
  });
});

describe("the threshold slider", () => {
  it("counts real test rows at every cut-off and saves the chosen one", async () => {
    const points = Array.from({ length: 101 }, (_, i) => ({ threshold: i / 100, flagged: 100 - i, correct: Math.round((100 - i) / 2),
      wrong: 100 - i - Math.round((100 - i) / 2), missed: 50 - Math.round((100 - i) / 2) }));
    const model = { id: "model-" + "a".repeat(24), verdict: "usable", threshold: 0.3, findings: [],
      report: { threshold: { suggested: 0.3, costs: { falsePositive: 1, falseNegative: 4 }, curve: { rows: 100, positives: 50, points } } } };
    const calls: { url: string; method: string }[] = [];
    vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
      calls.push({ url, method: init.method ?? "GET" });
      return new Response(JSON.stringify(model), { status: 200 });
    }));
    const { findByText, getByLabelText, getByRole, container } = render(<Threshold model={model.id} />);
    await findByText("flagged");
    expect(container.querySelector(".counts")?.textContent).toContain("70");
    fireEvent.change(getByLabelText("Cut-off"), { target: { value: "0.6" } });
    expect(container.querySelector(".counts")?.textContent).toContain("40");
    fireEvent.click(getByRole("button", { name: "Use this threshold" }));
    await waitFor(() => expect(calls.some((c) => c.method === "PUT" && c.url.endsWith("/threshold"))).toBe(true));
  });

  it("says so when saving fails, and never that it saved", async () => {
    const points = [0.3, 0.6].map((threshold) => ({ threshold, flagged: 10, correct: 5, wrong: 5, missed: 5 }));
    const model = { id: "model-" + "a".repeat(24), verdict: "usable", threshold: 0.3, findings: [],
      report: { threshold: { suggested: 0.3, costs: { falsePositive: 1, falseNegative: 4 }, curve: { rows: 100, positives: 50, points } } } };
    vi.stubGlobal("fetch", vi.fn(async (_url: string, init: RequestInit = {}) => init.method === "PUT"
      ? new Response(JSON.stringify({ error: "Only a writer of the team can change this." }), { status: 403 })
      : new Response(JSON.stringify(model), { status: 200 })));
    const { findByText, findByRole, getByLabelText, getByRole, container } = render(<Threshold model={model.id} />);
    await findByText("flagged");
    fireEvent.change(getByLabelText("Cut-off"), { target: { value: "0.6" } });
    fireEvent.click(getByRole("button", { name: "Use this threshold" }));
    expect((await findByRole("alert")).textContent).toBe("Only a writer of the team can change this.");
    expect(container.textContent).not.toContain("Saved");
  });
});

describe("plan card wrapping", () => {
  it("wraps feature columns in code-list containers and keeps actions grouped", async () => {
    const planId = "plan-" + "b".repeat(24);
    const cols = Array.from({ length: 14 }, (_, i) => `feature_column_${i}`);
    const plan = {
      id: planId,
      name: "Load forecast",
      version: 1,
      role: "writer",
      document: {
        problem: "regression",
        target: "load_mw",
        features: { include: cols, exclude: [{ column: "ignored_col" }] },
        keys: ["timestamp"],
        split: { kind: "time", column: "timestamp", test: 0.2 },
        candidates: ["baseline", "linear", "xgboost"],
        search: { minutes: 5 },
        metric: "mae",
      },
    };
    vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(plan), { status: 200 })));
    const { findByLabelText } = render(<PlanCard plan={planId} version={1} />);
    const card = await findByLabelText("Plan");
    const lists = card.querySelectorAll(".code-list");
    expect(lists.length).toBe(2);
    expect(lists[0].querySelectorAll("code").length).toBe(14);
    expect(lists[1].querySelectorAll("code").length).toBe(1);
  });
});
