"""The agent's AG-UI endpoint, for the CopilotKit runtime only (internal port 3020, never published).

A request must carry the runtime key (only the runtime has it) and a run ticket, which the gateway
minted for a signed-in browser session and the runtime forwards unchanged. The ticket leads to the
session and a fresh Keycloak token; the person's teams are read from the Bridge again for every run.
The agent itself is defined in `teacher.yaml`.

Every answer passes the code checks `grounded` and `cited` (checks.py, in the Teaching capability). A run that
fails or is refused ends in a RUN_ERROR the chat shows: a plain sentence for what went wrong, never a provider's
raw reply. Only a caller without the runtime key gets a bare HTTP 401.
"""

import hmac
import json
import logging
from pathlib import Path

from ag_ui.core import RunErrorEvent
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, Response
from pydantic_ai import Agent, exceptions
from pydantic_ai.ui.ag_ui import AGUIAdapter, AGUIEventStream

from ..errors import CODES, MlError
from .capability import Teaching
from .deps import MlDeps, MlState
from .models import resolve_model

AGENT_FILE = Path(__file__).parent / "teacher.yaml"
MAX_BODY = 2 * 1024 * 1024
LOG = logging.getLogger(__name__)


# The most specific class first: a quota error is not a rate limit, a context window error is a rejected request.
FAILURES = [
    (exceptions.ModelQuotaExceededError, "llm_quota",
     "The LLM provider refused the request: the account in llm.env has no credit or quota left. "
     "An administrator of this installation can top it up or set another model."),
    (exceptions.ModelAuthenticationError, "llm_key",
     "The LLM provider did not accept the key in llm.env. An administrator of this installation can replace it."),
    (exceptions.ModelContextWindowExceededError, "llm_context",
     "The conversation is too long for the model. Start a new conversation."),
    (exceptions.ModelNotFoundError, "llm_model",
     "The LLM provider does not know the model in llm.env. An administrator of this installation can correct it."),
    (exceptions.ModelRateLimitError, "llm_busy",
     "The LLM provider asks to slow down. Wait a minute and send your message again."),
    ((exceptions.ModelUnavailableError, exceptions.ModelServerError, exceptions.ModelConnectionError,
      exceptions.ModelRequestTimeout), "llm_unavailable",
     "The LLM provider cannot be reached or is not available. Try again in a minute."),
]


def failure(error):
    """The code and plain sentence the chat shows for an error that ended a run."""
    for kinds, code, message in FAILURES:
        if isinstance(error, kinds):
            return code, message
    if isinstance(error, exceptions.ModelHTTPError) and error.status_code == 402:
        return FAILURES[0][1], FAILURES[0][2]
    return "agent_error", "The agent stopped on an error. Send your message again, or start a new conversation."


class TeacherEvents(AGUIEventStream):
    async def on_error(self, error):
        self._error = True
        code, message = failure(error)
        status = getattr(error, "status_code", None)
        LOG.warning("A chat run failed (%s%s): %s", type(error).__name__, f", HTTP {status}" if status else "", code)
        yield RunErrorEvent(message=message, code=code, timestamp=self._get_timestamp())


class TeacherAdapter(AGUIAdapter):
    def build_event_stream(self):
        return TeacherEvents(self.run_input, accept=self.accept, ag_ui_version=self.ag_ui_version,
                             include_usage=self.include_usage, manage_system_prompt=self.manage_system_prompt,
                             preserve_file_data=self.preserve_file_data)


def create_agent(settings, path=AGENT_FILE, model=None):
    return Agent.from_file(path, deps_type=MlDeps, custom_capability_types=[Teaching],
                           model=model or resolve_model(settings).model, defer_model_check=True)


def create_agent_app(settings, services, login, tickets, agent=None, model=None):
    agent = agent or create_agent(settings, model=model)
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def refuse(status, message, code=None):
        # The runtime turns any HTTP error into "HTTP 401: {...}" for the chat; a RUN_ERROR reaches it as written.
        event = {"type": "RUN_ERROR", "message": message, "code": code or CODES.get(status, "internal_error")}
        return Response(f"data: {json.dumps(event)}\n\n", media_type="text/event-stream")

    @app.get("/health")
    def health():
        return {"status": "ok"}

    @app.post("/")
    async def run(request: Request):
        if not settings.runtime_key or not hmac.compare_digest(
                request.headers.get("x-ml-runtime-key", "").encode(), settings.runtime_key.encode()):
            return JSONResponse({"error": "Unknown caller.", "code": "unauthorized"}, status_code=401)
        if int(request.headers.get("content-length") or 0) > MAX_BODY:
            return refuse(413, "The conversation is too long. Clear it and start again.")
        found = tickets.resolve(request.headers.get("x-ml-run-ticket"))
        if found is None:
            return refuse(401, "The run ticket expired. Reload the page.")
        session_id, subject = found
        try:
            caller = await login.caller(session_id)
            if caller.subject != subject:
                return refuse(401, "The run ticket belongs to another session.")
            me = await services.me(caller, fresh=True)
        except MlError as exc:
            return refuse(exc.status, str(exc), exc.code)
        deps = MlDeps(state=MlState(), caller=caller, services=services, me=me)
        return await TeacherAdapter.dispatch_request(request, agent=agent, deps=deps)

    return app
