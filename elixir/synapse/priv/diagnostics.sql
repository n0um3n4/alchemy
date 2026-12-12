BEGIN;

ALTER TABLE synapse_events
    ADD COLUMN IF NOT EXISTS queue_ms bigint CHECK (queue_ms >= 0),
    ADD COLUMN IF NOT EXISTS wait_reason text CHECK (wait_reason IN ('slots', 'memory_or_model')),
    ADD COLUMN IF NOT EXISTS model_digest text CHECK (model_digest ~ '^[0-9a-f]{64}$'),
    ADD COLUMN IF NOT EXISTS attempt_no integer CHECK (attempt_no BETWEEN 1 AND 3),
    ADD COLUMN IF NOT EXISTS deadline_at timestamptz;

COMMIT;
