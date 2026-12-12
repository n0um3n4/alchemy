BEGIN;
CREATE ROLE ackcident_worker LOGIN;
CREATE ROLE ackcident_observer LOGIN;
CREATE SCHEMA ackcident_lab;

CREATE TABLE ackcident_lab.profile (
  revision text PRIMARY KEY CHECK (revision = 'otp_reservations_v1')
);
INSERT INTO ackcident_lab.profile VALUES ('otp_reservations_v1');

CREATE TABLE ackcident_lab.deliveries (
  run_id text PRIMARY KEY CHECK (run_id ~ '^[A-Za-z0-9_-]{1,64}$'),
  attempts integer NOT NULL DEFAULT 0 CHECK (attempts BETWEEN 0 AND 3),
  acknowledged boolean NOT NULL DEFAULT false
);

CREATE TABLE ackcident_lab.claims (
  run_id text PRIMARY KEY REFERENCES ackcident_lab.deliveries
);

CREATE TABLE ackcident_lab.effects (
  run_id text NOT NULL REFERENCES ackcident_lab.deliveries,
  attempt integer NOT NULL CHECK (attempt BETWEEN 1 AND 3),
  PRIMARY KEY (run_id, attempt)
);

CREATE TABLE ackcident_lab.attempt_audit (
  run_id text NOT NULL REFERENCES ackcident_lab.deliveries,
  attempt integer NOT NULL CHECK (attempt BETWEEN 1 AND 3),
  delta integer NOT NULL CHECK (delta IN (0, 1)),
  PRIMARY KEY (run_id, attempt)
);

GRANT USAGE ON SCHEMA ackcident_lab TO ackcident_worker, ackcident_observer;
GRANT SELECT ON ALL TABLES IN SCHEMA ackcident_lab TO ackcident_worker, ackcident_observer;
GRANT INSERT ON ackcident_lab.deliveries, ackcident_lab.claims, ackcident_lab.effects,
  ackcident_lab.attempt_audit TO ackcident_worker;
GRANT UPDATE (attempts, acknowledged) ON ackcident_lab.deliveries TO ackcident_worker;
COMMIT;
