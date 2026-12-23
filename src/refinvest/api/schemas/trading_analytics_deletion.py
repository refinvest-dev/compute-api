"""Internal Analytics runtime deletion request and receipt transport models."""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class AnalyticsRuntimeDeletionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    ledgerRevisionId: str = Field(min_length=1, max_length=128)
    deletionRequestId: str = Field(min_length=1, max_length=128)
    deletionGeneration: int = Field(ge=1)


class AnalyticsRuntimeDeletionResponse(AnalyticsRuntimeDeletionRequest):
    coreAnalysisRunId: str
    state: Literal["PENDING", "ABSENT"]
    verifiedAbsentAt: datetime | None
    retryAfterSeconds: int | None
