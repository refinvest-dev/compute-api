"""Fenced, payload-free Analytics runtime cleanup capability (ADR-105 C2)."""

from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True)
class DeleteAnalyticsRuntime:
    run_id: str
    ledger_revision_id: str
    request_id: str
    generation: int

    def __post_init__(self) -> None:
        if any(
            not value or len(value) > 128
            for value in (self.run_id, self.ledger_revision_id, self.request_id)
        ):
            raise ValueError("Invalid cleanup identity")
        if self.generation <= 0:
            raise ValueError("Invalid cleanup generation")


@dataclass(frozen=True, slots=True)
class AnalyticsRuntimeAbsence:
    identity: DeleteAnalyticsRuntime
    verified_at: datetime | None


class AnalyticsRuntimeDeletion(Protocol):
    def purge(self, command: DeleteAnalyticsRuntime) -> AnalyticsRuntimeAbsence: ...
