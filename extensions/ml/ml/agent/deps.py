"""What one agent run knows: the shared UI state, and server-side context the browser never sets.

AG-UI sends the UI's state with every run: the team and environment, the table, the profile, the
plan and the model the conversation is about. Each is re-checked through the services, with the
person's own roles, before it is used, so a forged state reads nothing more than they could anyway.
"""

from dataclasses import dataclass, field
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

ID = {"profile": r"^run-[a-f0-9]{24}$", "plan": r"^plan-[a-f0-9]{24}$", "model": r"^model-[a-f0-9]{24}$",
      "run": r"^run-[a-f0-9]{24}$"}


class Table(BaseModel):
    model_config = ConfigDict(extra="ignore")
    database: str = Field(max_length=100)
    namespace: list[str] = Field(max_length=8)
    table: str = Field(max_length=128)


class MlState(BaseModel):
    model_config = ConfigDict(extra="ignore")

    team: str | None = Field(default=None, pattern=r"^team-[a-f0-9]{32}$")
    environment: str | None = Field(default=None, pattern=r"^(development|acceptance|production)$")
    source: Table | None = None
    profile: str | None = Field(default=None, pattern=ID["profile"])
    plan: str | None = Field(default=None, pattern=ID["plan"])
    version: int | None = None
    model: str | None = Field(default=None, pattern=ID["model"])
    run: str | None = Field(default=None, pattern=ID["run"])

    @field_validator("team", "environment", "source", "profile", "plan", "version", "model", "run", mode="wrap")
    @classmethod
    def forgiving(cls, value, handler):
        # An outdated or tampered UI state starts over instead of failing the run.
        try:
            return handler(value)
        except ValidationError:
            return None


@dataclass
class MlDeps:
    state: MlState
    caller: Any = field(repr=False)
    services: Any = field(repr=False)
    me: dict | None = field(default=None, repr=False)
    retried: bool = False
