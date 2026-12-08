"""The one job the user portal sends to sql-worker: built by the SQL service, checked by the worker, read by the runner.

Every limit is set by the user portal (its SQL_* settings), so none has a default here, and an unknown field is
refused rather than silently dropped.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class WorkerJob(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    queryId: str
    mode: Literal["read", "write"]
    sql: str
    catalogToken: str
    catalogUri: str
    internalS3Endpoint: str
    publicS3Endpoints: list[str] = []
    ownedDatabases: list[dict] = []
    sharedDatabases: list[dict] = []
    defaultDatabase: str | None = None
    limit: int = Field(ge=1)
    maxBytes: int = Field(ge=1)
    timeout: int = Field(ge=1, le=600)
    threads: int = Field(ge=1)
    memory: str
