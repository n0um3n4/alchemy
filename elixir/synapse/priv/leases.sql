BEGIN;

ALTER TABLE synapse_runs
    ADD COLUMN IF NOT EXISTS lease_generation bigint NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS lease_owner text,
    ADD COLUMN IF NOT EXISTS lease_expires_at timestamptz;

CREATE INDEX IF NOT EXISTS synapse_expired_leases
ON synapse_runs (workspace_id, actor_id, lease_expires_at) WHERE state = 'running';

COMMIT;
