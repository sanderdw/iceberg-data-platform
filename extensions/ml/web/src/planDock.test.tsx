import { cleanup, fireEvent, render, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { splitCitations } from "./citations";
import { PlanCard } from "./components/PlanCard";
import { elapsed, PlanDockView, stages } from "./components/PlanDock";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const PLAN = "plan-" + "c".repeat(24);
const RUN = "run-" + "d".repeat(24);
const MODEL = "model-" + "e".repeat(24);
function plan(role = "writer", lastRun: unknown = null) {
  return { id: PLAN, name: "Load type", version: 2, role, lastRun, latestModel: null,
    document: { problem: "classification", target: "Load_Type", features: { include: ["Usage_kWh", "NSM"], exclude: [] },
      keys: [], split: { kind: "time", column: "date", test: 0.2 }, candidates: ["baseline", "linear", "xgboost"],
      search: { minutes: 5 }, metric: "accuracy" } };
}
function run(status: string, extra: Record<string, unknown> = {}) {
  return { id: RUN, kind: "train", status, plan: PLAN, planVersion: 2, model: status === "success" ? MODEL : null,
    createdAt: "2026-12-02T20:00:00Z", startedAt: "2026-12-02T20:00:01Z", finishedAt: status === "running" ? null : "2026-12-02T20:01:05Z",
    summary: {}, error: null, ...extra };
}
const LOG = ["[0m00s] Reading energy.steel", "[0m02s] Read 35,040 of 35,040 rows",
  "[0m03s] Training part 28,032 rows, test part 7,008 rows, 9 inputs", "[0m09s] Linear model: accuracy 0.81"];

// Answers the dock's calls; `runs` are the successive answers to GET /runs/{id}.
function server(found: unknown, runs: unknown[] = [], lines = LOG) {
  const calls: { url: string; method: string }[] = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string, init: RequestInit = {}) => {
    calls.push({ url, method: init.method ?? "GET" });
    const body = url.endsWith("/train") ? run("queued") : url.includes("/logs") ? { run: RUN, status: "running", lines }
      : url.includes("/runs/") ? (runs.length > 1 ? runs.shift() : runs[0]) : found;
    return new Response(JSON.stringify(body), { status: 200 });
  }));
  return calls;
}

describe("the run's stages", () => {
  it("follows the runner's log lines in plain words", () => {
    const found = stages(LOG, "running");
    expect(found.map((s) => s.state)).toEqual(["done", "done", "done", "active", "pending", "pending"]);
    expect(found[0].detail).toBe("35,040 rows");
    expect(found[1].detail).toBe("28,032 to learn from, 7,008 to test on");
    expect(found[3].label).toBe("Searching for the best gradient boosting settings");
  });

  it("marks every stage done when the run succeeded, and the stage it stopped in when it failed", () => {
    expect(stages([...LOG, "[1m00s] XGBoost: 40 trials, best accuracy 0.9", "[1m02s] Done: xgboost chosen"], "success")
      .every((s) => s.state === "done")).toBe(true);
    expect(stages(LOG.slice(0, 2), "failed").map((s) => s.state)).toEqual(["done", "failed", "pending", "pending", "pending", "pending"]);
    expect(stages([], "running")[0].state).toBe("active");
  });

  it("says how long a run took", () => {
    expect(elapsed("2026-12-02T20:00:01Z", "2026-12-02T20:01:05Z")).toBe("1m 04s");
    expect(elapsed("2026-12-02T20:00:01Z", null, Date.parse("2026-12-02T20:00:31Z"))).toBe("30s");
  });
});

describe("the plan dock", () => {
  it("shows nothing before there is a plan", () => {
    const { container } = render(<PlanDockView />);
    expect(container.innerHTML).toBe("");
  });

  it("gives a writer the Approve button and a reader the hint", async () => {
    server(plan());
    const { findByRole } = render(<PlanDockView plan={PLAN} version={2} />);
    expect((await findByRole("button", { name: "Approve and train" }))).toBeTruthy();
    cleanup();
    server(plan("reader"));
    const { findByText, queryByRole } = render(<PlanDockView plan={PLAN} version={2} />);
    await findByText("A writer of the team approves the plan.");
    expect(queryByRole("button", { name: "Approve and train" })).toBeNull();
  });

  it("follows the run it started and tells the agent once when it finishes", async () => {
    const calls = server(plan(), [run("running"), run("success")]);
    const finished = vi.fn();
    const { findByRole, container } = render(<PlanDockView plan={PLAN} version={2} onFinished={finished} />);
    fireEvent.click(await findByRole("button", { name: "Approve and train" }));
    const status = () => container.querySelector(".run-status")?.textContent ?? "";
    await waitFor(() => expect(status()).toMatch(/Training run · Running/));
    // Only the step is a live region; the time, which changes every second, is not.
    expect(container.querySelector(".run-status")?.getAttribute("role")).toBeNull();
    expect(container.querySelector(".run-words")?.getAttribute("role")).toBe("status");
    // A bar and one line with the step it is in; every step opens on request.
    expect(container.querySelectorAll(".progress-segments > .done")).toHaveLength(3);
    expect(container.querySelectorAll(".progress-segments > .current")).toHaveLength(1);
    expect(container.querySelector(".run-words")?.textContent).toMatch(/gradient boosting settings \(step 4 of 6\)/);
    expect(container.querySelector(".dock-stages")).toBeNull();
    fireEvent.click(await findByRole("button", { name: "Steps" }));
    expect(container.querySelector(".stage-active")?.textContent).toContain("gradient boosting");
    await waitFor(() => expect(status()).toMatch(/Training run · Done/), { timeout: 4000 });
    expect((await findByRole("link", { name: "Open the report" })).getAttribute("href")).toBe(`#/models/${MODEL}`);
    await new Promise((r) => setTimeout(r, 50));
    expect(finished).toHaveBeenCalledTimes(1);
    expect(calls.some((c) => c.method === "POST" && c.url.endsWith(`/plans/${PLAN}/train`))).toBe(true);
  });

  it("picks up a run that is still going and lets a writer cancel it", async () => {
    const calls = server(plan("writer", run("running")), [run("running")]);
    const { findByRole } = render(<PlanDockView plan={PLAN} version={2} />);
    fireEvent.click(await findByRole("button", { name: "Cancel training" }));
    await waitFor(() => expect(calls.some((c) => c.method === "POST" && c.url.endsWith(`/runs/${RUN}/cancel`))).toBe(true));
  });

  it("says why a run stopped and lets the plan be approved again", async () => {
    server(plan("writer", run("failed", { error: "Load_Type has 3 possible answers." })), [run("failed", { error: "Load_Type has 3 possible answers." })]);
    const finished = vi.fn();
    const { findByRole } = render(<PlanDockView plan={PLAN} version={2} onFinished={finished} />);
    // A run that had already failed is not followed: the plan can be approved again.
    expect(await findByRole("button", { name: "Approve and train" })).toBeTruthy();
    cleanup();
    server(plan(), [run("running"), run("failed", { error: "Load_Type has 3 possible answers." })]);
    const second = render(<PlanDockView plan={PLAN} version={2} onFinished={finished} />);
    fireEvent.click(await second.findByRole("button", { name: "Approve and train" }));
    await second.findByText("Load_Type has 3 possible answers.", undefined, { timeout: 4000 });
    expect(await second.findByRole("button", { name: "Approve and train again" })).toBeTruthy();
    // The dock reports every run it saw end; only a successful one is news for the agent (useTellFinished).
    expect(finished).toHaveBeenCalledTimes(1);
    expect(finished.mock.calls[0][0].status).toBe("failed");
  });
});

describe("the plan card", () => {
  it("has no button of its own and points to the dock", async () => {
    server(plan());
    const { findByLabelText, queryByRole } = render(<PlanCard plan={PLAN} version={2} current={{ plan: PLAN, version: 2 }} />);
    const card = await findByLabelText("Plan");
    expect(queryByRole("button")).toBeNull();
    expect(card.textContent).toContain("Approve it with the button next to the conversation");
  });

  it("says when it shows an older version than the dock", async () => {
    server(plan());
    const { findByText } = render(<PlanCard plan={PLAN} version={1} current={{ plan: PLAN, version: 2 }} />);
    expect(await findByText(/This is an older version/)).toBeTruthy();
  });
});

describe("citations written another way", () => {
  it("turn ids in parentheses, after 'finding' or bare into chips, without showing an id", () => {
    expect(splitCitations("Usage is strong (F-db247f-3).")).toEqual([{ text: "Usage is strong.", cites: ["F-db247f-3"] }]);
    expect(splitCitations("As finding F-db247f-3 shows, it leaks.")).toEqual(
      [{ text: "As the finding below shows, it leaks.", cites: ["F-db247f-3"] }]);
    expect(splitCitations("See F-db247f-1 and F-db247f-2 for that.")).toEqual(
      [{ text: "See the findings below for that.", cites: ["F-db247f-1", "F-db247f-2"] }]);
    expect(splitCitations("- F-db247f-1: the table has 35,040 rows.\n- F-db247f-2: it has a time order")).toEqual(
      [{ text: "- the table has 35,040 rows.\n- it has a time order", cites: ["F-db247f-1", "F-db247f-2"] }]);
    expect(splitCitations("No finding here.")).toEqual([{ text: "No finding here.", cites: [] }]);
  });

  it("keep a code block with a blank line in one piece", () => {
    const code = "```python\nx = 1\n\ny = 2\n```";
    expect(splitCitations(`It leaks [F-db247f-3].\n\n${code}\n\nThe end.`)).toEqual([
      { text: "It leaks.", cites: ["F-db247f-3"] },
      { text: code, cites: [] },
      { text: "The end.", cites: [] },
    ]);
  });
});
