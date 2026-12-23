"""Run fence lock and worker execution evidence shared by Analytics create, claim and deletion."""

from __future__ import annotations

import os
from socket import gethostname
from typing import Any

from refinvest.adapters.normalization.process_identity import process_identity


def analytics_run_lock(cursor: Any, run_id: str) -> None:
    """Serialize create, deletion and receipt expiry of one Run; always taken before other locks."""
    cursor.execute(
        "SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ("analytics-run:" + run_id,)
    )


def bind_current_process(cursor: Any, job_id: str, lease_generation: int, lease_owner: str) -> None:
    """Record the claiming process in the claim transaction, so a claim never lacks a guard."""
    try:
        identity = process_identity(os.getpid())
    except OSError:
        identity = None
    cursor.execute(
        """
        INSERT INTO trading_analytics_executions
            (job_id,lease_generation,lease_owner,host_name,process_pid,process_identity)
        VALUES (%s,%s,%s,%s,%s,%s)
        """,
        (job_id, lease_generation, lease_owner, gethostname(), os.getpid(), identity),
    )


def worker_process_is_gone(host: str | None, pid: int | None, identity: str | None) -> bool:
    """True only when this host observes that the recorded process birth no longer exists.

    A different or unknown host, a missing identity or an unreadable process is never absence.
    A reused PID has a different birth identity and therefore does not keep the guard alive.
    """
    if host != gethostname() or pid is None or identity is None:
        return False
    try:
        return process_identity(pid) != identity
    except OSError:
        return False


def release_gone_executions(cursor: Any, job_ids: list[str]) -> bool:
    """Release guards of vanished processes; return True while any guard is still unreleased.

    The cursor must use dict rows.
    """
    if not job_ids:
        return False
    cursor.execute(
        """
        SELECT job_id,lease_generation,host_name,process_pid,process_identity
        FROM trading_analytics_executions
        WHERE job_id = ANY(%s::uuid[]) AND released_at IS NULL FOR UPDATE
        """,
        (job_ids,),
    )
    live = False
    for row in cursor.fetchall():
        if worker_process_is_gone(row["host_name"], row["process_pid"], row["process_identity"]):
            cursor.execute(
                "UPDATE trading_analytics_executions SET released_at=CURRENT_TIMESTAMP "
                "WHERE job_id=%s AND lease_generation=%s",
                (row["job_id"], row["lease_generation"]),
            )
        else:
            live = True
    return live
