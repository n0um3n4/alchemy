use std::path::Path;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use alchemy_contracts::tool_failure::FailureCode;
use rusqlite::{Connection, OptionalExtension, Transaction, TransactionBehavior, params};
use serde::Serialize;

use crate::{lab::Diagnostics, recipe::Recipe};

const CAPACITY: u32 = 1024;
const ACTIVE_CAPACITY: u32 = 4;
const RETENTION_SECONDS: i64 = 7 * 24 * 60 * 60;
const SCHEMA: u32 = 3;

const RUNS: &str =
    "CREATE TABLE runs_next (
        workspace TEXT NOT NULL,
        run_id TEXT NOT NULL,
        request_key TEXT NOT NULL,
        fingerprint BLOB NOT NULL CHECK (length(fingerprint) = 32),
        state TEXT NOT NULL CHECK (state IN ('admitted','running','reconciling','completed','failed','cancelled')),
        attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 3),
        history_id TEXT,
        trace_id TEXT,
        ended_at INTEGER,
        cancel_requested INTEGER NOT NULL DEFAULT 0 CHECK (cancel_requested IN (0, 1)),
        failure_code TEXT,
        PRIMARY KEY (workspace, run_id),
        UNIQUE (workspace, request_key)
    ) STRICT;";

#[derive(Serialize)]
pub struct Run {
    pub run_id: String,
    pub state: String,
    pub attempt_count: u32,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub history_id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub trace_id: Option<String>,
}

#[derive(Serialize)]
pub struct Metrics {
    active_leases: u32,
    reconciliation_errors: u32,
    unexpected_retries: u32,
    cleanup_failures: u32,
}

pub struct Journal {
    conn: Connection,
}

pub enum Admission {
    Start(String),
    Replay(Run),
}

pub enum RunKind<'a> {
    Experiment,
    Reduction(&'a str),
    Trial(&'a str),
}

#[derive(Serialize)]
pub struct Reduction {
    trials: u32,
    budget_exhausted: bool,
    pub best_run_id: String,
}

impl Journal {
    pub fn open(path: &Path) -> Result<Self, FailureCode> {
        Self::open_with_wait(path, Duration::from_millis(250))
    }

    pub fn open_worker(path: &Path) -> Result<Self, FailureCode> {
        Self::open_with_wait(path, Duration::from_secs(1))
    }

    fn open_with_wait(path: &Path, wait: Duration) -> Result<Self, FailureCode> {
        let mut conn = Connection::open(path).map_err(failure)?;
        conn.busy_timeout(wait).map_err(failure)?;
        conn.execute_batch("PRAGMA synchronous = FULL;")
            .map_err(failure)?;
        match schema(&conn)? {
            SCHEMA => (),
            0 | 1 => {
                migrate(&mut conn)?;
                migrate_reductions(&mut conn)?;
            }
            2 => migrate_reductions(&mut conn)?,
            _ => return Err(FailureCode::UnsupportedSchema),
        }
        conn.execute_batch("PRAGMA foreign_keys = ON;")
            .map_err(failure)?;
        Ok(Self { conn })
    }

    pub fn admit(
        &mut self,
        workspace: &str,
        key: &str,
        digest: &[u8; 32],
        recipe: Option<&Recipe>,
        now: i64,
        kind: RunKind<'_>,
    ) -> Result<Admission, FailureCode> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(failure)?;
        let existing = tx
            .query_row(
                "SELECT run_id, state, attempt_count, history_id, trace_id, fingerprint, ended_at
             FROM runs WHERE workspace = ?1 AND request_key = ?2",
                params![workspace, key],
                |row| {
                    Ok((
                        read_run(row)?,
                        row.get::<_, Vec<u8>>(5)?,
                        row.get::<_, Option<i64>>(6)?,
                    ))
                },
            )
            .optional()
            .map_err(failure)?;
        if let Some((record, observed, ended_at)) = existing {
            if observed != digest.as_slice()
                || ended_at.is_some_and(|end| now.saturating_sub(end) >= RETENTION_SECONDS)
            {
                return Err(FailureCode::Conflict);
            }
            return Ok(Admission::Replay(record));
        }
        let recipe = recipe.ok_or(FailureCode::UnavailableReference)?;
        let (count, active): (u32, u32) = tx
            .query_row(
                "SELECT COUNT(*), COUNT(*) FILTER (
                    WHERE ended_at IS NULL AND trial_run_id IS NULL
                 ) FROM runs LEFT JOIN reduction_trials
                   ON runs.workspace = reduction_trials.workspace AND runs.run_id = trial_run_id",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .map_err(failure)?;
        if count >= CAPACITY || (!matches!(kind, RunKind::Trial(_)) && active >= ACTIVE_CAPACITY) {
            return Err(FailureCode::Busy);
        }
        if let RunKind::Trial(parent) = kind {
            let available: bool = tx.query_row(
                "SELECT EXISTS(
                   SELECT 1 FROM reductions JOIN runs USING(workspace, run_id)
                   WHERE workspace = ?1 AND run_id = ?2 AND state = 'running' AND cancel_requested = 0
                   AND NOT EXISTS (
                     SELECT 1 FROM reduction_trials trial JOIN runs child
                     ON trial.workspace = child.workspace AND trial.trial_run_id = child.run_id
                     WHERE trial.workspace = ?1 AND trial.parent_run_id = ?2 AND child.ended_at IS NULL
                   )
                 )", params![workspace, parent], |row| row.get(0),
            ).map_err(failure)?;
            if !available {
                return Err(FailureCode::Cancelled);
            }
        }
        let id = alchemy_mcp::opaque_id()?;
        tx.execute(
            "INSERT INTO runs (workspace, run_id, request_key, fingerprint, state)
             VALUES (?1, ?2, ?3, ?4, 'admitted')",
            params![workspace, id, key, digest.as_slice()],
        )
        .map_err(failure)?;
        let encoded = serde_json::to_vec(recipe).map_err(|_| FailureCode::Internal)?;
        tx.execute(
            "INSERT INTO run_recipes (workspace, run_id, recipe) VALUES (?1, ?2, ?3)",
            params![workspace, id, encoded],
        )
        .map_err(failure)?;
        match kind {
            RunKind::Experiment => (),
            RunKind::Reduction(source) => {
                tx.execute(
                    "INSERT INTO reductions (workspace, run_id, best_run_id) VALUES (?1, ?2, ?3)",
                    params![workspace, id, source],
                )
                .map_err(failure)?;
            }
            RunKind::Trial(parent) => {
                tx.execute(
                    "INSERT INTO reduction_trials (workspace, trial_run_id, parent_run_id)
                     VALUES (?1, ?2, ?3)",
                    params![workspace, id, parent],
                )
                .map_err(failure)?;
            }
        }
        tx.commit().map_err(failure)?;
        Ok(Admission::Start(id))
    }

    pub fn recipe(&self, workspace: &str, id: &str) -> Result<Recipe, FailureCode> {
        let (bytes, fingerprint) = self
            .conn
            .query_row(
                "SELECT p.recipe, r.fingerprint FROM runs r LEFT JOIN run_recipes p USING (workspace, run_id)
                 WHERE r.workspace = ?1 AND r.run_id = ?2",
                params![workspace, id],
                |row| Ok((row.get::<_, Option<Vec<u8>>>(0)?, row.get::<_, Vec<u8>>(1)?)),
            )
            .optional()
            .map_err(failure)?
            .ok_or(FailureCode::UnavailableReference)?;
        let bytes = bytes.ok_or(FailureCode::UnsupportedSchema)?;
        let recipe: Recipe =
            serde_json::from_slice(&bytes).map_err(|_| FailureCode::UnsupportedSchema)?;
        if recipe
            .schedule
            .fingerprint(recipe.replay_of.as_deref())?
            .as_slice()
            != fingerprint
        {
            return Err(FailureCode::UnsupportedSchema);
        }
        Ok(recipe)
    }

    pub fn status(&self, workspace: &str, id: &str) -> Result<Run, FailureCode> {
        self.conn
            .query_row(
                "SELECT run_id, state, attempt_count, history_id, trace_id
             FROM runs WHERE workspace = ?1 AND run_id = ?2",
                params![workspace, id],
                read_run,
            )
            .optional()
            .map_err(failure)?
            .ok_or(FailureCode::UnavailableReference)
    }

    pub fn transition(
        &self,
        workspace: &str,
        id: &str,
        from: &str,
        to: &str,
    ) -> Result<(), FailureCode> {
        let changed = self
            .conn
            .execute(
                "UPDATE runs SET state = ?1 WHERE workspace = ?2 AND run_id = ?3 AND state = ?4",
                params![to, workspace, id, from],
            )
            .map_err(failure)?;
        if changed != 1 {
            return Err(FailureCode::UnavailableReference);
        }
        Ok(())
    }

    pub fn request_cancel(&self, workspace: &str, id: &str) -> Result<Run, FailureCode> {
        self.conn
            .execute(
                "UPDATE runs SET cancel_requested = 1 WHERE workspace = ?1 AND ended_at IS NULL
                 AND (run_id = ?2 OR run_id IN (
                   SELECT trial_run_id FROM reduction_trials WHERE workspace = ?1 AND parent_run_id = ?2
                 ))",
                params![workspace, id],
            )
            .map_err(failure)?;
        self.status(workspace, id)
    }

    pub fn cancel_requested(&self, workspace: &str, id: &str) -> Result<bool, FailureCode> {
        self.conn
            .query_row(
                "SELECT run.cancel_requested OR COALESCE(parent.cancel_requested, 0)
                 FROM runs run LEFT JOIN reduction_trials trial
                   ON run.workspace = trial.workspace AND run.run_id = trial.trial_run_id
                 LEFT JOIN runs parent ON parent.workspace = trial.workspace AND parent.run_id = trial.parent_run_id
                 WHERE run.workspace = ?1 AND run.run_id = ?2 AND run.ended_at IS NULL",
                params![workspace, id],
                |row| row.get(0),
            )
            .map_err(failure)
    }

    pub fn request_shutdown(&self) -> Result<(), FailureCode> {
        self.conn
            .execute(
                "UPDATE runs SET cancel_requested = 1 WHERE ended_at IS NULL",
                [],
            )
            .map_err(failure)?;
        Ok(())
    }

    pub fn recover(&self, now: i64) -> Result<(), FailureCode> {
        self.conn
            .execute(
                "UPDATE runs SET ended_at = ?1,
                    state = CASE WHEN cancel_requested = 1 THEN 'cancelled' ELSE 'failed' END,
                    failure_code = CASE WHEN cancel_requested = 1 THEN 'cancelled' ELSE 'needs_review' END
                 WHERE ended_at IS NULL",
                [now],
            )
            .map_err(failure)?;
        Ok(())
    }

    pub fn finish(
        &self,
        workspace: &str,
        run: &Run,
        now: i64,
        deadline: bool,
        diagnostics: &Diagnostics,
    ) -> Result<(), FailureCode> {
        let tx = Transaction::new_unchecked(&self.conn, TransactionBehavior::Immediate)
            .map_err(failure)?;
        let changed = tx.execute(
            "UPDATE runs SET state = CASE WHEN cancel_requested = 1 THEN 'cancelled' ELSE ?1 END,
                attempt_count = ?2, history_id = ?3, trace_id = ?4, ended_at = ?5,
                failure_code = CASE WHEN cancel_requested = 1 THEN 'cancelled'
                                    WHEN ?1 = 'failed' AND ?8 THEN 'deadline'
                                    WHEN ?1 = 'failed' THEN 'needs_review' END
             WHERE workspace = ?6 AND run_id = ?7 AND state = 'reconciling'",
            params![run.state, run.attempt_count, run.history_id, run.trace_id, now, workspace, run.run_id, deadline],
        ).map_err(failure)?;
        if changed != 1 {
            return Err(FailureCode::UnavailableReference);
        }
        tx.execute(
            "INSERT INTO run_diagnostics VALUES (?1, ?2, ?3, ?4, ?5)",
            params![
                workspace,
                run.run_id,
                diagnostics.reconciliation_error,
                diagnostics.unexpected_retry,
                diagnostics.cleanup_failure
            ],
        )
        .map_err(failure)?;
        tx.commit().map_err(failure)
    }

    pub fn metrics(&self, workspace: &str) -> Result<Metrics, FailureCode> {
        self.conn
            .query_row(
                "SELECT COUNT(*) FILTER (WHERE ended_at IS NULL AND trial_run_id IS NULL),
                    COALESCE(SUM(reconciliation_error), 0),
                    COALESCE(SUM(unexpected_retry), 0), COALESCE(SUM(cleanup_failure), 0)
             FROM runs LEFT JOIN run_diagnostics USING (workspace, run_id)
             LEFT JOIN reduction_trials ON runs.workspace = reduction_trials.workspace AND runs.run_id = trial_run_id
             WHERE runs.workspace = ?1",
                [workspace],
                |row| {
                    Ok(Metrics {
                        active_leases: row.get(0)?,
                        reconciliation_errors: row.get(1)?,
                        unexpected_retries: row.get(2)?,
                        cleanup_failures: row.get(3)?,
                    })
                },
            )
            .map_err(failure)
    }

    pub fn reduction(&self, workspace: &str, id: &str) -> Result<Option<Reduction>, FailureCode> {
        self.conn
            .query_row(
                "SELECT trials, budget_exhausted, best_run_id FROM reductions
             WHERE workspace = ?1 AND run_id = ?2",
                params![workspace, id],
                |row| {
                    Ok(Reduction {
                        trials: row.get(0)?,
                        budget_exhausted: row.get(1)?,
                        best_run_id: row.get(2)?,
                    })
                },
            )
            .optional()
            .map_err(failure)
    }

    pub fn update_reduction(
        &self,
        workspace: &str,
        id: &str,
        best: &str,
        trials: u32,
        exhausted: bool,
    ) -> Result<(), FailureCode> {
        self.conn
            .execute(
                "UPDATE reductions SET best_run_id = ?3, trials = ?4, budget_exhausted = ?5
             WHERE workspace = ?1 AND run_id = ?2",
                params![workspace, id, best, trials, exhausted],
            )
            .map_err(failure)?;
        Ok(())
    }
}

fn schema(conn: &Connection) -> Result<u32, FailureCode> {
    conn.pragma_query_value(None, "user_version", |row| row.get(0))
        .map_err(failure)
}

fn migrate(conn: &mut Connection) -> Result<(), FailureCode> {
    conn.execute_batch("PRAGMA foreign_keys = OFF;")
        .map_err(failure)?;
    let tx = conn
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(failure)?;
    let prior = schema(&tx)?;
    match prior {
        2 | SCHEMA => return tx.commit().map_err(failure),
        0 | 1 => (),
        _ => return Err(FailureCode::UnsupportedSchema),
    }
    tx.execute_batch(RUNS).map_err(failure)?;
    let legacy: bool = tx
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'runs')",
            [],
            |row| row.get(0),
        )
        .map_err(failure)?;
    if prior == 1 {
        tx.execute_batch(
            "INSERT INTO runs_next (workspace, run_id, request_key, fingerprint, state, attempt_count,
                                   history_id, trace_id, ended_at, cancel_requested, failure_code)
             SELECT workspace, run_id, request_key, fingerprint, state, attempt_count,
                    history_id, trace_id, ended_at, cancel_requested, failure_code FROM runs;
             DROP TABLE runs;",
        )
        .map_err(failure)?;
    } else if legacy {
        tx.execute_batch(
            "INSERT INTO runs_next (workspace, run_id, request_key, fingerprint, state, attempt_count,
                                   history_id, trace_id, ended_at)
             SELECT workspace, run_id, request_key, fingerprint, state, attempt_count,
                    history_id, trace_id, ended_at FROM runs;
             DROP TABLE runs;",
        )
        .map_err(failure)?;
    }
    tx.execute_batch(
        "ALTER TABLE runs_next RENAME TO runs;
         CREATE TABLE IF NOT EXISTS run_recipes (
             workspace TEXT NOT NULL,
             run_id TEXT NOT NULL,
             recipe BLOB NOT NULL CHECK (length(recipe) <= 2048),
             PRIMARY KEY (workspace, run_id),
             FOREIGN KEY (workspace, run_id) REFERENCES runs (workspace, run_id)
         ) STRICT;
         CREATE TABLE run_diagnostics (
             workspace TEXT NOT NULL,
             run_id TEXT NOT NULL,
             reconciliation_error INTEGER NOT NULL CHECK (reconciliation_error IN (0, 1)),
             unexpected_retry INTEGER NOT NULL CHECK (unexpected_retry IN (0, 1)),
             cleanup_failure INTEGER NOT NULL CHECK (cleanup_failure IN (0, 1)),
             PRIMARY KEY (workspace, run_id),
             FOREIGN KEY (workspace, run_id) REFERENCES runs (workspace, run_id)
         ) STRICT;",
    )
    .map_err(failure)?;
    let violated: bool = tx
        .query_row(
            "SELECT EXISTS(SELECT 1 FROM pragma_foreign_key_check)",
            [],
            |row| row.get(0),
        )
        .map_err(failure)?;
    if violated {
        return Err(FailureCode::UnsupportedSchema);
    }
    tx.pragma_update(None, "user_version", 2).map_err(failure)?;
    tx.commit().map_err(failure)
}

fn migrate_reductions(conn: &mut Connection) -> Result<(), FailureCode> {
    let tx = conn
        .transaction_with_behavior(TransactionBehavior::Immediate)
        .map_err(failure)?;
    match schema(&tx)? {
        SCHEMA => return tx.commit().map_err(failure),
        2 => (),
        _ => return Err(FailureCode::UnsupportedSchema),
    }
    tx.execute_batch(
        "CREATE TABLE reductions (
           workspace TEXT NOT NULL,
           run_id TEXT NOT NULL,
           best_run_id TEXT NOT NULL,
           trials INTEGER NOT NULL DEFAULT 0 CHECK (trials BETWEEN 0 AND 8),
           budget_exhausted INTEGER NOT NULL DEFAULT 0 CHECK (budget_exhausted IN (0, 1)),
           PRIMARY KEY (workspace, run_id),
           FOREIGN KEY (workspace, run_id) REFERENCES runs (workspace, run_id),
           FOREIGN KEY (workspace, best_run_id) REFERENCES runs (workspace, run_id)
         ) STRICT;
         CREATE TABLE reduction_trials (
           workspace TEXT NOT NULL,
           trial_run_id TEXT NOT NULL,
           parent_run_id TEXT NOT NULL,
           PRIMARY KEY (workspace, trial_run_id),
           FOREIGN KEY (workspace, trial_run_id) REFERENCES runs (workspace, run_id),
           FOREIGN KEY (workspace, parent_run_id) REFERENCES reductions (workspace, run_id)
         ) STRICT;",
    )
    .map_err(failure)?;
    tx.pragma_update(None, "user_version", SCHEMA)
        .map_err(failure)?;
    tx.commit().map_err(failure)
}

fn read_run(row: &rusqlite::Row<'_>) -> rusqlite::Result<Run> {
    Ok(Run {
        run_id: row.get(0)?,
        state: row.get(1)?,
        attempt_count: row.get(2)?,
        history_id: row.get(3)?,
        trace_id: row.get(4)?,
    })
}

fn failure(error: rusqlite::Error) -> FailureCode {
    match error.sqlite_error_code() {
        Some(rusqlite::ErrorCode::DatabaseBusy | rusqlite::ErrorCode::DatabaseLocked) => {
            FailureCode::Busy
        }
        Some(rusqlite::ErrorCode::DiskFull) => FailureCode::Busy,
        _ => FailureCode::Internal,
    }
}

pub fn now() -> Result<i64, FailureCode> {
    let elapsed = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| FailureCode::Internal)?;
    i64::try_from(elapsed.as_secs()).map_err(|_| FailureCode::Internal)
}
