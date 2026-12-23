"""Serialize a permanent Run fence with create; verify resources before deleting live rows."""

from __future__ import annotations

from typing import Any, cast

from psycopg import connect
from psycopg.rows import dict_row

from refinvest.application.analytics_deletion import (
    AnalyticsRuntimeAbsence,
    DeleteAnalyticsRuntime,
)
from refinvest.application.analytics_jobs import AnalyticsJobConflict
from refinvest.persistence.postgres.analytics_executions import (
    analytics_run_lock,
    release_gone_executions,
)

# Every table that may hold Run data keys on job_id; absence is checked, not assumed from cascade.
_JOB_SCOPED_TABLES = (
    "trading_analytics_attempts",
    "trading_analytics_idempotency",
    "trading_analytics_grant_updates",
    "trading_analytics_cancellations",
    "trading_analytics_payloads",
    "trading_analytics_ack_receipts",
    "trading_analytics_executions",
)


class PostgresAnalyticsRuntimeDeletion:
    def __init__(self, database_url: str) -> None:
        self._database_url = database_url

    def _connection(self) -> Any:
        return connect(self._database_url, row_factory=cast(Any, dict_row))

    def delete_expired_receipts(self, limit: int) -> int:
        if limit <= 0:
            raise ValueError("Cleanup limit must be positive")
        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """SELECT core_analysis_run_id FROM trading_analytics_deletions
                WHERE verified_absent_at < CURRENT_TIMESTAMP - INTERVAL '180 days'
                ORDER BY verified_absent_at LIMIT %s""",
                (limit,),
            )
            candidates = [row["core_analysis_run_id"] for row in cursor.fetchall()]
            deleted = 0
            for run_id in candidates:
                analytics_run_lock(cursor, run_id)
                cursor.execute(
                    """DELETE FROM trading_analytics_deletions d
                    WHERE d.core_analysis_run_id=%s
                    AND d.verified_absent_at < CURRENT_TIMESTAMP - INTERVAL '180 days'
                    AND NOT EXISTS (SELECT 1 FROM trading_analytics_jobs j
                        WHERE j.core_analysis_run_id=d.core_analysis_run_id)""",
                    (run_id,),
                )
                deleted += cursor.rowcount
            return deleted

    def purge(self, command: DeleteAnalyticsRuntime) -> AnalyticsRuntimeAbsence:
        with self._connection() as connection, connection.cursor() as cursor:
            analytics_run_lock(cursor, command.run_id)
            cursor.execute(
                "SELECT ledger_revision_id FROM trading_analytics_deletions "
                "WHERE core_analysis_run_id=%s",
                (command.run_id,),
            )
            saved = cursor.fetchone()
            if saved is not None and saved["ledger_revision_id"] != command.ledger_revision_id:
                raise AnalyticsJobConflict("Cleanup source identity conflict")
            cursor.execute(
                "SELECT deletion_generation FROM trading_analytics_deletion_receipts "
                "WHERE core_analysis_run_id=%s AND deletion_request_id=%s",
                (command.run_id, command.request_id),
            )
            receipt = cursor.fetchone()
            if receipt is not None and receipt["deletion_generation"] != command.generation:
                raise AnalyticsJobConflict("Cleanup request generation conflict")
            cursor.execute(
                "SELECT job_id,ledger_revision_id,status,lease_generation "
                "FROM trading_analytics_jobs WHERE core_analysis_run_id=%s FOR UPDATE",
                (command.run_id,),
            )
            jobs = cursor.fetchall()
            if any(row["ledger_revision_id"] != command.ledger_revision_id for row in jobs):
                raise AnalyticsJobConflict("Cleanup job identity conflict")
            # Identity is settled; from here the fence is persisted and survives a retry.
            cursor.execute(
                "INSERT INTO trading_analytics_deletions(core_analysis_run_id,ledger_revision_id) "
                "VALUES (%s,%s) ON CONFLICT DO NOTHING",
                (command.run_id, command.ledger_revision_id),
            )
            cursor.execute(
                "INSERT INTO trading_analytics_deletion_receipts("
                "core_analysis_run_id,deletion_request_id,deletion_generation) "
                "VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                (command.run_id, command.request_id, command.generation),
            )
            # The flag fences heartbeat, failure, publication and re-claim; the row stays so a
            # running worker can still be observed, and the status is not rewritten to CANCELLED.
            cursor.execute(
                """UPDATE trading_analytics_jobs SET cancellation_requested=TRUE,
                retry_available=FALSE,grants_encrypted=NULL,grants_expire_at=NULL,
                updated_at=CURRENT_TIMESTAMP WHERE core_analysis_run_id=%s""",
                (command.run_id,),
            )
            job_ids = [str(row["job_id"]) for row in jobs]
            live = release_gone_executions(cursor, job_ids) or _has_unverified_claim(cursor, jobs)
            if live:
                return AnalyticsRuntimeAbsence(command, None)
            cursor.execute(
                "DELETE FROM trading_analytics_jobs WHERE core_analysis_run_id=%s",
                (command.run_id,),
            )
            if job_ids and _any_resource_left(cursor, command.run_id, job_ids):
                raise RuntimeError("Analytics runtime resources remain after deletion")
            cursor.execute(
                """UPDATE trading_analytics_deletions SET
                verified_absent_at=COALESCE(verified_absent_at,CURRENT_TIMESTAMP),
                last_confirmed_at=CURRENT_TIMESTAMP WHERE core_analysis_run_id=%s
                RETURNING verified_absent_at""",
                (command.run_id,),
            )
            row = cursor.fetchone()
            assert row is not None
            return AnalyticsRuntimeAbsence(command, row["verified_absent_at"])


def _has_unverified_claim(cursor: Any, jobs: list[dict[str, Any]]) -> bool:
    """A RUNNING job claimed before migration 0019 has no guard; its worker cannot be ruled out."""
    for job in jobs:
        if job["status"] != "RUNNING" or job["lease_generation"] <= 0:
            continue
        cursor.execute(
            "SELECT 1 FROM trading_analytics_executions WHERE job_id=%s AND lease_generation=%s",
            (job["job_id"], job["lease_generation"]),
        )
        if cursor.fetchone() is None:
            return True
    return False


def _any_resource_left(cursor: Any, run_id: str, job_ids: list[str]) -> bool:
    cursor.execute("SELECT 1 FROM trading_analytics_jobs WHERE core_analysis_run_id=%s", (run_id,))
    if cursor.fetchone() is not None:
        return True
    for table in _JOB_SCOPED_TABLES:
        cursor.execute(
            f"SELECT 1 FROM {table} WHERE job_id = ANY(%s::uuid[]) LIMIT 1",  # noqa: S608
            (job_ids,),
        )
        if cursor.fetchone() is not None:
            return True
    return False
