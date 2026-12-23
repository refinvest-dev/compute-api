"""ADR-105 C2 against an owned, isolated PostgreSQL database: fence, evidence and absence."""

from __future__ import annotations

import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import timedelta
from threading import Barrier
from typing import Any
from uuid import uuid4

import pytest
from psycopg import connect

from refinvest.adapters.normalization.process_identity import process_identity
from refinvest.application.analytics_deletion import DeleteAnalyticsRuntime
from refinvest.application.analytics_jobs import (
    AnalyticsJobCapacity,
    AnalyticsJobConflict,
    AnalyticsJobUnavailable,
)
from refinvest.application.trading_review_jobs import hash_idempotency_key
from refinvest.contracts.analytics.identity import create_fingerprint
from refinvest.persistence.postgres.analytics_deletion import PostgresAnalyticsRuntimeDeletion
from refinvest.persistence.postgres.trading_analytics_jobs import PostgresAnalyticsJobRepository
from tests.integration.test_postgres_trading_analytics_jobs import _publication
from tests.test_trading_analytics_runtime import _request

URL = os.getenv("REFINVEST_TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(URL is None, reason="Isolated PostgreSQL URL absent")
JOB_TABLES = (
    "trading_analytics_attempts",
    "trading_analytics_idempotency",
    "trading_analytics_grant_updates",
    "trading_analytics_cancellations",
    "trading_analytics_payloads",
    "trading_analytics_ack_receipts",
    "trading_analytics_executions",
)


@pytest.fixture(autouse=True)
def isolated_database_only():
    assert URL is not None
    with connect(URL) as connection:
        # TRUNCATE is only ever issued against the dedicated integration database.
        assert connection.info.dbname == "refinvest_integration"
        connection.execute("TRUNCATE trading_analytics_jobs, trading_analytics_deletions CASCADE")
    yield
    with connect(URL) as connection:
        connection.execute("TRUNCATE trading_analytics_jobs, trading_analytics_deletions CASCADE")


def _jobs(limit: int = 1000) -> PostgresAnalyticsJobRepository:
    assert URL is not None
    return PostgresAnalyticsJobRepository(
        URL, b"A" * 32, active_job_limit=limit, max_payload_bytes=1_000_000
    )


def _create(jobs, request: dict[str, Any], key: str | None = None):
    return jobs.create(
        request, hash_idempotency_key(key or str(uuid4())), create_fingerprint(request)
    )


def _fixture():
    assert URL is not None
    request = _request()
    command = DeleteAnalyticsRuntime(
        request["coreAnalysisRunId"], request["ledgerRevisionId"], str(uuid4()), 1
    )
    return _jobs(), PostgresAnalyticsRuntimeDeletion(URL), request, command


def _count(table: str, job_id: str | None = None) -> int:
    with connect(URL) as connection:
        if job_id is None:
            return connection.execute(f"SELECT count(*) FROM {table}").fetchone()[0]  # noqa: S608
        return connection.execute(
            f"SELECT count(*) FROM {table} WHERE job_id=%s",  # noqa: S608
            (job_id,),
        ).fetchone()[0]


def _no_resources_left() -> None:
    for table in ("trading_analytics_jobs", *JOB_TABLES):
        assert _count(table) == 0, table


def _expire_lease() -> None:
    with connect(URL) as connection:
        connection.execute(
            "UPDATE trading_analytics_jobs SET lease_expires_at=CURRENT_TIMESTAMP-INTERVAL '1 day'"
        )


def _grant_update(jobs, request: dict[str, Any], job_id: str) -> dict[str, Any]:
    return {
        "mode": "REPLACE_QUEUED_GRANTS",
        "expectedGrantRevision": 0,
        "expectedAttemptToken": request["attemptToken"],
        "nextAttemptToken": request["attemptToken"],
        "expectedInputHash": request["expectedInputHash"],
        "versionSetHash": request["targetVersionSet"]["versionSetHash"],
        "deletionGeneration": request["deletionGeneration"],
        "expectedRetryCutoffAt": jobs.get(job_id)["retryCutoffAt"],
        "ledgerRevisionContent": request["ledgerRevisionContent"],
        "reconciliationManifest": request["reconciliationManifest"],
    }


def _grants_cleared(job_id: str) -> bool:
    with connect(URL) as connection:
        return connection.execute(
            "SELECT grants_encrypted IS NULL FROM trading_analytics_jobs WHERE job_id=%s",
            (job_id,),
        ).fetchone()[0]


def test_unknown_job_is_fenced_before_late_create_and_any_key_replay():
    # The create response was lost, so Core never learned a job ID; deletion works from the Run.
    jobs, deletion, request, command = _fixture()
    first = deletion.purge(command)
    assert first.verified_at is not None
    assert deletion.purge(command).verified_at == first.verified_at
    for key in ("a" * 10, "b" * 10, str(uuid4())):
        with pytest.raises(AnalyticsJobConflict, match="RUN_DELETED"):
            _create(jobs, request, key)
    _no_resources_left()
    with pytest.raises(AnalyticsJobConflict):
        deletion.purge(replace(command, generation=2))
    assert deletion.purge(command).verified_at == first.verified_at
    # A new request for the same fenced Run is confirmed again without a new job.
    again = deletion.purge(replace(command, request_id=str(uuid4()), generation=3))
    assert again.verified_at == first.verified_at


def test_create_whose_response_was_lost_is_found_by_run_id_alone():
    jobs, deletion, request, command = _fixture()
    accepted, created = _create(jobs, request, "lost-response")
    assert created  # the caller never saw this response
    assert deletion.purge(command).verified_at is not None
    assert jobs.get(str(accepted["jobId"])) is None
    _no_resources_left()
    with pytest.raises(AnalyticsJobConflict, match="RUN_DELETED"):
        _create(jobs, request, "lost-response")  # the identical retry must not resurrect the job


def test_identity_conflicts_change_nothing():
    jobs, deletion, request, command = _fixture()
    accepted, _ = _create(jobs, request)
    job_id = str(accepted["jobId"])
    with pytest.raises(AnalyticsJobConflict):
        deletion.purge(replace(command, ledger_revision_id="another-revision"))
    assert _count("trading_analytics_deletions") == 0
    assert _count("trading_analytics_deletion_receipts") == 0
    with connect(URL) as connection:
        flag = connection.execute(
            "SELECT cancellation_requested FROM trading_analytics_jobs WHERE job_id=%s",
            (job_id,),
        ).fetchone()[0]
    assert flag is False and jobs.claim_next("still-claimable") is not None
    assert deletion.purge(command).verified_at is None  # claimed by this process: not absence
    for conflicting in (
        replace(command, ledger_revision_id="another-revision"),
        replace(command, generation=2),
    ):
        with pytest.raises(AnalyticsJobConflict):
            deletion.purge(conflicting)
    assert _count("trading_analytics_deletion_receipts") == 1


def test_pending_job_is_removed_with_every_resource_and_frees_capacity():
    jobs, deletion, request, command = _fixture()
    limited = _jobs(limit=1)
    accepted, _ = _create(limited, request, "first")
    other = _request()
    with pytest.raises(AnalyticsJobCapacity):
        _create(limited, other)
    job_id = str(accepted["jobId"])
    assert _count("trading_analytics_attempts", job_id) == 1
    assert _count("trading_analytics_idempotency", job_id) == 1
    limited.cancel(job_id, hash_idempotency_key("cancel-key"))
    assert _count("trading_analytics_cancellations", job_id) == 1
    assert deletion.purge(command).verified_at is not None
    _no_resources_left()
    created, _ = _create(limited, other)
    assert limited.get(str(created["jobId"])) is not None  # unrelated Run is untouched
    with pytest.raises(AnalyticsJobConflict):
        _create(limited, request)


def test_pending_deletion_blocks_claim_grant_refresh_and_retry():
    jobs, deletion, request, command = _fixture()
    accepted, _ = _create(jobs, request)
    job_id = str(accepted["jobId"])
    claim = jobs.claim_next("worker")
    assert claim is not None
    assert deletion.purge(command).verified_at is None
    _expire_lease()
    assert jobs.claim_next("reclaiming-worker") is None
    update = _grant_update(jobs, request, job_id)
    with pytest.raises(AnalyticsJobConflict, match="RUN_DELETED"):
        jobs.update_grants(job_id, update, hash_idempotency_key(str(uuid4())))
    with connect(URL) as connection:
        assert connection.execute(
            "SELECT grants_encrypted IS NULL FROM trading_analytics_jobs WHERE job_id=%s",
            (job_id,),
        ).fetchone()[0]


def test_cancelled_only_job_keeps_the_cancellation_answer_for_grant_updates():
    # Cancellation sets cancellation_requested too; without a tombstone this is not RUN_DELETED.
    jobs, _, request, _ = _fixture()
    accepted, _ = _create(jobs, request)
    job_id = str(accepted["jobId"])
    update = _grant_update(jobs, request, job_id)
    jobs.cancel(job_id, hash_idempotency_key(str(uuid4())))
    with connect(URL) as connection:
        flag, status = connection.execute(
            "SELECT cancellation_requested,status FROM trading_analytics_jobs WHERE job_id=%s",
            (job_id,),
        ).fetchone()
    assert flag is True and status == "CANCELLED"
    assert _count("trading_analytics_deletions") == 0
    with pytest.raises(AnalyticsJobConflict) as error:
        jobs.update_grants(job_id, update, hash_idempotency_key(str(uuid4())))
    assert str(error.value) == "STALE_GRANT_UPDATE"
    assert _grants_cleared(job_id)


def test_cancelled_then_deleted_run_answers_run_deleted_and_is_removed():
    jobs, deletion, request, command = _fixture()
    accepted, _ = _create(jobs, request)
    job_id = str(accepted["jobId"])
    update = _grant_update(jobs, request, job_id)
    claim = jobs.claim_next("worker")
    assert claim is not None
    jobs.cancel(job_id, hash_idempotency_key(str(uuid4())))
    assert deletion.purge(command).verified_at is None  # the cancelled worker is still live
    with pytest.raises(AnalyticsJobConflict) as error:
        jobs.update_grants(job_id, update, hash_idempotency_key(str(uuid4())))
    assert str(error.value) == "RUN_DELETED"
    jobs.release_execution(claim)
    assert deletion.purge(command).verified_at is not None
    _no_resources_left()
    with pytest.raises(AnalyticsJobUnavailable, match="JOB_NOT_FOUND"):
        jobs.update_grants(job_id, update, hash_idempotency_key(str(uuid4())))


@pytest.mark.parametrize("iteration", range(8))
def test_grant_update_and_deletion_are_serialized(iteration):
    jobs, deletion, request, command = _fixture()
    accepted, _ = _create(jobs, request)
    job_id = str(accepted["jobId"])
    update = _grant_update(jobs, request, job_id)
    barrier = Barrier(2)

    def refresh():
        barrier.wait(timeout=10)
        try:
            return jobs.update_grants(job_id, update, hash_idempotency_key(str(uuid4())))
        except AnalyticsJobConflict as error:
            return str(error)
        except AnalyticsJobUnavailable as error:
            return str(error)

    def purge():
        barrier.wait(timeout=10)
        return deletion.purge(command)

    with ThreadPoolExecutor(max_workers=2) as pool:
        refreshed = pool.submit(refresh)
        removed = pool.submit(purge)
        outcome = refreshed.result(timeout=30)
        result = removed.result(timeout=30)
    # Update first: a receipt, then deletion removes the refreshed job. Deletion first: the
    # tombstone answers RUN_DELETED, or the job is already gone (404). Never a surviving job.
    assert isinstance(outcome, dict) or outcome in {"RUN_DELETED", "JOB_NOT_FOUND"}
    assert result.verified_at is not None
    _no_resources_left()


def test_live_worker_is_not_absent_even_when_lease_and_cancellation_are_visible():
    jobs, deletion, request, command = _fixture()
    accepted, _ = _create(jobs, request)
    job_id = str(accepted["jobId"])
    claim = jobs.claim_next("worker", timedelta(seconds=30))
    assert claim is not None
    _expire_lease()
    assert deletion.purge(command).verified_at is None
    # Cancellation acknowledgement and an expired lease are not worker exit.
    jobs.cancel(job_id, hash_idempotency_key("cancel"))
    assert deletion.purge(command).verified_at is None
    assert deletion.purge(command).verified_at is None
    jobs.release_execution(claim)
    assert deletion.purge(command).verified_at is not None
    _no_resources_left()


def test_late_result_of_a_deleted_run_is_discarded_and_never_stored():
    jobs, deletion, request, command = _fixture()
    accepted, _ = _create(jobs, request)
    job_id = str(accepted["jobId"])
    claim = jobs.claim_next("worker")
    assert claim is not None
    payload, body = _publication(claim)
    assert deletion.purge(command).verified_at is None
    # The running worker observes loss at its next heartbeat and its terminal writes are rejected.
    assert not jobs.heartbeat(claim)
    assert not jobs.publish_completed(claim, payload, body)
    assert not jobs.fail_attempt(claim, "TEMPORARY_DEPENDENCY_FAILURE", retryable=True)
    assert _count("trading_analytics_payloads", job_id) == 0
    jobs.release_execution(claim)
    assert deletion.purge(command).verified_at is not None
    # Even a worker that kept its claim after deletion cannot create anything.
    assert not jobs.publish_completed(claim, payload, body)
    assert not jobs.fail_attempt(claim, "TEMPORARY_DEPENDENCY_FAILURE", retryable=True)
    _no_resources_left()


def test_result_published_before_deletion_is_removed_and_late_ack_cannot_recreate_it():
    jobs, deletion, request, command = _fixture()
    accepted, _ = _create(jobs, request)
    job_id = str(accepted["jobId"])
    claim = jobs.claim_next("worker")
    assert claim is not None
    payload, body = _publication(claim)
    assert jobs.publish_completed(claim, payload, body)
    jobs.release_execution(claim)
    descriptor = jobs.result_descriptor(job_id)
    assert descriptor is not None
    assert deletion.purge(command).verified_at is not None
    _no_resources_left()
    ack = {
        "coreAnalysisRunId": request["coreAnalysisRunId"],
        "payloadId": descriptor["payloadId"],
        "payloadSha256": descriptor["payloadSha256"],
        "terminalResultHash": descriptor["resultHash"],
        "attemptToken": claim["attemptToken"],
        "deletionGeneration": claim["deletionGeneration"],
        "disposition": "PERSISTED",
    }
    with pytest.raises(AnalyticsJobUnavailable, match="JOB_NOT_FOUND"):
        jobs.acknowledge(job_id, ack)
    assert jobs.result_descriptor(job_id) is None
    assert jobs.payload_bytes(str(descriptor["payloadId"])) is None
    _no_resources_left()


def test_restart_after_worker_crash_proves_absence_only_from_process_evidence():
    jobs, deletion, request, command = _fixture()
    accepted, _ = _create(jobs, request)
    job_id = str(accepted["jobId"])
    assert jobs.claim_next("crashed-worker") is not None
    _expire_lease()
    # The recorded process is this live test process: lease expiry is not exit.
    assert deletion.purge(command).verified_at is None
    with connect(URL) as connection:
        connection.execute(
            "UPDATE trading_analytics_executions SET process_identity='previous-process'"
        )
    assert deletion.purge(command).verified_at is not None
    assert jobs.get(job_id) is None
    _no_resources_left()


def test_a_real_child_process_keeps_the_run_pending_until_it_has_exited():
    jobs, deletion, request, command = _fixture()
    _create(jobs, request)
    assert jobs.claim_next("worker") is not None
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    try:
        birth = process_identity(child.pid)
        assert birth is not None
        with connect(URL) as connection:
            connection.execute(
                "UPDATE trading_analytics_executions SET process_pid=%s,process_identity=%s",
                (child.pid, birth),
            )
        assert deletion.purge(command).verified_at is None
        assert deletion.purge(command).verified_at is None
    finally:
        child.terminate()
        child.wait(timeout=10)
    assert deletion.purge(command).verified_at is not None
    _no_resources_left()


def test_stalled_older_claim_still_counts_after_the_lease_was_reclaimed():
    jobs, deletion, request, command = _fixture()
    _create(jobs, request)
    first = jobs.claim_next("stalled-worker")
    assert first is not None
    _expire_lease()
    second = jobs.claim_next("replacement-worker")
    assert second is not None and second["leaseGeneration"] != first["leaseGeneration"]
    jobs.release_execution(second)
    assert deletion.purge(command).verified_at is None  # the stalled generation may still run
    jobs.release_execution(first)
    assert deletion.purge(command).verified_at is not None


@pytest.mark.parametrize("unknown", ["host", "identity", "pid"])
def test_unverifiable_execution_evidence_stays_pending(unknown):
    jobs, deletion, request, command = _fixture()
    _create(jobs, request)
    assert jobs.claim_next("worker-on-another-host") is not None
    column = {"host": "host_name", "identity": "process_identity", "pid": "process_pid"}[unknown]
    with connect(URL) as connection:
        connection.execute(f"UPDATE trading_analytics_executions SET {column}=NULL")  # noqa: S608
    _expire_lease()
    assert deletion.purge(command).verified_at is None
    assert _count("trading_analytics_jobs") == 1
    with connect(URL) as connection:
        connection.execute("UPDATE trading_analytics_executions SET host_name='some-other-host'")
    assert deletion.purge(command).verified_at is None


def test_running_job_claimed_before_the_guard_existed_is_never_declared_absent():
    jobs, deletion, request, command = _fixture()
    _create(jobs, request)
    assert jobs.claim_next("old-code-worker") is not None
    with connect(URL) as connection:
        connection.execute("DELETE FROM trading_analytics_executions")
    _expire_lease()
    assert deletion.purge(command).verified_at is None
    assert _count("trading_analytics_jobs") == 1


def test_receipts_expire_only_after_absence_and_180_days():
    jobs, deletion, request, command = _fixture()
    _create(jobs, request)
    assert jobs.claim_next("unresolved-worker") is not None
    assert deletion.purge(command).verified_at is None
    absent = replace(command, run_id=str(uuid4()), request_id=str(uuid4()))
    assert deletion.purge(absent).verified_at is not None
    assert deletion.delete_expired_receipts(10) == 0
    with connect(URL) as connection:
        connection.execute(
            "UPDATE trading_analytics_deletions "
            "SET requested_at=CURRENT_TIMESTAMP-INTERVAL '181 days'"
        )
        connection.execute(
            "UPDATE trading_analytics_deletions SET "
            "verified_absent_at=CURRENT_TIMESTAMP-INTERVAL '181 days' "
            "WHERE core_analysis_run_id=%s",
            (absent.run_id,),
        )
    assert deletion.delete_expired_receipts(10) == 1
    assert deletion.purge(command).verified_at is None  # unresolved tombstone never expires
    assert _count("trading_analytics_deletion_receipts") == 1
    with pytest.raises(ValueError):
        deletion.delete_expired_receipts(0)


def test_cleanup_keeps_terminal_jobs_with_live_guards_and_reclaims_dead_ones():
    jobs, _, request, _ = _fixture()
    accepted, _ = _create(jobs, request)
    job_id = str(accepted["jobId"])
    claim = jobs.claim_next("worker")
    assert claim is not None
    jobs.cancel(job_id, hash_idempotency_key("cancel"))
    with connect(URL) as connection:
        connection.execute(
            "UPDATE trading_analytics_jobs SET terminal_at=CURRENT_TIMESTAMP-INTERVAL '25 hours'"
        )
    assert jobs.cleanup()[1] == 0  # this process is the live, unreleased worker
    with connect(URL) as connection:
        connection.execute(
            "UPDATE trading_analytics_executions SET process_identity='previous-process'"
        )
    assert jobs.cleanup()[1] == 1
    assert jobs.get(job_id) is None


@pytest.mark.parametrize("iteration", range(8))
def test_create_and_deletion_are_serialized(iteration):
    jobs, deletion, request, command = _fixture()
    barrier = Barrier(2)

    def create():
        barrier.wait(timeout=10)
        try:
            return _create(jobs, request)[0]["jobId"]
        except AnalyticsJobConflict as error:
            assert str(error) == "RUN_DELETED"
            return None

    def purge():
        barrier.wait(timeout=10)
        return deletion.purge(command)

    with ThreadPoolExecutor(max_workers=2) as pool:
        created = pool.submit(create)
        removed = pool.submit(purge)
        job_id = created.result(timeout=30)
        result = removed.result(timeout=30)
    # No worker ever claimed, so either order proves absence; no job may survive either way.
    assert result.verified_at is not None
    assert _count("trading_analytics_jobs") == 0
    with pytest.raises(AnalyticsJobConflict, match="RUN_DELETED"):
        _create(jobs, request)
    _no_resources_left()
    assert job_id is None or jobs.get(str(job_id)) is None


@pytest.mark.parametrize("iteration", range(8))
def test_claim_and_deletion_never_both_win(iteration):
    jobs, deletion, request, command = _fixture()
    accepted, _ = _create(jobs, request)
    job_id = str(accepted["jobId"])
    barrier = Barrier(2)

    def claim():
        barrier.wait(timeout=10)
        return jobs.claim_next("racing-worker")

    def purge():
        barrier.wait(timeout=10)
        return deletion.purge(command)

    with ThreadPoolExecutor(max_workers=2) as pool:
        claimed = pool.submit(claim)
        removed = pool.submit(purge)
        claim_result = claimed.result(timeout=30)
        purge_result = removed.result(timeout=30)
    if claim_result is None:
        # Deletion won (or the claimant saw the locked row): nothing may run and nothing remains.
        assert purge_result.verified_at is not None
        assert jobs.get(job_id) is None
    else:
        # The claim committed first: its worker is live, so absence must not be claimed.
        assert purge_result.verified_at is None
        assert not jobs.heartbeat(claim_result)
        jobs.release_execution(claim_result)
        assert deletion.purge(command).verified_at is not None
    _no_resources_left()
