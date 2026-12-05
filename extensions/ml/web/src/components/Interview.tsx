import { useState } from "react";

// ask_person: one interview question as a small form, with the reason it is asked. The answer goes back to the
// agent with its topic, so it is stored per topic with the plan.
export const TOPICS: Record<string, string> = {
  target: "What to predict", row: "What one row is", prediction_time: "The moment of prediction",
  costs: "Which mistake costs more", current_practice: "How it is decided today",
};

type Args = { topic?: string; question?: string; reason?: string; options?: string[] };

export function AskPerson({ args, status, respond, result }: {
  args: Partial<Args>; status: string; respond?: (value: unknown) => Promise<void>; result?: unknown;
}) {
  const [answer, setAnswer] = useState("");
  const [sent, setSent] = useState(false);
  const topic = args.topic ?? "";
  const done = status === "complete" || sent;
  const given = typeof result === "string" ? safeAnswer(result) : (result as { answer?: string } | undefined)?.answer;
  const send = async (value: string) => {
    if (!respond || !value.trim()) return;
    setSent(true);
    await respond({ topic, answer: value.trim() });
  };
  return (
    <section className="gen-card interview" aria-label={TOPICS[topic] ?? "Question"}>
      <p className="eyebrow">{TOPICS[topic] ?? "Question"}</p>
      <h3>{args.question ?? "…"}</h3>
      {args.reason && <p className="hint">Why it matters: {args.reason}</p>}
      {done ? (
        <p className="answer">{given ?? answer}</p>
      ) : (
        <form onSubmit={(e) => { e.preventDefault(); void send(answer); }}>
          {args.options?.length ? (
            <div className="chips">
              {args.options.map((option) => (
                <button type="button" key={option} className="button quiet small" disabled={!respond}
                  onClick={() => void send(option)}>{option}</button>
              ))}
            </div>
          ) : null}
          <div className="answer-row">
            <input className="input" aria-label="Your answer" value={answer} onChange={(e) => setAnswer(e.target.value)}
              placeholder={args.options?.length ? "Or say it in your own words" : "Your answer"} disabled={!respond} />
            <button type="submit" className="button" disabled={!respond || !answer.trim()}>Answer</button>
          </div>
          <button type="button" className="button ghost" disabled={!respond} onClick={() => void send("I don't know")}>
            I don't know
          </button>
        </form>
      )}
    </section>
  );
}

function safeAnswer(text: string): string {
  try {
    const parsed = JSON.parse(text);
    return typeof parsed === "object" && parsed ? String(parsed.answer ?? text) : String(parsed);
  } catch {
    return text;
  }
}
