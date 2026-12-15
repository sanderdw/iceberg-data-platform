"""A scripted teacher for tests and CI (`LLM_MODEL=test:teacher`): the same conversation every time, no LLM.

It reads what the conversation already did from the tool results and takes the next step: list the
tables of the first database in its context, choose the first table, ask for the target, profile
with it, show the profile, save the drafted plan and show it, and brief with citations. When the
person says a training run finished, it reads the model, shows the comparison and explains it.
"""

import json
import re

from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, DeltaToolCall

MODEL = re.compile(r"model-[a-f0-9]{24}")


def content(part):
    value = part.content
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return {"text": value}
    return value if isinstance(value, dict) else {"value": value}


def last_prompt(messages):
    for message in reversed(messages):
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, UserPromptPart):
                    return part.content if isinstance(part.content, str) else str(part.content)
    return ""


def results(messages, since=0):
    found = {}
    for message in messages[since:]:
        if isinstance(message, ModelRequest):
            for part in message.parts:
                if isinstance(part, ToolReturnPart):
                    found.setdefault(part.tool_name, []).append(content(part))
    return found


def cite(findings, codes):
    return [f for f in findings if f["code"] in codes]


def scripted(messages, info: AgentInfo):
    def call(name, args):
        return ModelResponse(parts=[ToolCallPart(name, args, tool_call_id=f"call-{name}-{len(messages)}")])

    prompt = last_prompt(messages)
    turn = max((i for i, m in enumerate(messages) if isinstance(m, ModelRequest) and
                any(isinstance(p, UserPromptPart) for p in m.parts)), default=0)
    everything, now = results(messages), results(messages, turn)
    context = info.instructions or ""
    if "finished" in prompt.lower() and MODEL.search(prompt):
        model = MODEL.search(prompt).group()
        if "get_model" not in now:
            return call("get_model", {"model": model})
        report = now["get_model"][-1]
        if "error" in report:
            return ModelResponse(parts=[TextPart(f"I could not read the model: {report['error']}")])
        if "show_comparison" not in now:
            return call("show_comparison", {"model": model})
        findings = report["findings"]
        chosen = next(f for f in findings if f["code"] == "MODEL_CHOSEN")
        code = {"usable": "BEATS_BASELINE", "weak": "WEAK_MODEL", "suspicious": "TOO_GOOD_TO_BE_TRUE",
                "not_better_than_baseline": "NOT_BETTER_THAN_BASELINE",
                "not_better_than_current_practice": "NOT_BETTER_THAN_CURRENT_PRACTICE"}.get(report["verdict"])
        verdict = next((f for f in findings if f["code"] == code), None)
        lines = [f"The verdict is {report['verdict']} [{verdict['id']}]." if verdict else
                 f"The verdict is {report['verdict']}.",
                 f"The rule chose {chosen['evidence']['chosen']}: the simplest candidate within the spread of the best "
                 f"one [{chosen['id']}].",
                 "A model finds patterns that predict; it does not say what causes them."]
        return ModelResponse(parts=[TextPart("\n\n".join(lines))])
    # "… from <namespace>.<table> in <database>" in the person's first message names the table.
    first_prompt = next((p.content for m in messages if isinstance(m, ModelRequest) for p in m.parts
                         if isinstance(p, UserPromptPart) and isinstance(p.content, str)), "")
    named = re.search(r"([A-Za-z0-9_]+)\.([A-Za-z0-9_]+) in ([A-Za-z0-9_-]+)", first_prompt)
    if "list_source_tables" not in everything:
        team = re.search(r"\(team (team-[a-f0-9]{32})\)", context)
        database = re.search(r"databases ([^;\n(]+?) \((development|acceptance|production)\)", context)
        if not team or not database:
            return ModelResponse(parts=[TextPart("Machine Learning is not enabled for your teams yet.")])
        return call("list_source_tables", {"team": team.group(1), "database": named.group(3) if named else
                                    database.group(1).strip(), "environment": database.group(2)})
    tables = everything["list_source_tables"][-1]
    if "select_table" not in everything:
        if not tables.get("tables"):
            return ModelResponse(parts=[TextPart("That database has no tables yet.")])
        first = next((t for t in tables["tables"] if named and t["namespace"] == [named.group(1)] and
                      t["name"] == named.group(2)), tables["tables"][0])
        return call("select_table", {"database": tables["database"], "namespace": first["namespace"],
                                     "table": first["name"]})
    answers = {a.get("topic"): a.get("answer") for a in everything.get("ask_person", []) if isinstance(a, dict)}
    if "target" not in answers:
        return call("ask_person", {"topic": "target", "question": "What do you want to know in advance, and what "
                                                                 "will you do with it?",
                                   "reason": "It decides the column the model learns to predict."})
    if "profile_with_target" not in everything:
        return call("profile_with_target", {"target": str(answers["target"]).strip()})
    profile = everything["profile_with_target"][-1]
    if "error" in profile:
        return ModelResponse(parts=[TextPart(f"I could not profile with that target: {profile['error']}")])
    if "show_profile" not in everything:
        return call("show_profile", {"profile": profile["profile"]})
    if not profile.get("draft"):
        return ModelResponse(parts=[TextPart("This target cannot be predicted from this table, so I make no plan.")])
    if "save_plan" not in everything:
        name = re.sub(r"[^A-Za-z0-9 ._-]", "", profile["draft"]["target"])[:40] or "Plan"
        return call("save_plan", {"name": f"Predict {name}", "document": profile["draft"],
                                  "interview": {k: str(v) for k, v in answers.items() if k}})
    saved = everything["save_plan"][-1]
    if "error" in saved:
        return ModelResponse(parts=[TextPart(f"I could not save the plan: {saved['error']}")])
    if "show_plan" not in everything:
        return call("show_plan", {"plan": saved["plan"], "version": saved["version"]})
    findings = profile["findings"]
    lines = [f"`{f['column']}` is left out: {f['code']} [{f['id']}]." for f in findings
             if f["severity"] == "high" and f.get("column")]
    lines.append("The plan trains three candidates and judges them on a test part they never saw. Press Approve and "
                 "train when you agree.")
    return ModelResponse(parts=[TextPart("\n\n".join(lines))])


async def scripted_stream(messages, info):
    response = scripted(messages, info)
    for part in response.parts:
        if isinstance(part, TextPart):
            yield part.content
        else:
            yield {0: DeltaToolCall(name=part.tool_name, json_args=json.dumps(part.args),
                                    tool_call_id=part.tool_call_id)}
