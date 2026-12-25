"""The chat agent through its AG-UI endpoint, as the CopilotKit runtime calls it, with the scripted teacher.

The tests play the chat UI: they answer the frontend tools (ask_person with the person's answer, the
show_* components with "shown") and send the whole conversation back, as CopilotKit does.
"""

import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from evals.traps import by_name
from ml.agent import checks
from ml.agent.capability import seen
from ml.auth import Session
from tests.conftest import TEAM, make_stack
from tests.lakehouse import put

FRONTEND = ["ask_person", "show_profile", "show_finding", "show_plan", "show_concept", "show_comparison",
            "show_threshold"]
TOOLS = [{"name": name, "description": name, "parameters": {"type": "object", "properties": {}}} for name in FRONTEND]


@pytest.fixture
def chat(tmp_path, monkeypatch):
    _, bridge, app = make_stack(tmp_path, monkeypatch, model="test:teacher", allow_test_model=True)
    with TestClient(app) as client:
        yield app, client, bridge


def signed_in(app, user="bob"):
    session_id = f"session-{user}"
    app.state.login.sessions[session_id] = Session(user, "", time.monotonic() + 600, time.monotonic())
    return app.state.tickets.issue(session_id, f"sub-{user}")


def events(response):
    return [json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")]


class Conversation:
    """The messages and state of one chat thread, built from the agent's events as the UI builds them."""

    def __init__(self, app, user="bob"):
        self.app, self.user = app, user
        self.messages, self.state, self.counter = [], {}, 0

    def id(self):
        self.counter += 1
        return f"m{self.counter}"

    def say(self, text):
        self.messages.append({"id": self.id(), "role": "user", "content": text})
        return self.run()

    def answer(self, call, value):
        self.messages.append({"id": self.id(), "role": "tool", "toolCallId": call, "content": json.dumps(value)})
        return self.run()

    def run(self, key="r" * 40):
        client = TestClient(self.app.state.agent_app)
        body = {"threadId": "thread-1", "runId": self.id(), "state": self.state, "tools": TOOLS, "context": [],
                "forwardedProps": {}, "messages": self.messages}
        found = events(client.post("/", json=body, headers={
            "x-ml-runtime-key": key, "x-ml-run-ticket": signed_in(self.app, self.user),
            "accept": "text/event-stream"}))
        calls, text = {}, []
        for event in found:
            kind = event["type"]
            if kind == "TOOL_CALL_START":
                calls[event["toolCallId"]] = {"id": event["toolCallId"], "type": "function",
                                              "function": {"name": event["toolCallName"], "arguments": ""}}
            elif kind == "TOOL_CALL_ARGS":
                calls[event["toolCallId"]]["function"]["arguments"] += event["delta"]
            elif kind == "TOOL_CALL_END":
                self.messages.append({"id": self.id(), "role": "assistant", "toolCalls": [
                    calls[event["toolCallId"]]]})
            elif kind == "TOOL_CALL_RESULT":
                self.messages.append({"id": self.id(), "role": "tool", "toolCallId": event["toolCallId"],
                                      "content": event["content"]})
            elif kind == "TEXT_MESSAGE_CONTENT":
                text.append(event["delta"])
            elif kind == "STATE_SNAPSHOT":
                self.state = event["snapshot"]
        if text:
            self.messages.append({"id": self.id(), "role": "assistant", "content": "".join(text)})
        names = [c["function"]["name"] for c in calls.values()]
        pending = next((c for c in reversed(list(calls.values())) if c["function"]["name"] in FRONTEND), None)
        return names, pending, "".join(text), found


def test_the_scripted_teacher_walks_the_conversation(chat):
    app, client, _ = chat
    put(app.state.catalog, "marts", "customers", by_name("churn_leak").table)
    client.post(f"/api/v1/teams/{TEAM}/environments/development", headers={"Authorization": "Bearer alice"})
    talk = Conversation(app)
    names, pending, _, found = talk.say("Help me predict which customers cancel.")
    assert found[0]["type"] == "RUN_STARTED" and found[-1]["type"] == "RUN_FINISHED"
    assert names == ["list_source_tables", "select_table", "ask_person"]
    assert talk.state["source"]["table"] == "customers" and talk.state["profile"].startswith("run-")
    assert json.loads(pending["function"]["arguments"])["topic"] == "target"
    names, pending, _, _ = talk.answer(pending["id"], {"topic": "target", "answer": "churned"})
    assert names == ["profile_with_target", "show_profile"]
    profiled = json.loads(next(m["content"] for m in talk.messages if m.get("role") == "tool" and
                               "draft" in m["content"]))
    # The LLM sees statistics and masked examples, never rows: no identifier's values.
    assert "C10" not in json.dumps(profiled) and profiled["findings"]
    names, pending, _, _ = talk.answer(pending["id"], "shown")
    assert names == ["save_plan", "show_plan"]
    assert talk.state["plan"].startswith("plan-") and talk.state["version"] == 1
    names, pending, text, _ = talk.answer(pending["id"], "shown")
    assert names == [] and "Approve" in text
    leak = next(f for f in profiled["findings"] if f["code"] == "LEAKAGE_SUSPECT")
    assert f"[{leak['id']}]" in text
    # The plan is saved with the person's answer, and nothing trained: approval is the person's button.
    plan = client.get(f"/api/v1/plans/{talk.state['plan']}", headers={"Authorization": "Bearer bob"}).json()
    assert plan["interview"] == {"target": "churned"} and plan["lastRun"] is None
    run = client.post(f"/api/v1/plans/{plan['id']}/train", json={"wait": 120},
                      headers={"Authorization": "Bearer bob"}).json()
    assert run["status"] == "success"
    names, pending, _, _ = talk.say(f"The training run {run['id']} finished: model {run['model']}.")
    assert names == ["get_model", "show_comparison"]
    names, _, text, _ = talk.answer(pending["id"], "shown")
    assert "verdict is usable" in text and "patterns" in text


def test_the_narration_check_retries_once(chat):
    """A figure that no cited finding holds sends the answer back once, with what failed."""
    from pydantic_ai.messages import ModelResponse, TextPart
    from pydantic_ai.models.function import FunctionModel

    from ml.agent.agui import create_agent
    from ml.agent.deps import MlDeps, MlState

    app, _, _ = chat
    answers = iter(["The model finds 73% of the leavers on the test part.", "It finds most of the leavers."])
    prompts = []

    def model(messages, info):
        prompts.append(messages[-1])
        return ModelResponse(parts=[TextPart(next(answers))])

    services = app.state.services
    agent = create_agent(services.settings, model=FunctionModel(model))
    result = agent.run_sync("How good is it?", deps=MlDeps(state=MlState(), caller=SimpleNamespace(token="bob"),
                                                           services=services, me={}))
    assert result.output == "It finds most of the leavers."
    assert "73%" in str(prompts[-1]) and "citation rule" in str(prompts[-1])


def test_checks_read_the_findings_and_answers_from_the_conversation():
    from pydantic_ai.messages import ModelRequest, ToolReturnPart

    finding = {"id": "F-abc123-2", "code": "TEST_RESULTS", "column": None, "evidence": {"test": 0.4591}}
    messages = [ModelRequest(parts=[ToolReturnPart("get_model", {"findings": [finding]}, tool_call_id="a")]),
                ModelRequest(parts=[ToolReturnPart("ask_person", {"topic": "costs", "answer": "a miss costs 40 euro"},
                                                   tool_call_id="b")])]
    findings, answers, _ = seen(messages)
    assert set(findings) == {"F-abc123-2"}
    good = checks.check_answer("It reaches 0.46 on the test part [F-abc123-2], and a miss costs 40 euro.\n\n"
                               "The test part is 20% of the rows, from 2025-01-01 on.", findings, answers, [0.2])
    assert good["grounded"] and good["cited"], good
    bad = checks.check_answer("It reaches 0.91 on the test part [F-abc123-2].", findings, answers)
    assert not bad["grounded"] and bad["ungrounded"][0]["figure"] == "0.91"
    unknown = checks.check_answer("It reaches 0.46 [F-ffffff-9].", findings, answers)
    assert not unknown["grounded"] and unknown["unknownCitations"] == ["F-ffffff-9"]


def test_only_the_runtime_with_a_valid_ticket_reaches_the_agent(chat):
    app, _, _ = chat
    client = TestClient(app.state.agent_app)
    body = {"threadId": "t", "runId": "r", "state": {}, "tools": [], "context": [], "forwardedProps": {},
            "messages": [{"id": "m", "role": "user", "content": "hi"}]}
    assert client.post("/", json=body, headers={"x-ml-runtime-key": "wrong"}).status_code == 401
    # A refused run is a RUN_ERROR with a sentence the chat shows as it is.
    refused = events(client.post("/", json=body, headers={"x-ml-runtime-key": "r" * 40,
                                                         "x-ml-run-ticket": "forged"}))
    assert refused == [{"type": "RUN_ERROR", "message": "The run ticket expired. Reload the page.",
                        "code": "unauthorized"}]


def test_the_gateway_proxies_only_the_chat_routes(chat):
    app, client, _ = chat
    session_id = "session-bob"
    app.state.login.sessions[session_id] = Session("bob", "", time.monotonic() + 600, time.monotonic())
    client.cookies.set("iceberg_ml_session", session_id)
    headers = {"x-iceberg-ml": "1"}
    assert client.post("/api/copilotkit/agent/other/run", json={"threadId": "t-1"}, headers=headers).status_code == 404
    assert client.post("/api/copilotkit/agent/teacher/run", json={"threadId": "t-1"}).json()["code"] == "csrf"
    assert client.post("/api/copilotkit/agent/teacher/run", json={}, headers=headers).status_code == 422


def test_a_term_is_explained_by_its_card_or_in_the_sentence_that_first_uses_it():
    def unexplained(texts, shown=()):
        return checks.unexplained_terms(list(enumerate(texts)), lambda turn: set(shown))

    assert unexplained(["The plan uses cross-validation (several rounds on parts of the training rows)."]) == set()
    assert unexplained(["A baseline, which always guesses the most common answer, is the bar."]) == set()
    assert unexplained(["Leakage means the answer is hidden in an input."]) == set()
    assert unexplained(["So I see no sign of leakage."]) == {"leakage"}
    assert unexplained(["So I see no sign of leakage."], shown=("leakage",)) == set()
    # Only the first use counts: explaining it later is too late.
    assert unexplained(["No leakage here.", "Leakage means the answer is in an input."]) == {"leakage"}


@pytest.mark.parametrize("error, code, says", [
    ("quota", "llm_quota", "no credit or quota left"),
    ("crash", "agent_error", "stopped on an error"),
])
def test_a_failing_llm_ends_the_run_with_a_plain_error(chat, error, code, says):
    """The chat shows the RUN_ERROR's message: what went wrong in plain words, never the provider's reply."""
    from pydantic_ai import exceptions
    from pydantic_ai.models.function import FunctionModel

    from ml.agent.agui import create_agent, create_agent_app

    app, _, _ = chat

    async def model(messages, info):  # the chat streams
        if error == "quota":
            raise exceptions.ModelHTTPError(402, "some-model", {"error": {"message": "key sk-or-123 is out"}})
        raise RuntimeError("traceback with sk-or-123")
        yield ""

    settings = app.state.services.settings
    app.state.agent_app = create_agent_app(settings, app.state.services, app.state.login, app.state.tickets,
                                           create_agent(settings, model=FunctionModel(stream_function=model)))
    _, _, _, found = Conversation(app).say("Help me predict churn.")
    assert found[-1]["type"] == "RUN_ERROR" and found[-1]["code"] == code and says in found[-1]["message"]
    assert "sk-or-123" not in json.dumps(found)
