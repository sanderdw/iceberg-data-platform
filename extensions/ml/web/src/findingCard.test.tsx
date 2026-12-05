import { cleanup, render, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { Finding } from "./api";
import { FindingCard, nextStep } from "./components/Findings";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

// The glossary is read once per page, so every test here sees the same one.
const GLOSSARY = { concepts: [], findings: [
  { code: "STRONG_PREDICTOR", meaning: "Check that it is known at the moment of prediction." },
  { code: "CONSTANT_COLUMN", meaning: "The column has one value in every row." }] };
const withGlossary = () => vi.stubGlobal("fetch", vi.fn(async () => new Response(JSON.stringify(GLOSSARY))));

const strong: Finding = {
  id: "F-db247f-3", code: "STRONG_PREDICTOR", stage: "data", severity: "high", column: "Usage_kWh",
  evidence: { measure: "auc", value: 0.94 }, suggestion: { action: "check_timing", column: "Usage_kWh" },
  reading: "Usage_kWh alone predicts the load type well (AUC 0.94).",
};

describe("the finding card", () => {
  it("says the conclusion, its figure, the picture, why it matters and what happens next", async () => {
    withGlossary();
    const { container, getByText } = render(<FindingCard finding={strong} />);
    expect(container.querySelector(".fc-top")?.textContent).toContain("Strong predictor · Usage_kWh");
    expect(container.querySelector(".fc-top")?.textContent).toContain("Look at this");
    expect(container.querySelector(".fc-figure")?.textContent).toBe("0.94 AUC");
    expect(container.querySelector(".fc-headline")?.textContent).toBe(strong.reading);
    expect(container.querySelector(".fc-visual")?.textContent).toContain("How well this column alone predicts");
    expect(container.querySelector(".fv-scale")?.textContent).toContain("guessing");
    await waitFor(() => expect(getByText(/Why it matters:/)).toBeTruthy());
    expect(container.textContent).toContain("What happens next: Check that Usage_kWh is known at the moment you predict.");
    expect(container.querySelector("details.fc-numbers summary")?.textContent).toBe("Show the numbers");
    expect(container.textContent).not.toContain("F-db247f-3");
  });

  it("uses the meaning as the headline when a finding has no reading, and says it once", async () => {
    withGlossary();
    const { container } = render(<FindingCard finding={{ ...strong, code: "CONSTANT_COLUMN", severity: "low",
      reading: undefined, evidence: {}, suggestion: { action: "exclude", column: "plant" } }} />);
    await waitFor(() => expect(container.querySelector(".fc-headline")?.textContent).toBe("The column has one value in every row."));
    expect(container.textContent).not.toContain("Why it matters");
    expect(container.querySelector(".fc-top")?.textContent).toContain("Good to know");
  });

  it("has words for every suggestion the runner makes", () => {
    const actions = ["exclude", "check_timing", "check_leakage", "time_split", "group_split", "metric", "drop_rows",
      "keep_top_levels", "choose_target", "group_classes", "check_grain", "more_rows", "more_signal", "simpler_model",
      "reduce_columns", "longer_search", "read_as_ranking", "keep_current_practice", "retrain", "add_column"];
    for (const action of actions) expect(nextStep({ ...strong, suggestion: { action } }), action).toBeTruthy();
    expect(nextStep({ ...strong, suggestion: { action: "none" } })).toBeUndefined();
  });
});
