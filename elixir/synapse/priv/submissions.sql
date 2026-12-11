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
    UNIQUE (workspace_id, actor_id, request_key)
);

CREATE TABLE synapse_tasks (
    run_id text NOT NULL REFERENCES synapse_runs (run_id),
    task_index integer NOT NULL CHECK (task_index >= 0),
    state text NOT NULL,
    PRIMARY KEY (run_id, task_index)
);

CREATE TABLE synapse_events (
    run_id text NOT NULL REFERENCES synapse_runs (run_id),
    sequence_no bigint NOT NULL CHECK (sequence_no > 0),
    kind text NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT statement_timestamp(),
    PRIMARY KEY (run_id, sequence_no)
);

COMMIT;
