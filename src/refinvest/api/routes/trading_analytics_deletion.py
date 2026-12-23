"""Internal Analytics runtime cleanup transport; cancellation acknowledgement is not absence."""

from typing import Annotated

from fastapi import APIRouter, Depends, Path
from fastapi.responses import JSONResponse

from refinvest.api.dependencies.trading_analytics_deletion import analytics_deletion_repository
from refinvest.api.dependencies.trading_identity import TradingIdentityRoute, trading_http_error
from refinvest.api.schemas.trading_analytics_deletion import (
    AnalyticsRuntimeDeletionRequest,
    AnalyticsRuntimeDeletionResponse,
)
from refinvest.api.security import require_internal_api_key
from refinvest.application.analytics_deletion import (
    AnalyticsRuntimeDeletion,
    DeleteAnalyticsRuntime,
)
from refinvest.application.analytics_jobs import AnalyticsJobConflict

router = APIRouter(
    dependencies=[Depends(require_internal_api_key)], route_class=TradingIdentityRoute
)


@router.put(
    "/trading-review/analytics-runs/{coreAnalysisRunId}/deletion",
    operation_id="deleteTradingAnalyticsRuntime",
    response_model=None,
)
def delete_analytics_runtime(
    coreAnalysisRunId: Annotated[str, Path(min_length=1, max_length=128)],
    body: AnalyticsRuntimeDeletionRequest,
    repository: Annotated[AnalyticsRuntimeDeletion, Depends(analytics_deletion_repository)],
) -> AnalyticsRuntimeDeletionResponse | JSONResponse:
    command = DeleteAnalyticsRuntime(
        coreAnalysisRunId,
        body.ledgerRevisionId,
        body.deletionRequestId,
        body.deletionGeneration,
    )
    try:
        result = repository.purge(command)
        if result.identity != command:
            raise RuntimeError("Deletion response identity mismatch")
    except AnalyticsJobConflict:
        return trading_http_error(409, "DELETION_IDENTITY_CONFLICT", "Deletion identity conflicts")
    except Exception:
        return trading_http_error(
            503, "TEMPORARY_DEPENDENCY_FAILURE", "Runtime deletion is unavailable", True
        )
    return AnalyticsRuntimeDeletionResponse(
        **body.model_dump(),
        coreAnalysisRunId=command.run_id,
        state="ABSENT" if result.verified_at is not None else "PENDING",
        verifiedAbsentAt=result.verified_at,
        retryAfterSeconds=None if result.verified_at is not None else 5,
    )
