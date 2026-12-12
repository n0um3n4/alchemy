BEGIN;

CREATE TABLE IF NOT EXISTS synapse_dispatches (
    run_id text NOT NULL,
    task_index integer NOT NULL,
    operation_key text NOT NULL,
    policy text NOT NULL CHECK (policy IN ('deduplicated', 'unprotected')),
    resolved boolean NOT NULL DEFAULT false,
    PRIMARY KEY (run_id, task_index),
    FOREIGN KEY (run_id, task_index) REFERENCES synapse_tasks (run_id, task_index)
);

CREATE TABLE IF NOT EXISTS synapse_synthetic_effects (
    delivery_key text PRIMARY KEY,
    operation_key text NOT NULL,
    observed integer NOT NULL CHECK (observed >= 0)
);

GRANT SELECT, INSERT, UPDATE ON synapse_dispatches TO synapse_worker;
GRANT SELECT, INSERT ON synapse_synthetic_effects TO synapse_worker;

COMMIT;
