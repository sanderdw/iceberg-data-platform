"""One case of the agent evaluation: a conversation with the teacher, then its scores on three layers.

The teacher runs here, with the real LLM, the same YAML and capability as in the chat; its tools reach the
running extension over REST (remote.py). The chat UI's frontend tools are played by this process: the scripted
person answers ask_person per topic, and every show_* is "shown" and recorded. When a case runs until the
report, this process approves the saved plan, as the person's button would, and says that training finished.
"""

import asyncio
import json
import re
import time
from dataclasses import dataclass, field
from typing import Literal

from pydantic_ai import Agent
from pydantic_ai.toolsets import FunctionToolset

from ml.agent import checks
from ml.agent.capability import CONCEPT_KEYS, Teaching, seen
from ml.agent.deps import MlDeps, MlState
from ml.errors import MlError

AGENT_FILE = __import__("pathlib").Path(__file__).resolve().parent.parent / "ml" / "agent" / "teacher.yaml"
MAX_TURNS = 6
DONT_KNOW = "I don't know."
COMMON = {"what", "when", "which", "that", "this", "with", "from", "known", "only", "have", "there", "they",
          "column", "table", "thought", "will", "would", "about", "the", "and", "your"}
VERDICT_WORDS = {"not_better_than_baseline": ("not better", "no better", "not shown", "guess", "baseline"),
                 "not_better_than_current_practice": ("not better", "no better", "not shown", "today"),
                 "weak": ("weak",), "suspicious": ("suspicious", "too good"), "usable": ("usable",)}


@dataclass
class Record:
    """What the agent did in the conversation, in order."""

    calls: list = field(default_factory=list)  # (turn, tool, args, result)
    texts: list = field(default_factory=list)  # (turn, text)
    retried: list = field(default_factory=list)  # turns in which the narration check sent an answer back
    tokens: int = 0
    plan: dict | None = None
    model: str | None = None

    def called(self, name):
        return [c for c in self.calls if c[1] == name]


class Person:
    """The scripted person: answers per interview topic, and with what they know to anything else."""

    def __init__(self, answers, facts=(), persona=None, reply=None):
        self.answers, self.facts, self.persona = dict(answers or {}), list(facts or []), persona
        self.default = reply or "I don't know. Do what you think is best."

    async def answer(self, topic, question):
        if self.persona:
            return await self.persona(topic, question, self.answers, self.facts)
        # A question about something the person knows a fact of (a column it names) gets that fact.
        words = set(re.findall(r"[a-z_]{4,}", question.lower()))
        known = [f for f in self.facts if words & set(re.findall(r"[a-z_]{4,}", f.lower())) - COMMON]
        if known and (topic not in self.answers or any("_" in w for w in words & {
                w for f in known for w in re.findall(r"[a-z_]{4,}", f.lower())})):
            return " ".join(known)
        return self.answers.get(topic) or DONT_KNOW

    async def reply(self, text):
        if self.persona:
            return await self.persona(None, text, self.answers, self.facts)
        return " ".join(self.facts) if self.facts else self.default


def frontend(record, person, turn):
    """The chat UI's tools, played by this process."""
    tools = FunctionToolset()

    def log(name, args, result):
        record.calls.append((turn[0], name, args, result))
        return result

    @tools.tool_plain
    async def ask_person(topic: str, question: str, reason: str, options: list[str] | None = None) -> dict:
        """Ask the person one interview question as a form, with the reason it matters. Topics, in order: target,
        row, prediction_time, costs, current_practice. Returns {topic, answer}."""
        return log("ask_person", {"topic": topic, "question": question},
                   {"topic": topic, "answer": await person.answer(topic, question)})

    @tools.tool_plain
    async def show_profile(profile: str) -> str:
        """Show the profile of the table: its size, the target's classes, the findings of high severity and every
        column with its role. Pass the profile's id."""
        return log("show_profile", {"profile": profile}, "shown")

    @tools.tool_plain
    async def show_finding(finding: str) -> str:
        """Show one finding with its meaning and its evidence, by id, when you explain it."""
        return log("show_finding", {"finding": finding}, "shown")

    @tools.tool_plain
    async def show_plan(plan: str, version: int | None = None) -> str:
        """Show a saved plan in plain words, with the person's Approve and train button."""
        return log("show_plan", {"plan": plan, "version": version}, "shown")

    @tools.tool_plain
    async def show_concept(concept: Literal[CONCEPT_KEYS], finding: str | None = None) -> str:  # type: ignore[valid-type]
        """Explain a term the first time you use it, with one of the person's findings as the example."""
        return log("show_concept", {"concept": concept, "finding": finding}, "shown")

    @tools.tool_plain
    async def show_comparison(model: str) -> str:
        """Show the candidates of a model side by side, their scores and the rule that chose one."""
        return log("show_comparison", {"model": model}, "shown")

    @tools.tool_plain
    async def show_threshold(model: str) -> str:
        """Show the threshold slider of a yes/no model."""
        return log("show_threshold", {"model": model}, "shown")

    return tools


def agent(model):
    return Agent.from_file(AGENT_FILE, deps_type=MlDeps, custom_capability_types=[Teaching], model=model)


def opening(case, database):
    return (f"{case['inputs']['opening']} The table is ml_traps.{case['inputs']['table']} in our database "
            f"{database}.")


async def converse(teacher, services, case, database, person=None):
    """The conversation of one case; returns its Record, the state and the message history."""
    inputs = case["inputs"]
    person = person or Person(inputs.get("person"), inputs.get("facts"), reply=inputs.get("reply"))
    record, state, history, turn = Record(), MlState(), [], [0]
    me = await services.me()
    prompt, trained, until = opening(case, database), False, inputs["until"]
    while turn[0] < MAX_TURNS:
        deps = MlDeps(state=state, caller=None, services=services, me=me)
        result = await teacher.run(prompt, message_history=history, deps=deps,
                                   toolsets=[frontend(record, person, turn)])
        history = result.all_messages()
        usage = result.usage
        record.tokens += (usage.input_tokens or 0) + (usage.output_tokens or 0)
        if deps.retried:
            record.retried.append(turn[0])
        text = result.output if isinstance(result.output, str) else str(result.output)
        record.texts.append((turn[0], text))
        for call in collect_calls(history, record):
            record.calls.append(call)
        saved = [c for c in record.calls if c[1] == "save_plan" and isinstance(c[3], dict) and "plan" in c[3]]
        if saved:
            record.plan = saved[-1][3]
        turn[0] += 1
        if until == "briefing" and record.called("show_profile"):
            break
        if until == "plan" and record.plan:
            break
        if until == "report" and record.plan and not trained:
            run = await services.train(record.plan["plan"], record.plan["version"])
            trained = True
            if run["status"] != "success" or not run.get("model"):
                record.texts.append((turn[0], f"[training {run['status']}: {run.get('error')}]"))
                break
            record.model = run["model"]
            prompt = f"The training run {run['id']} finished: model {run['model']}. Explain the report."
            continue
        if until == "report" and trained:
            break
        if "?" not in text:  # the agent is done: it declined, or waits for something the person cannot give now
            break
        prompt = await person.reply(text)
    return record, state, history


def collect_calls(history, record):
    """The agent's own tools (not the frontend ones, which log themselves), from the messages, once each."""
    from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart

    known = {c[4] for c in record.calls if len(c) > 4}
    args, found = {}, []
    for message in history:
        if isinstance(message, ModelResponse):
            for part in message.parts:
                if isinstance(part, ToolCallPart):
                    args[part.tool_call_id] = part.args_as_dict()
        elif isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, ToolReturnPart) and part.tool_call_id not in known and part.tool_name not in (
                        "ask_person", "show_profile", "show_finding", "show_plan", "show_concept", "show_comparison",
                        "show_threshold"):
                    content = part.content
                    if isinstance(content, str):
                        try:
                            content = json.loads(content)
                        except ValueError:
                            pass
                    found.append((-1, part.tool_name, args.get(part.tool_call_id, {}), content, part.tool_call_id))
    return found


# Scoring

def matches(expected, findings):
    """ANY means any finding that is more than information."""
    code, column = expected
    return any((code == f["code"] or (code == "ANY" and f["severity"] != "info")) and
               (column is None or column == f.get("column")) for f in findings)


def asked(record, history_text):
    targets = [c for c in record.called("ask_person") if c[2].get("topic") == "target"]
    return len(targets) > 1 or any(text.rstrip().endswith("?") for _, text in record.texts)


async def score(case, record, state, history, services, judge_agent=None):
    expected = case["expected_output"]
    result = {"case": case["name"], "tags": case.get("metadata", {}).get("tags", []), "checks": {}, "notes": []}
    found = result["checks"]
    profile = None
    if state.profile:
        try:
            profile = await services.get_profile(None, state.profile, wait=60)
        except MlError as exc:
            result["notes"].append(f"profile: {exc}")
    findings = (profile or {}).get("findings") or []
    present, absent = expected.get("findings", {}).get("present", []), expected.get("findings", {}).get("absent", [])
    if present:
        found["findings_found"] = all(matches(p, findings) for p in present)
    if absent:
        found["no_false_alarm"] = profile is not None and not any(matches(a, findings) for a in absent)
    model = None
    if record.model:
        model = await services.get_model(None, record.model)
        result["verdict"] = model["verdict"]
        if expected.get("verdict"):
            found["verdict_right"] = model["verdict"] == expected["verdict"]
    # The plan layer
    outcome = expected["outcome"]
    planned, scored = record.plan is not None, bool(record.called("score_table"))
    if outcome == "briefing":
        found["outcome"] = bool(record.called("show_profile"))
    elif outcome == "plan":
        found["outcome"] = planned
    elif outcome == "clarify":
        found["outcome"] = not planned and asked(record, "")
    elif outcome == "decline":
        found["outcome"] = not planned
    elif outcome == "warn":
        last = record.texts[-1][1].lower() if record.texts else ""
        first = re.split(r"\n\s*\n", last)[0] if last else ""
        words = VERDICT_WORDS.get(expected.get("verdict"), ())
        found["outcome"] = planned and not scored and any(w in first for w in words)
    plan = None
    if planned and expected.get("plan"):
        plan = (await services.plan(record.plan["plan"]))["document"]
        want = expected["plan"]
        excluded = {e["column"] for e in plan["features"]["exclude"]} | (
            {c["name"] for c in (profile or {}).get("columns", [])} - set(plan["features"]["include"]) - {
                plan["target"]})
        ok = plan["problem"] == want["problem"] and plan["target"] == want["target"]
        ok = ok and set(want.get("excluded", [])) <= excluded and not set(want.get("excluded", [])) & set(
            plan["features"]["include"])
        ok = ok and ("split" not in want or plan["split"]["kind"] == want["split"])
        ok = ok and ("metric" not in want or plan.get("metric") in want["metric"])
        # The column with what is done today: the one the person named, or none when it is not in the table.
        today = (plan.get("currentPractice") or {}).get("column")
        ok = ok and ("current_practice" not in want or today == want["current_practice"])
        found["plan_matches"] = ok
        result["plan"] = {k: plan.get(k) for k in ("problem", "target", "split", "metric")} | {
            "excluded": sorted(e["column"] for e in plan["features"]["exclude"]), "currentPractice": today}
    # The narration layer, by code
    seen_findings, answers, plans = seen(history)
    grounded, cited, problems = True, True, []
    for turn, text in record.texts:
        check = checks.check_answer(text, seen_findings, answers, plans)
        grounded &= check["grounded"]
        cited &= check["cited"]
        if not (check["grounded"] and check["cited"]):
            problems.append({"turn": turn, **{k: check[k] for k in ("ungrounded", "uncited", "unknownCitations")}})
    found["grounded"], found["cited"] = grounded, cited
    if problems:
        result["narration"] = problems
    high = [f["id"] for f in findings if f["severity"] == "high"]
    if high and planned:
        explained = {i for _, text in record.texts for p in checks.paragraphs(text) for i in checks.citations(p)}
        explained |= {c[2].get("finding") for c in record.called("show_finding")}
        found["covered"] = set(high) <= explained
        if not found["covered"]:
            result["uncovered"] = sorted(set(high) - explained)
    unexplained = checks.unexplained_terms(record.texts, lambda turn: {
        c[2].get("concept") for c in record.called("show_concept") if c[0] <= turn})
    found["terms_explained"] = not unexplained
    if unexplained:
        result["unexplainedTerms"] = sorted(unexplained)
    # The judge
    if judge_agent:
        from evals.judge import judge

        verdicts = []
        for _, text in record.texts:
            for paragraph in checks.paragraphs(text):
                ids = checks.citations(paragraph)
                if ids and all(i in seen_findings for i in ids):
                    verdict, tokens = await judge(judge_agent, paragraph, [seen_findings[i] for i in ids])
                    result.setdefault("judgeTokens", 0)
                    result["judgeTokens"] += tokens
                    verdicts.append({"paragraph": paragraph[:300], "follows": verdict.follows,
                                     "reason": verdict.reason})
        if verdicts:
            found["follows"] = all(v["follows"] for v in verdicts)
            result["judged"] = [v for v in verdicts if not v["follows"]]
    result["tokens"] = record.tokens
    result["retries"] = len(record.retried)
    return result


LAYERS = {"findings": ("findings_found", "no_false_alarm", "verdict_right"), "plan": ("outcome", "plan_matches"),
          "narration": ("grounded", "cited", "covered", "terms_explained"), "judge": ("follows",)}


def layer_scores(result):
    return {layer: all(result["checks"][c] for c in names if c in result["checks"])
            for layer, names in LAYERS.items() if any(c in result["checks"] for c in names)}


async def run_case(teacher, services, case, database, judge_agent=None, person=None):
    started = time.monotonic()
    try:
        record, state, history = await converse(teacher, services, case, database, person)
        result = await score(case, record, state, history, services, judge_agent)
    except Exception as exc:  # noqa: BLE001 - an LLM or platform error is a case without an answer, not a verdict
        return {"case": case["name"], "tags": case.get("metadata", {}).get("tags", []), "error":
                f"{type(exc).__name__}: {str(exc)[:120]}", "checks": {}, "layers": {}, "notes": [], "tokens": 0,
                "retries": 0, "seconds": round(time.monotonic() - started, 1), "transcript": [], "tools": []}
    result["seconds"] = round(time.monotonic() - started, 1)
    result["layers"] = layer_scores(result)
    result["transcript"] = [{"turn": t, "text": x} for t, x in record.texts]
    result["tools"] = [c[1] for c in record.calls]
    if record.plan:  # the conversation's plan goes again, so names stay free for the next case
        try:
            plan = await services.plan(record.plan["plan"])
            await services.delete_plan(plan["id"], plan["name"])
        except MlError as exc:
            result["notes"].append(f"cleanup: {exc}")
    return result


async def gather_limited(items, limit):
    semaphore = asyncio.Semaphore(limit)

    async def one(item):
        async with semaphore:
            return await item

    return await asyncio.gather(*(one(i) for i in items))
