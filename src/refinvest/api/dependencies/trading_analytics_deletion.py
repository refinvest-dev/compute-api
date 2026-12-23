"""Analytics deletion repository composition, independent of payload encryption keys."""

from typing import Annotated

from fastapi import Depends, HTTPException

from refinvest.app.config import Settings, get_settings
from refinvest.application.analytics_deletion import AnalyticsRuntimeDeletion
from refinvest.persistence.postgres.analytics_deletion import PostgresAnalyticsRuntimeDeletion


def analytics_deletion_repository(
    settings: Annotated[Settings, Depends(get_settings)],
) -> AnalyticsRuntimeDeletion:
    if settings.database_url is None:
        raise HTTPException(status_code=503, detail="Deletion store is unavailable")
    return PostgresAnalyticsRuntimeDeletion(settings.database_url)
