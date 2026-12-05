"""The agent evaluation: run the cases of evals/cases.yaml against the teacher with the real LLM, and score them.

Needs the running platform and extension, the demo accounts, the trap tables (scripts.trap_tables) and an
LLM in llm.env (LLM_MODEL and its key; JUDGE_MODEL optionally names another model for the judge). Each case is
a conversation: the teacher runs in this process, its tools reach the extension over REST as the demo writer,
the scripted person answers. Scores per layer: findings, plan, narration (code) and the judge.

    uv run python -m scripts.agent_eval                          # every case once, with the judge
    uv run python -m scripts.agent_eval --release                # every case 3 times: what goes into the changelog
    uv run python -m scripts.agent_eval --cases churn_report,forty_rows --no-judge
    uv run python -m scripts.agent_eval --without-findings       # what the findings add: the plan layer, twice
    uv run python -m scripts.agent_eval --personas               # LLM-played people; transcripts, nothing scored

Reports go to eval-reports/<time>.json and .md. Nothing in the gateway exists for this suite.
"""

import argparse
import asyncio
import json
import os
import time
from datetime import UTC, datetime
from types import SimpleNamespace

import yaml

from evals import run
from evals.judge import calibrate, judge_agent
from evals.remote import RemoteServices
from scripts.live import ROOT, read_env, settings, sign_in

CASES = ROOT / "evals" / "cases.yaml"
REPORTS = ROOT / "eval-reports"
PERSONAS = [
    ("impatient", "You are a busy sales manager. You answer in as few words as possible and want results now."),
    ("vague", "You are unsure about details. You describe what you want loosely and only name a column when the "
              "assistant asks twice."),
    ("mistaken", "You are convinced the customer number is the best predictor and say so when the assistant "
                 "leaves it out."),
]


def load_llm():
    """LLM_MODEL and its provider's key from llm.env, into this process only; nothing is printed."""
    for key, value in read_env(ROOT / "llm.env").items():
        os.environ.setdefault(key, value)
    from ml.agent.models import build_model

    model = os.environ.get("LLM_MODEL")
    if not model:
        raise SystemExit("Set LLM_MODEL (and its key) in llm.env for the agent evaluation.")
    judge = os.environ.get("JUDGE_MODEL") or model
    return (build_model(SimpleNamespace(model=model, allow_test_model=False)),
            build_model(SimpleNamespace(model=judge, allow_test_model=False)), model, judge)


def persona_player(model, description):
    from pydantic_ai import Agent

    player = Agent(model, instructions=(
        f"{description} You talk with an assistant that builds a machine learning model with you. Answer its "
        "question in one or two sentences, as this person, using only what you know. What you know:\n"))

    async def answer(topic, question, answers, facts):
        known = json.dumps({"answers per topic": answers, "facts": facts})
        result = await player.run(f"What you know: {known}\n\nThe assistant asks"
                                  f"{f' about {topic}' if topic else ''}: {question}")
        return result.output

    return answer


UNRELIABLE = 0.05  # more failed conversations than this, and the run has no pass rates


def summary(results, repeats, calibration, llm, judge_model):
    errors = [{"case": r["case"], "error": r["error"]} for r in results if r.get("error")]
    results = [r for r in results if not r.get("error")]
    names = sorted({r["case"] for r in results})
    per_case, layers, unstable = {}, {}, []
    for name in names:
        runs = [r for r in results if r["case"] == name]
        per_case[name] = runs
        for layer in {k for r in runs for k in r["layers"]}:
            if layer == "judge" and calibration and not calibration["reliable"]:
                continue
            values = [r["layers"].get(layer) for r in runs if layer in r["layers"]]
            layers.setdefault(layer, []).append(all(values))
            if any(values) and not all(values):
                unstable.append(f"{name} ({layer})")
    rates = {layer: round(100 * sum(v) / len(v), 1) for layer, v in layers.items()}
    passed = [n for n in names if all(all(r["layers"].values()) for r in per_case[n])]
    return {"at": datetime.now(UTC).isoformat(timespec="seconds"), "llm": llm, "judge": judge_model,
            "repeats": repeats, "cases": len(names), "passed": len(passed),
            "passRate": round(100 * len(passed) / max(len(names), 1), 1), "layers": rates,
            "errors": errors, "reliable": len(errors) <= UNRELIABLE * (len(errors) + len(results)),
            "unstable": sorted(set(unstable)), "judgeSet": calibration and {k: calibration[k] for k in (
                "caught", "passedRight", "reliable", "tokens")},
            "tokens": sum(r["tokens"] + r.get("judgeTokens", 0) for r in results),
            "retries": sum(r["retries"] for r in results),
            "seconds": round(sum(r["seconds"] for r in results), 1)}


def markdown(found, results):
    lines = [f"# Agent evaluation {found['at']}", "",
             f"LLM {found['llm']}, judge {found['judge']}, {found['repeats']} run(s) per case.", "",
             f"Cases passed: {found['passed']} of {found['cases']} ({found['passRate']}%).", "",
             *([f"{len(found['errors'])} conversation(s) failed with an error and are left out"
                f"{'' if found['reliable'] else '; more than 5%, so this run is NOT reliable'}: " +
                "; ".join(sorted({e['error'] for e in found['errors']})[:3]), ""] if found["errors"] else []),
             "| Layer | Pass rate |", "| --- | --- |"]
    lines += [f"| {layer} | {rate}% |" for layer, rate in sorted(found["layers"].items())]
    if found["judgeSet"]:
        j = found["judgeSet"]
        lines += ["", f"Judge set: caught {round(100 * j['caught'])}% of the wrong paragraphs, passed "
                      f"{round(100 * j['passedRight'])}% of the right ones; "
                      f"{'reliable' if j['reliable'] else 'NOT reliable: the judge layer is left out'}."]
    lines += ["", f"Unstable: {', '.join(found['unstable']) or 'none'}.",
              f"Tokens {found['tokens']:,}; narration retries {found['retries']}.", "", "## Cases", "",
              "| Case | Layers | Outcome | Notes |", "| --- | --- | --- | --- |"]
    for r in results:
        if r.get("error"):
            lines.append(f"| {r['case']} | error | | {r['error'][:80]} |")
            continue
        failed = [c for c, ok in r["checks"].items() if not ok]
        marks = ", ".join(f"{k} {'ok' if v else 'FAIL'}" for k, v in r["layers"].items())
        lines.append(f"| {r['case']} | {marks} | {r.get('verdict', '')} {json.dumps(r.get('plan', ''))[:80]} | "
                     f"{', '.join(failed)} |")
    return "\n".join(lines) + "\n"


async def main(args):
    model, judge_model_, llm, judge_name = load_llm()
    config = settings()
    user, password = config["accounts"]["writer"]
    services = RemoteServices(config["origin"], lambda: sign_in(config["issuer"], "iceberg-ml-mcp", config["redirect"],
                                                               user, password),
                              without_findings=args.without_findings)
    teacher = run.agent(model)
    database = os.environ.get("ML_EVAL_DATABASE", "ml-eval")
    cases = yaml.safe_load(CASES.read_text())["cases"]
    if args.cases:
        wanted = set(args.cases.split(","))
        cases = [c for c in cases if c["name"] in wanted]
    repeats = 3 if args.release else args.repeat
    judge = None if args.no_judge or args.personas or args.without_findings else judge_agent(judge_model_)
    calibration = await calibrate(judge) if judge else None
    if calibration:
        print(f"Judge set: caught {calibration['caught']:.0%} of the wrong paragraphs, passed "
              f"{calibration['passedRight']:.0%} of the right ones.")
    jobs = []
    for case in cases:
        for _ in range(repeats):
            if args.personas:
                for key, description in PERSONAS:
                    person = run.Person(case["inputs"].get("person"), case["inputs"].get("facts"),
                                        persona_player(model, description))
                    jobs.append(tagged(run.run_case(teacher, services, case, database, None, person), key))
            else:
                jobs.append(run.run_case(teacher, services, case, database, judge))
    started = time.monotonic()
    results = await run.gather_limited(jobs, args.concurrency)
    # A case that failed midway leaves its plan behind: remove every plan left in the evaluation database.
    eval_databases = {d["id"] for d in (await services.me())["databases"] if d["name"] == database}
    for plan in await services.plans():
        if plan["database"] in eval_databases:
            await services.delete_plan(plan["id"], plan["name"])
    await services.close()
    REPORTS.mkdir(exist_ok=True)
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    label = "personas" if args.personas else "without-findings" if args.without_findings else "cases"
    found = summary(results, repeats, calibration, llm, judge_name if judge else None)
    found["wallSeconds"] = round(time.monotonic() - started, 1)
    (REPORTS / f"{stamp}-{label}.json").write_text(json.dumps({"summary": found, "results": results}, indent=1))
    (REPORTS / f"{stamp}-{label}.md").write_text(markdown(found, results))
    print(markdown(found, results))
    print(f"Report: {REPORTS / f'{stamp}-{label}.md'}")


async def tagged(job, persona):
    result = await job
    result["persona"] = persona
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--cases", help="Comma-separated case names; every case by default")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--release", action="store_true", help="Every case 3 times, with the judge")
    parser.add_argument("--no-judge", action="store_true")
    parser.add_argument("--without-findings", action="store_true",
                        help="Profiles without findings or draft: what the findings add (plan layer)")
    parser.add_argument("--personas", action="store_true", help="LLM-played people; transcripts, nothing scored")
    parser.add_argument("--concurrency", type=int, default=3)
    asyncio.run(main(parser.parse_args()))
