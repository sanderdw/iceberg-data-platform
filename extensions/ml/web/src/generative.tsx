import { useAgent, useComponent, useCopilotKit, useDefaultRenderTool, useHumanInTheLoop } from "@copilotkit/react-core/v2";
import { useCallback, useRef } from "react";
import { z } from "zod";
import type { Run } from "./api";
import { FindingById } from "./components/Findings";
import { AskPerson } from "./components/Interview";
import { PlanCard } from "./components/PlanCard";
import { ProfileCard } from "./components/ProfileCard";
import { Comparison, ConceptCard, Threshold } from "./components/Teaching";

const RUN = z.string().regex(/^run-[a-f0-9]{24}$/);
const MODEL = z.string().regex(/^model-[a-f0-9]{24}$/).describe("The model id get_model returned.");
const TOPIC = z.enum(["target", "row", "prediction_time", "costs", "current_practice"]);
// The concept cards of ml/glossary.py; tests/test_glossary.py keeps this list the same.
export const CONCEPTS = ["target", "row", "holdout", "cross_validation", "baseline", "skill", "uncertainty",
  "current_practice", "leakage", "overfitting", "class_imbalance", "metric", "threshold", "precision_recall",
  "calibration", "feature_importance", "contribution", "not_causal", "drift"] as const;

const TOOL_LABELS: Record<string, string> = {
  list_tables: "Looking up the tables you can use", select_table: "Choosing the table and profiling it",
  profile_with_target: "Profiling the table against the target", get_profile: "Reading the profile",
  validate_plan: "Checking the plan", save_plan: "Saving the plan", get_run: "Checking the run",
  get_model: "Reading the model report", score_table: "Scoring the table",
};

// Generative UI: the agent picks a component and an id; the component loads its numbers from the API itself.
export function useGenerativeUI() {
  const { agent } = useAgent({ agentId: "teacher" });
  const { copilotkit } = useCopilotKit();
  // The tool renderers keep the callback they were registered with, so it reads the agent as it is now.
  const current = useRef({ agent, copilotkit });
  current.current = { agent, copilotkit };
  // A training run the person approved has finished: tell the agent, which reads and explains the report.
  const finished = useCallback((run: Run) => {
    const { agent: now, copilotkit: kit } = current.current;
    if (run.status !== "success" || !run.model || now.isRunning) return;
    now.addMessage({ id: crypto.randomUUID(), role: "user",
      content: `The training run ${run.id} finished: model ${run.model}. Explain the report.` });
    kit.runAgent({ agent: now }).catch(() => undefined);
  }, []);

  useHumanInTheLoop({
    name: "ask_person",
    description: "Ask the person one interview question as a form, with the reason it matters. Topics, in order: " +
      "target, row, prediction_time, costs, current_practice. Returns {topic, answer}; the answer may be \"I don't know\".",
    parameters: z.object({
      topic: TOPIC, question: z.string().max(300), reason: z.string().max(300),
      options: z.array(z.string().max(80)).max(6).optional().describe("Short answers to choose from, when they help."),
    }),
    render: AskPerson as never,
  });
  useComponent({
    name: "show_profile",
    description: "Show the profile of the table: its size, the target's classes, the findings of high severity and "
      + "every column with its role. Pass the profile's run id.",
    parameters: z.object({ run: RUN }),
    render: ({ run }: { run?: string }) => <ProfileCard run={run} />,
  });
  useComponent({
    name: "show_finding",
    description: "Show one finding with its meaning and its evidence, by id, when you explain it.",
    parameters: z.object({ finding: z.string().regex(/^F-[a-f0-9]{6}-\d{1,4}$/) }),
    render: ({ finding }: { finding?: string }) => (finding ? <FindingById id={finding} /> : null),
  });
  useComponent({
    name: "show_plan",
    description: "Show a saved plan in plain words, with the person's Approve and train button. Pass the plan id and "
      + "version save_plan returned.",
    parameters: z.object({ plan: z.string().regex(/^plan-[a-f0-9]{24}$/), version: z.number().int().optional() }),
    render: ({ plan, version }: { plan?: string; version?: number }) =>
      <PlanCard plan={plan} version={version} onFinished={finished} />,
  });
  useComponent({
    name: "show_concept",
    description: "Explain a term the first time you use it, with one of the person's findings as the example.",
    parameters: z.object({ concept: z.enum(CONCEPTS), finding: z.string().regex(/^F-[a-f0-9]{6}-\d{1,4}$/).optional() }),
    render: ({ concept, finding }: { concept?: string; finding?: string }) =>
      <ConceptCard concept={concept} finding={finding} />,
  });
  useComponent({
    name: "show_comparison",
    description: "Show the candidates of a model side by side, their scores and the rule that chose one.",
    parameters: z.object({ model: MODEL }),
    render: ({ model }: { model?: string }) => <Comparison model={model} />,
  });
  useComponent({
    name: "show_threshold",
    description: "Show the threshold slider of a yes/no model: per cut-off, the rows flagged, right, false alarms and "
      + "missed, in counts of real test rows.",
    parameters: z.object({ model: MODEL }),
    render: ({ model }: { model?: string }) => <Threshold model={model} />,
  });
  useDefaultRenderTool({
    render: ({ name, status }) => (
      <p className="tool-line">
        <span className="eyebrow">{status === "complete" ? "DONE" : "…"}</span> {TOOL_LABELS[name] ?? name}
      </p>
    ),
  });
}
