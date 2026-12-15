"""Read local MCP diagnostics for the user portal. No server, model, or external tracing service."""

import argparse
import json
import sqlite3
import subprocess
import sys
import time
from collections import Counter, defaultdict
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

DAY = 86400
ACTIONS = {
    "invalid_input": "Check required fields and add a minimal valid example to the tool description.",
    "refused": "Check prerequisites and whether refusals tell the caller how to recover.",
    "error": "Reproduce the exception locally and add a regression test.",
    "retry": "Check whether the first error gives enough information to correct the next call.",
    "repeat": "Check for polling or missing detail that forces repeated calls.",
    "sql_fallback": "Check whether the semantic model can answer the question and explains its limits.",
    "discovery": "Check whether discovery results point directly to the next tool.",
    "last_call_failed": "Check whether the last failure offers a recovery step.",
    "slow": "Check wait parameters, query slots and provider latency.",
    "missing_information": "Check which fields are needed for the next step.",
    "missing_tool": "Check whether an existing tool covers this task and is discoverable.",
    "confusing_input": "Review argument names, constraints and examples.",
    "unexpected_result": "Reproduce the reported mismatch with a small fixture.",
    "unclear_error": "Make the error explain the next valid action.",
    "other": "Review the agent report and reproduce it before changing the tool.",
}

# Execute only this read-only query inside the user portal. No socket or diagnostics API in the application.
READER = """
import os, sqlite3, sys
from pathlib import Path
path = Path(os.getenv("MCP_QUALITY_DIR", "/tmp/mcp-quality")) / "events.sqlite3"
if path.exists():
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    for row in db.execute("SELECT payload FROM events WHERE ts >= ? ORDER BY id", (int(sys.argv[1]),)):
        print(row[0])
"""


def collect(args, since):
    if args.db:
        with closing(sqlite3.connect(args.db.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
            for row in db.execute("SELECT payload FROM events WHERE ts >= ? ORDER BY id", (since,)):
                yield json.loads(row[0])
        return
    if args.docker:
        command = ["docker", "compose", "-f", "compose.users.yaml", "exec", "-T", "users"]
    else:
        namespace, pod = args.pod.split("/")
        command = ["kubectl", "-n", namespace, "exec", pod, "-c", "users", "--"]
    data = subprocess.check_output([*command, "python", "-I", "-c", READER, str(since)], text=True, timeout=30)
    for line in data.splitlines():
        yield json.loads(line)


def signals(events, now):
    """Count sequence hints only within one caller window. Feedback is a separate signal."""
    previous = {}
    streaks = Counter()
    for e in events:
        key = e["window"]
        last = previous.get(key)
        if e["outcome"] == "feedback":
            if last and last["tool"] == e["tool"] and e["ts"] - last["ts"] <= 60:
                e = {**e, "precedingCall": last}
            yield "feedback", e["category"], e
            continue
        if e["outcome"] != "ok":
            yield "trace", e["outcome"], e
        if e["ms"] >= 5000:
            yield "trace", "slow", e
        if last and e["ts"] - last["ts"] <= 60:
            if last["tool"] == e["tool"]:
                streaks[key] += 1
                if last["outcome"] != "ok":
                    yield "trace", "retry", {**e, "precedingCall": last}
                if streaks[key] == 3:
                    kind = "discovery" if e["tool"].startswith(("list_", "describe_")) else "repeat"
                    yield "trace", kind, e
            else:
                streaks[key] = 1
            if (last["tool"] == "query_semantic_model" and last["outcome"] != "ok"
                    and e["tool"] == "query_sql"):
                yield "trace", "sql_fallback", {**last, "followingCall": e}
        else:
            streaks[key] = 1
        previous[key] = e
    for last in previous.values():
        if last["outcome"] != "ok" and now - last["ts"] >= 900:
            yield "trace", "last_call_failed", last


def report(events, now, days=7, minimum=3):
    start = now - days * DAY
    periods = [[], []]
    for event in sorted(events, key=lambda e: e["ts"]):
        if start - days * DAY <= event["ts"] <= now:
            periods[int(event["ts"] >= start)].append(event)
    counts, calls = [], []
    examples = defaultdict(list)
    for index, period in enumerate(periods):
        counts.append(Counter())
        calls.append(Counter(e["tool"] for e in period if e["outcome"] != "feedback"))
        for source, kind, event in signals(period, now if index else start):
            key = event["tool"], source, kind
            counts[index][key] += 1
            if index:
                examples[key].append(event)
    findings = []
    for key in counts[0].keys() | counts[1].keys():
        tool, source, kind = key
        before, current = counts[0][key], counts[1][key]
        if source == "trace" and max(before, current) < minimum:
            continue
        findings.append({
            "tool": tool, "source": source, "pattern": kind,
            "count": current, "previous": before, "calls": calls[1][tool],
            "previousCalls": calls[0][tool], "action": ACTIONS[kind],
            "evidence": sorted(examples[key], key=lambda e: e["ts"], reverse=True)[:3],
        })
    findings.sort(key=lambda f: (-f["count"], f["tool"], f["source"], f["pattern"]))
    return {"days": days, "calls": sum(calls[1].values()), "previousCalls": sum(calls[0].values()),
            "feedback": sum(e["outcome"] == "feedback" for e in periods[1]), "findings": findings}


def quantity(n, noun):
    return f"{n} {noun}" + ("" if n == 1 else "s")


def render(result):
    print(f'Last {quantity(result["days"], "day")}    {quantity(result["calls"], "call")}    '
          f'{quantity(result["feedback"], "agent report")}    '
          f'{quantity(result["previousCalls"], "call")} in the preceding period')
    if not result["findings"]:
        print("No findings at this threshold.")
    for f in result["findings"]:
        print(f'\n{f["tool"]}    {f["source"]} / {f["pattern"]}')
        print(f'  {quantity(f["count"], "occurrence")} across {quantity(f["calls"], "call")}'
              f'    previously {f["previous"]} across {quantity(f["previousCalls"], "call")}')
        print("  " + f["action"])
        for e in f["evidence"]:
            stamp = datetime.fromtimestamp(e["ts"], UTC).strftime("%Y-%m-%d %H:%M UTC")
            duration = f' {e["ms"]}ms' if "ms" in e else ""
            print(f'  {stamp}  {e["outcome"]}{duration}')
            for key in ("intent", "feedback", "suggestion"):
                if e.get(key):
                    print(f'    {key.capitalize()}  {json.dumps(e[key])}')
            for key, label in (("precedingCall", "Before"), ("followingCall", "After")):
                if other := e.get(key):
                    print(f'    {label}  {other["tool"]}  {other["outcome"]}  {other["ms"]}ms')


def check(events, now, target):
    """Check a previously observed trace pattern after replaying a task on a test deployment."""
    tool, kind = target.split("/")
    if kind not in {"error", "refused", "invalid_input", "retry", "repeat", "sql_fallback",
                    "discovery", "last_call_failed", "slow"}:
        raise SystemExit("Unknown trace pattern.")
    calls = [e for e in events if e["outcome"] != "feedback"]
    total = sum(e["tool"] == tool for e in calls)
    if not total:
        raise SystemExit("No calls for the requested tool. Run the task before checking it.")
    hits = sum(pattern == kind and event["tool"] == tool
               for _, pattern, event in signals(sorted(calls, key=lambda e: e["ts"]), now))
    print(f'{target}    {quantity(hits, "occurrence")} across {quantity(total, "call")}')
    return int(hits > 0)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--docker", action="store_true", help="the users service in compose.users.yaml")
    source.add_argument("--pod", metavar="NAMESPACE/POD", help="the users container in a user portal pod")
    source.add_argument("--db", type=Path, help="local user portal events.sqlite3 file")
    parser.add_argument("--days", type=int, default=7, choices=range(1, 16), metavar="1..15")
    parser.add_argument("--minimum", type=int, default=3, help="minimum trace occurrences in either period")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--json", action="store_true", help="machine-readable report")
    mode.add_argument("--events", action="store_true", help="print individual events as JSON lines")
    mode.add_argument("--check", metavar="TOOL/PATTERN", help="fail if a trace pattern recurs")
    args = parser.parse_args()
    if args.minimum < 1:
        parser.error("Choose a positive threshold.")
    now = int(time.time())
    try:
        since = now - args.days * DAY * (1 if args.events or args.check else 2)
        events = (e for e in collect(args, since) if e["server"] == "iceberg-workspaces")
        if args.check:
            return check(events, now, args.check)
        if args.events:
            for event in events:
                print(json.dumps(event))
            return
        result = report(events, now, args.days, args.minimum)
    except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError) as exc:
        sys.exit(f"Could not read MCP diagnostics ({type(exc).__name__}). Check source and permissions.")
    if args.json:
        print(json.dumps(result, indent=2))
    else:
        render(result)


if __name__ == "__main__":
    sys.exit(main())
