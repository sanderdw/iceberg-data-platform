"""The `Teaching` capability: the only way the chat agent reaches the platform.

Referenced from the agent's YAML (`capabilities: - Teaching: {}`), it gives the agent tools that
call the same service methods as the REST API and MCP, with the person's own roles, and a context
block per run: the person's teams, where Machine Learning is enabled, what the conversation is
about, and what every finding code means.

The LLM sees profiles and reports in a compact form: statistics and at most a few example values
per column, never rows. It cannot approve a plan or accept a verdict: those are buttons only the
person presses in the chat (show_plan, the report).
"""

import datetime
import json
import logging
from dataclasses import dataclass
from typing import Annotated, Any

from ag_ui.core import EventType, StateSnapshotEvent
from pydantic import Field
from pydantic_ai import ModelRetry, RunContext, ToolReturn
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, ToolReturnPart
from pydantic_ai.toolsets import FunctionToolset

from ..errors import MlError
from ..glossary import CONCEPTS, FINDINGS
from . import checks
from .deps import MlDeps, Table

Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9_\-]{1,128}$")]
MAX_COLUMNS = 80
LOG = logging.getLogger(__name__)


def seen(messages):
    """The findings, the person's answers and the numbers of the saved plans, from the conversation's tool results."""
    findings, answers, plans = {}, [], []
    for message in messages:
        if not isinstance(message, ModelRequest):
            continue
        for part in message.parts:
            if not isinstance(part, ToolReturnPart):
                continue
            content = part.content
            if isinstance(content, str):
                try:
                    content = json.loads(content)
                except ValueError:
                    content = {"text": content}
            if part.tool_name == "ask_person":
                answers.append(content.get("answer", content) if isinstance(content, dict) else content)
                continue
            findings.update(checks.findings_in(content))
            if part.tool_name in ("save_plan", "validate_plan") and isinstance(content, dict):
                document = content.get("document") or content.get("plan") or {}
                plans += checks.numbers(document)
                if isinstance(document, dict) and isinstance(document.get("split"), dict):
                    plans.append(1 - float(document["split"].get("test", 0.2)))  # the share to learn from
    return findings, answers, plans


def narration_problems(found):
    problems = []
    if found["ungrounded"]:
        problems.append("these figures are not values of a finding the paragraph cites: " +
                        ", ".join(f["figure"] for f in found["ungrounded"]))
    if found["unknownCitations"]:
        problems.append("these citations name no finding you received: " + ", ".join(found["unknownCitations"]))
    if found["uncited"]:
        problems.append("these paragraphs state facts without citing a finding: " +
                        ", ".join(str(i + 1) for i in found["uncited"]))
    return problems


def failure(exc):
    """Errors go back to the model as data, so it can explain or correct."""
    return {"error": str(exc), "code": exc.code, **({"detail": exc.detail} if exc.detail else {})}


def snapshot(state):
    return StateSnapshotEvent(type=EventType.STATE_SNAPSHOT, snapshot=state.model_dump(mode="json"))


def short(value, digits=4):
    return round(value, digits) if isinstance(value, float) else value


def compact_stats(column):
    stats = column.get("stats") or {}
    if "levels" in stats:
        return {"top": [{"value": lv["value"], "share": short(lv["share"], 3)} for lv in stats["levels"][:3]]}
    return {k: short(v) for k, v in stats.items() if k in ("min", "median", "max", "mean", "trueShare", "spanDays")}


def profile_for_llm(profile):
    """A profile as the LLM sees it: per column its kind, role and statistics, the findings and the draft plan."""
    if not profile.get("table"):
        run = profile["run"]
        return {"run": run["id"], "status": run["status"], "error": run.get("error")}
    columns = [{"name": c["name"], "kind": c["kind"], "role": c["role"], "missing": short(c["missing"], 3),
                "distinct": c.get("distinct"), "examples": c.get("examples", [])[:5], "stats": compact_stats(c),
                **({"description": c["description"][:200]} if c.get("description") else {}),
                **({"relation": {"measure": c["relation"]["measure"], "value": short(c["relation"]["value"], 3)}}
                   if c.get("relation") else {})}
               for c in profile["columns"][:MAX_COLUMNS]]
    return {"profile": profile["run"]["id"], "table": profile["table"], "columns": columns,
            "omittedColumns": max(0, len(profile["columns"]) - MAX_COLUMNS), "target": profile["target"],
            "findings": [{k: f[k] for k in ("id", "code", "severity", "column", "reading", "evidence", "suggestion")}
                         for f in profile["findings"]], "draft": profile["draft"]}


def inspection_summary(inspection):
    if not isinstance(inspection, dict):
        return None
    out = {k: inspection[k] for k in ("kind", "xLabel", "isTime", "yLabel", "totalPoints", "bandLabel",
                                      "positiveClass", "hasActual", "hasBand", "residualQuantiles", "stats")
           if k in inspection}
    if "series" in inspection:
        out["seriesPoints"] = len(inspection["series"])
    if "timeSeries" in inspection:
        out["timeSeriesPoints"] = len(inspection["timeSeries"])
    if "probabilityHistogram" in inspection:
        out["hasProbabilityHistogram"] = True
    if "residualHistogram" in inspection:
        out["hasResidualHistogram"] = True
    if "confusion" in inspection:
        out["hasConfusion"] = True
    if "classCounts" in inspection:
        out["classCounts"] = inspection["classCounts"]
    if "topDrivers" in inspection:
        out["topDrivers"] = inspection["topDrivers"][:5]
    return out


def model_for_llm(model):
    """A model report as the LLM sees it: everything but the per-cut-off curve the threshold slider draws."""
    report = model["report"]
    threshold = report.get("threshold") or {}
    return {
        "model": model["id"], "name": model["name"], "verdict": model["verdict"], "problem": model["problem"],
        "target": model["target"], "metric": report.get("metric"), "test": report.get("test"),
        "choice": report.get("choice"),
        "candidates": [{"candidate": c["candidate"], "label": c["label"], "cv": {"mean": short(c["cv"]["mean"]),
                                                                                 "std": short(c["cv"]["std"])},
                        "test": {k: short(v) for k, v in c["test"].items()}, "skill": short(c["skill"])}
                       for c in report.get("candidates", [])],
        "data": {k: v for k, v in (report.get("data") or {}).items() if k != "columns"},
        "columnsUsed": [c["name"] for c in (report.get("data") or {}).get("columns", []) if c.get("used")],
        "columnsLeftOut": [{"name": c["name"], "because": c.get("because")}
                           for c in (report.get("data") or {}).get("columns", []) if not c.get("used") and
                           c.get("role") != "target"],
        "importance": report.get("importance", [])[:10],
        "threshold": {k: threshold[k] for k in ("suggested", "costs", "atSuggested") if k in threshold} or None,
        "calibrationError": (report.get("calibration") or {}).get("error"),
        "learningCurve": report.get("learningCurve"), "segments": report.get("segments", [])[:12],
        "inspection": inspection_summary(report.get("inspection")),
        "currentPractice": report.get("currentPractice"),
        "findings": [{k: f[k] for k in ("id", "code", "severity", "column", "reading", "evidence")}
                     for f in model["findings"]],
        "comparison": model.get("comparison"),
    }


def meanings():
    return "\n".join(f"- {code}: {text}" for code, text in FINDINGS.items())


def concepts():
    return "\n".join(f"- {key}: {title}" for key, (title, _, _) in CONCEPTS.items())


CONCEPT_KEYS = tuple(CONCEPTS)

OPEN_GEN_UI_GUIDE = """Visual inspection with generateSandboxedUi + Chart.js (follow strictly on every call):
- NEVER load any script, font, or stylesheet from external CDNs (jsdelivr, unpkg, cdnjs, googleapis, etc.) —
  external origins are blocked by Content Security Policy.
- ALWAYS load real computed data inside the sandbox via Websandbox.connection.remote:
  1. `const data = await Websandbox.connection.remote.getModelReport({ modelId: "model-..." })`
     Returns: `{ id, name, problem, target, candidate, verdict, metric, testScore, baselineScore, skill,
     threshold, chartJsUrl, theme: { mode, fonts, colors }, report }`.
     Inside `data.report`:
     - `report.inspection`:
       * regression: `{ kind: "regression", xLabel, isTime, yLabel, totalPoints, bandLabel,
         residualQuantiles: { q10, q50, q90 }, series: [{ x, actual, predicted, baseline, low, high }],
         residualHistogram: [{ from, to, count }] }`
       * binary: `{ kind: "binary", xLabel, isTime, yLabel, positiveClass, totalPoints,
         probabilityHistogram: [{ from, to, label, positive, negative }],
         timeSeries: [{ x, actualRate, predictedRate, rows }] }`
       * multiclass: `{ kind: "multiclass", classes, totalPoints, confusion: { classes, matrix } }`
     - `report.importance`: `[{ column, share }]`
     - `report.calibration?.bins`: `[{ from, to, predicted, observed, rows }]`
     - `report.candidates`: `[{ candidate, label, cv: { mean, std }, test, skill }]`
  2. `const data = await Websandbox.connection.remote.getScoreRun({ runId: "run-..." })`
     Returns: `{ id, status, model, output, summary, chartJsUrl, theme: { mode, fonts, colors }, inspection }`.
     Inside `data.inspection`: `{ kind, xLabel, isTime, yLabel, totalPoints, hasActual, hasBand, bandLabel,
     series: [{ x, predicted, actual?, low?, high?, probability?, topDriver? }],
     topDrivers: [{ column, count, share }], predictionHistogram?, probabilityHistogram?, classCounts?, stats? }`.
- ALWAYS load Chart.js dynamically from `data.chartJsUrl` (NEVER put a CDN `<script>` tag in HTML):
  ```js
  function loadChartJs(url) {
    if (window.Chart) return Promise.resolve(window.Chart);
    return new Promise((resolve, reject) => {
      const s = document.createElement("script");
      s.src = url;
      s.onload = () => resolve(window.Chart);
      s.onerror = () => reject(new Error("Could not load Chart.js"));
      document.head.appendChild(s);
    });
  }
  ```
- Styling (Iceberg Data Platform Design System, dark + light aware):
  * Set `html, body { margin: 0; padding: 0; font-family: <data.theme.fonts.body>; }` in CSS; the mono font
    (`data.theme.fonts.mono`) only for column names and code.
  * On init, set `document.documentElement.style.colorScheme = data.theme.mode`,
    `document.documentElement.style.background = data.theme.colors.bg`, and
    `document.body.style.background = data.theme.colors.bg`, and style the root card with
    `data.theme.colors` (`bg`, `border`, `textDisplay`, `textPrimary`, `textSecondary`):
    `border-radius: 16px; border: 1px solid <border>; padding: 16px;`, no shadows, no coloured borders or left bars,
    so dark mode has zero white corner slivers.
  * Use no colour that is not in `data.theme.colors`. Series take `colors.series` in its fixed order: the first
    series `colors.series[0]` (blue), the second `colors.series[1]` (orange), and so on, whatever the data. At most
    six series, the rest grouped as "Other" in `colors.other`; a scatter plot at most three. One series is always
    `colors.series[0]`: never colour the bars of one series by category.
  * A range band is its series colour at 15% opacity. A reference line (perfect match, perfect calibration) is
    `colors.axis`, dashed. `colors.success`, `colors.warning` and `colors.fail` only for a judged value, such as a
    gauge or a passed/failed bar, never as a series colour. `colors.sequential` is a blue ramp for a heatmap,
    `colors.diverging` (`low`, `mid`, `high`) is for a change or a residual.
  * Every chart has a title in sentence case, its unit and source below it in `textSecondary`, a legend in HTML
    when it has two series or more (none for one), and a "Show the data" button that shows a table with the same
    numbers. Sentence case everywhere: no capitals, no text in brackets.
  * Chart.js: grid `colors.grid`, axis lines `colors.axis`, tick labels `textSecondary` at 12px, lines 2px, points
    only on hover or for fewer than a dozen values, bars with 4px top corners, `animation: false`, and
    `plugins.legend.display: false`.
  * Give the chart wrapper a fixed height in CSS (`.chart-wrap { position: relative; height: 320px; width: 100%; }`)
    and pass `initialHeight: 460` (or matching card height) so the iframe never clips.
- Chart.js recipe for regression (`series` with `low`, `high`, `predicted`, `actual`), with `c = data.theme.colors`:
  * Dataset 0: `{ label: "", data: series.map(p => p.low), borderWidth: 0, pointRadius: 0, fill: false }`
  * Dataset 1: `{ label: inspection.bandLabel || "10%-90% band", data: series.map(p => p.high),
    borderWidth: 0, pointRadius: 0, fill: "-1", backgroundColor: <c.series[0] at 15% opacity> }`
  * Dataset 2: `{ label: (data.candidate || "Model") + " predicted", data: series.map(p => p.predicted),
    borderColor: c.series[0], borderWidth: 2, pointRadius: 0, tension: 0.15 }`
  * Dataset 3 (when `actual` exists): `{ label: "Realized", data: series.map(p => p.actual),
    borderColor: c.series[1], borderWidth: 2, pointRadius: 0, tension: 0.15 }`
  * Use `{ responsive: true, maintainAspectRatio: false }`.
  * Include view tabs as pill buttons in sentence case (e.g. "Forecast and actuals", "Residuals",
    "Feature importance") that destroy the old Chart instance before creating the new one.
- Initialize directly in the first `jsExpressions` item (e.g. `init()`);
  never wait for DOMContentLoaded or window.onload."""


@dataclass
class Teaching(AbstractCapability[MlDeps]):
    profile_wait: int = 120

    async def after_output_process(self, ctx: RunContext[MlDeps], *, output_context, output):
        """The code checks `grounded` and `cited` on every answer: one retry with what failed, and a log entry."""
        if not isinstance(output, str) or getattr(ctx, "partial_output", False):
            return output
        findings, answers, plans = seen(ctx.messages)
        found = checks.check_answer(output, findings, answers, plans)
        if found["grounded"] and found["cited"]:
            return output
        LOG.warning("Answer failed the narration checks: %s",
                    {k: found[k] for k in ("ungrounded", "uncited", "unknownCitations")})
        if ctx.deps.retried:
            return output
        ctx.deps.retried = True
        raise ModelRetry("Your answer breaks the citation rule: " + "; ".join(narration_problems(found)) +
                         ". Write the answer again: cite the finding that holds each figure, as [F-…], or leave the "
                         "figure out.")

    def get_instructions(self):
        async def context(ctx: RunContext[MlDeps]) -> str:
            me, state = ctx.deps.me or {}, ctx.deps.state
            enabled = {}
            try:
                enabled = await ctx.deps.services.enabled(ctx.deps.caller, [m["team"] for m in me.get("memberships",
                                                                                                        [])])
            except MlError:
                pass
            lines = [f"Today is {datetime.datetime.now(datetime.UTC).date().isoformat()} (UTC).",
                     "The person's teams, their role, where Machine Learning is enabled and their databases:"]
            for m in me.get("memberships", []):
                envs = enabled.get(m["team"], [])
                dbs = sorted({f"{d['name']} ({d['environment']})" for d in me.get("databases", [])
                              if d["team"] == m["team"] and d["environment"] in envs})
                lines.append(f"- {m['teamName']} (team {m['team']}), role {m['role']}: enabled in "
                             f"{', '.join(envs) or 'no environment yet'}; databases {', '.join(dbs) or 'none'}")
            lines.append("The conversation so far: " + (", ".join(
                f"{k} {v}" for k, v in state.model_dump(exclude_none=True).items()) or "nothing chosen yet") + ".")
            lines += ["What each finding code means in general. A finding's own `reading` says what it found in "
                      "this table and what follows; tell the person that, never another conclusion:", meanings(),
                      "Concept cards you can show with show_concept, by key:", concepts(),
                      OPEN_GEN_UI_GUIDE]
            return "\n".join(lines)

        return context

    def get_toolset(self):
        toolset = FunctionToolset[MlDeps]()
        layer = self

        def team_of(ctx):
            state = ctx.deps.state
            if not state.team or not state.environment:
                raise MlError(409, "Choose a team and environment first: call list_source_tables with them.", "no_team")
            return state.team, state.environment

        @toolset.tool
        async def list_source_tables(ctx: RunContext[MlDeps],
                                     team: Annotated[str, Field(pattern=r"^team-[a-f0-9]{32}$")],
                                     database: Annotated[str, Field(max_length=100)],
                                     environment: str = "development") -> Any:
            """The tables and views of one of the person's team databases, to pick one to learn from. Sets the team
            and environment of the conversation."""
            try:
                found = await ctx.deps.services.list_source_tables(ctx.deps.caller, team, environment, database)
            except MlError as exc:
                return failure(exc)
            ctx.deps.state.team, ctx.deps.state.environment = team, environment
            return ToolReturn(return_value=found, metadata=[snapshot(ctx.deps.state)])

        @toolset.tool
        async def select_table(ctx: RunContext[MlDeps], database: Annotated[str, Field(max_length=100)],
                               namespace: Annotated[list[Name], Field(min_length=1, max_length=8)],
                               table: Name) -> Any:
            """Choose the table to learn from. Starts a first profile in the background right away, so it is ready
            while you interview the person."""
            try:
                team, environment = team_of(ctx)
                run = await ctx.deps.services.profile_table(ctx.deps.caller, team, environment, database, namespace,
                                                            table)
            except MlError as exc:
                return failure(exc)
            state = ctx.deps.state
            state.source = Table(database=run["source"]["database"], namespace=namespace, table=table)
            state.profile, state.plan, state.version, state.model = run["id"], None, None, None
            return ToolReturn(return_value={"table": run["source"], "profile": run["id"], "status": run["status"]},
                              metadata=[snapshot(state)])

        @toolset.tool
        async def profile_with_target(ctx: RunContext[MlDeps], target: Name,
                                      prediction_time: Name | None = None) -> Any:
            """Profile the chosen table again with the target the person named (and the date or time column of the
            moment of prediction, when there is one): every column's relation to the target, the findings with their
            ids and a plan the code drafted. Waits for the profile, a few seconds to a minute."""
            state = ctx.deps.state
            if state.source is None:
                return {"error": "Choose a table first with select_table.", "code": "no_table"}
            try:
                team, environment = team_of(ctx)
                run = await ctx.deps.services.profile_table(
                    ctx.deps.caller, team, environment, state.source.database, state.source.namespace,
                    state.source.table, target, prediction_time, wait=layer.profile_wait)
                found = await ctx.deps.services.get_profile(ctx.deps.caller, run["id"])
            except MlError as exc:
                return failure(exc)
            state.profile = run["id"]
            return ToolReturn(return_value=profile_for_llm(found), metadata=[snapshot(state)])

        @toolset.tool
        async def get_profile(ctx: RunContext[MlDeps], profile: Annotated[str | None, Field(
                pattern=r"^run-[a-f0-9]{24}$", description="The profile's id (as profile_with_target returns it); "
                                                           "the current profile when left out.")] = None) -> Any:
            """The current profile (or another one): columns, findings and the drafted plan."""
            profile = profile or ctx.deps.state.profile
            if not profile:
                return {"error": "There is no profile yet. Choose a table with select_table.", "code": "no_profile"}
            try:
                return profile_for_llm(await ctx.deps.services.get_profile(ctx.deps.caller, profile, wait=60))
            except MlError as exc:
                return failure(exc)

        @toolset.tool
        async def validate_plan(ctx: RunContext[MlDeps], document: dict[str, Any]) -> Any:
            """Check a plan against the allowlist and the current profile's findings, without saving it."""
            try:
                team, environment = team_of(ctx)
                return await ctx.deps.services.validate_plan(ctx.deps.caller, document, team, environment,
                                                             ctx.deps.state.profile)
            except MlError as exc:
                return failure(exc)

        @toolset.tool
        async def save_plan(ctx: RunContext[MlDeps], name: Annotated[str, Field(max_length=64)],
                            document: dict[str, Any], interview: dict[str, str]) -> Any:
            """Save the plan with the person's answers per interview topic (target, row, prediction_time, costs,
            current_practice): the first time as version 1, after that as the next version. Then show it with
            show_plan. Saving does not train: only the person's Approve button does."""
            state = ctx.deps.state
            if state.source and not document.get("source"):
                document = {**document, "source": state.source.model_dump()}
            try:
                team, environment = team_of(ctx)
                if state.plan:
                    plan = await ctx.deps.services.update_plan(ctx.deps.caller, state.plan, document, name, interview)
                else:
                    plan = await ctx.deps.services.create_plan(ctx.deps.caller, team, environment, name, document,
                                                               interview)
            except MlError as exc:
                return failure(exc)
            state.plan, state.version = plan["id"], plan["version"]
            return ToolReturn(return_value={"plan": plan["id"], "version": plan["version"],
                                            "document": plan["document"]}, metadata=[snapshot(state)])

        @toolset.tool
        async def get_run(ctx: RunContext[MlDeps], run: Annotated[str, Field(pattern=r"^run-[a-f0-9]{24}$")]) -> Any:
            """A run's status: queued, running, success, failed, error or cancelled; a training run's summary names
            its model."""
            try:
                found = await ctx.deps.services.get_run(ctx.deps.caller, run)
            except MlError as exc:
                return failure(exc)
            if found["kind"] == "train" and found.get("model"):
                ctx.deps.state.run = run
            return {k: found[k] for k in ("id", "kind", "status", "model", "summary", "error")}

        @toolset.tool
        async def get_model(ctx: RunContext[MlDeps], model: Annotated[str | None, Field(
                pattern=r"^model-[a-f0-9]{24}$")] = None) -> Any:
            """A trained model's report: the verdict, the candidates and the rule that chose, the test figures, the
            threshold, what the model relies on, and its findings with ids."""
            model = model or ctx.deps.state.model
            if not model:
                return {"error": "There is no model yet: the person trains the plan with its Approve button.",
                        "code": "no_model"}
            try:
                found = await ctx.deps.services.get_model(ctx.deps.caller, model)
            except MlError as exc:
                return failure(exc)
            ctx.deps.state.model = model
            return ToolReturn(return_value=model_for_llm(found), metadata=[snapshot(ctx.deps.state)])

        @toolset.tool
        async def score_table(ctx: RunContext[MlDeps], database: Annotated[str, Field(max_length=100)],
                              namespace: Annotated[list[Name], Field(min_length=1, max_length=8)], table: Name,
                              output_table: Name, output_namespace: Name = "ml_predictions") -> Any:
            """Write the current model's predictions for a table, when the person asks for it. A model whose verdict
            is not usable is refused: the person can choose to use it anyway in the report, never you."""
            if not ctx.deps.state.model:
                return {"error": "There is no model yet.", "code": "no_model"}
            try:
                run = await ctx.deps.services.score_table(
                    ctx.deps.caller, ctx.deps.state.model, database, namespace, table,
                    {"namespace": [output_namespace], "table": output_table}, wait=300)
                if run.get("status") == "success":
                    run = await ctx.deps.services.get_run(ctx.deps.caller, run["id"])
            except MlError as exc:
                return failure(exc)
            out = {k: run[k] for k in ("id", "status", "output", "summary", "error")}
            if run.get("inspection"):
                out["inspection"] = inspection_summary(run["inspection"])
            return out

        return toolset
