BEGIN;

CREATE TABLE synapse_runs (
    run_id text PRIMARY KEY,
    workspace_id text NOT NULL,
    actor_id text NOT NULL,
    request_key text NOT NULL,
    profile text NOT NULL,
    profile_revision bigint NOT NULL CHECK (profile_revision > 0),
    input_id text NOT NULL,
    state text NOT NULL DEFAULT 'queued'
        CHECK (state IN ('queued', 'running', 'succeeded', 'failed', 'cancelled', 'needs_review')),
    deadline_at timestamptz NOT NULL DEFAULT (statement_timestamp() + interval '120 seconds'),
    artifact_id text,
    result bytea,
    lease_generation bigint NOT NULL DEFAULT 0,
    lease_owner text,
    lease_expires_at timestamptz,
    CHECK ((state = 'succeeded') = (artifact_id IS NOT NULL AND result IS NOT NULL)),
    UNIQUE (workspace_id, actor_id, request_key)
);

CREATE INDEX synapse_ready_runs
ON synapse_runs (workspace_id, actor_id, deadline_at, run_id) WHERE state = 'queued';

CREATE INDEX synapse_expired_leases
ON synapse_runs (workspace_id, actor_id, lease_expires_at) WHERE state = 'running';

CREATE TABLE synapse_tasks (
    run_id text NOT NULL REFERENCES synapse_runs (run_id),
    task_index integer NOT NULL CHECK (task_index BETWEEN 0 AND 15),
    state text NOT NULL CHECK (state IN ('blocked', 'ready', 'running', 'succeeded', 'cancelled')),
    attempt_count integer NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 3),
    output bytea,
    PRIMARY KEY (run_id, task_index)
);

CREATE TABLE synapse_events (
    run_id text NOT NULL REFERENCES synapse_runs (run_id),
    sequence_no bigint NOT NULL CHECK (sequence_no > 0),
    kind text NOT NULL,
    task_index integer,
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    queue_ms bigint CHECK (queue_ms >= 0),
    wait_reason text CHECK (wait_reason IN ('slots', 'memory_or_model')),
    model_digest text CHECK (model_digest ~ '^[0-9a-f]{64}$'),
    attempt_no integer CHECK (attempt_no BETWEEN 1 AND 3),
    deadline_at timestamptz,
    PRIMARY KEY (run_id, sequence_no)
);

CREATE TABLE synapse_dispatches (
    run_id text NOT NULL,
    task_index integer NOT NULL,
    operation_key text NOT NULL,
    policy text NOT NULL CHECK (policy IN ('deduplicated', 'unprotected')),
    resolved boolean NOT NULL DEFAULT false,
    PRIMARY KEY (run_id, task_index),
    FOREIGN KEY (run_id, task_index) REFERENCES synapse_tasks (run_id, task_index)
);

CREATE TABLE synapse_synthetic_effects (
    delivery_key text PRIMARY KEY,
    operation_key text NOT NULL,
    observed integer NOT NULL CHECK (observed >= 0)
);

CREATE ROLE synapse_worker LOGIN;
GRANT SELECT, INSERT, UPDATE ON synapse_runs, synapse_tasks TO synapse_worker;
GRANT SELECT, INSERT ON synapse_events TO synapse_worker;
GRANT SELECT, INSERT, UPDATE ON synapse_dispatches TO synapse_worker;
GRANT SELECT, INSERT ON synapse_synthetic_effects TO synapse_worker;

COMMIT;
