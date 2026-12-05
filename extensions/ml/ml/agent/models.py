"""The LLM behind the agent: `LLM_MODEL`, or a scripted stand-in for tests and CI.

`LLM_MODEL` is any Pydantic AI model string (`openai:`, `anthropic:`, `google:`, `bedrock:`, …) plus
`anthropic-bedrock:<model id>`, Claude through the Anthropic client on Amazon Bedrock. A model that
cannot be built (unknown, no key, SDK missing) never stops the gateway: the chat answers with what is
missing instead, and the REST API and MCP server keep working.

`LLM_MODEL=test:teacher` (only with `ML_ALLOW_TEST_MODEL=1`) walks the conversation the same way every
time, without an LLM (scripted.py): it picks the first table, asks for the target, profiles with it,
briefs with citations, saves the drafted plan and shows it; after "training finished" it reads the
model and explains it. It exercises the whole path from the chat UI through the runtime and the agent
to the runs and back.
"""

import logging
import re
from dataclasses import dataclass

from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models import Model, infer_model
from pydantic_ai.models.function import FunctionModel

from ..errors import MlError
from .scripted import scripted, scripted_stream

LOG = logging.getLogger(__name__)


def build_model(settings):
    if settings.model.startswith("test:"):
        if not settings.allow_test_model or settings.model != "test:teacher":
            raise MlError(503, "The scripted test model needs LLM_MODEL=test:teacher and ML_ALLOW_TEST_MODEL=1.",
                          "misconfigured")
        return FunctionModel(scripted, stream_function=scripted_stream, model_name="test:teacher")
    prefix, _, name = settings.model.partition(":")
    if prefix == "anthropic-bedrock":
        # Pydantic AI has no model string for the Anthropic client on Bedrock. It reads
        # AWS_BEARER_TOKEN_BEDROCK or the AWS credential chain, and AWS_REGION.
        from anthropic import AsyncAnthropicBedrockMantle
        from pydantic_ai.models.anthropic import AnthropicModel
        from pydantic_ai.providers.anthropic import AnthropicProvider
        return AnthropicModel(name, provider=AnthropicProvider(anthropic_client=AsyncAnthropicBedrockMantle()))
    return infer_model(settings.model)


@dataclass(frozen=True)
class ModelChoice:
    model: Model
    status: str  # ready, not_configured, unknown_model, missing_credentials, missing_package or misconfigured
    problem: str | None = None


def problem_text(exc):
    """The first sentence of the error, without Pydantic AI's hint to try its keyless test model."""
    text = str(exc).split(" To try Pydantic AI", 1)[0].strip()
    first = re.split(r"(?<=\.)\s", text, maxsplit=1)[0][:200]
    return first if first.endswith(".") else first + "."


def unavailable(message):
    async def stream(messages, info):
        yield message

    return FunctionModel(lambda messages, info: ModelResponse(parts=[TextPart(message)]), stream_function=stream,
                         model_name="unavailable")


def resolve_model(settings):
    try:
        model = build_model(settings)
    except Exception as exc:  # noqa: BLE001 - a broken LLM setting must not stop the API and MCP server
        problem = problem_text(exc)
        if isinstance(exc, ImportError):
            status = "missing_package"
        elif isinstance(exc, MlError):
            status = "misconfigured"
        elif not settings.model_configured:
            status, problem = "not_configured", "LLM_MODEL is not set."
        elif problem.startswith("Unknown model"):
            status = "unknown_model"
        else:
            status = "missing_credentials"
        LOG.error("The chat has no LLM: %s", problem if status == "not_configured" else f"{settings.model}: {problem}")
        message = (f"The chat has no working LLM yet: {problem} The platform administrator sets LLM_MODEL and its "
                   "credentials in this extension's llm.env. The REST API and MCP server work without it.")
        return ModelChoice(unavailable(message), status, problem)
    LOG.info("Chat model: %s", settings.model)
    return ModelChoice(model, "ready")
