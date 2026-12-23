-- ADR-105 C2: permanent Run fence and truthful execution evidence for Analytics deletion.
-- Additive only: no existing row is rewritten and no receipt or execution record is backfilled.
CREATE TABLE trading_analytics_deletions (
    core_analysis_run_id TEXT PRIMARY KEY,
    ledger_revision_id TEXT NOT NULL,
    requested_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    last_confirmed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    verified_absent_at TIMESTAMPTZ
);

CREATE TABLE trading_analytics_deletion_receipts (
    core_analysis_run_id TEXT NOT NULL
        REFERENCES trading_analytics_deletions(core_analysis_run_id) ON DELETE CASCADE,
    deletion_request_id TEXT NOT NULL,
    deletion_generation BIGINT NOT NULL CHECK (deletion_generation > 0),
    PRIMARY KEY (core_analysis_run_id, deletion_request_id)
);

-- One guard per claim, written in the claim transaction and independent from the queue lease:
-- lease expiry is not proof that the claiming worker stopped computing.
CREATE TABLE trading_analytics_executions (
    job_id UUID NOT NULL REFERENCES trading_analytics_jobs(job_id) ON DELETE CASCADE,
    lease_generation BIGINT NOT NULL CHECK (lease_generation > 0),
    lease_owner TEXT NOT NULL,
    host_name TEXT,
    process_pid BIGINT,
    process_identity TEXT,
    claimed_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    released_at TIMESTAMPTZ,
    PRIMARY KEY (job_id, lease_generation)
);
CREATE INDEX trading_analytics_executions_live_idx ON trading_analytics_executions(job_id)
    WHERE released_at IS NULL;
