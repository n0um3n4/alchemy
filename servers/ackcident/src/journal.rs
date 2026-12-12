use std::path::Path;
use std::time::{Duration, SystemTime, UNIX_EPOCH};

use alchemy_contracts::tool_failure::FailureCode;
use rusqlite::{Connection, OptionalExtension, TransactionBehavior, params};
use serde::Serialize;

use crate::recipe::Recipe;

const CAPACITY: u32 = 1024;
const RETENTION_SECONDS: i64 = 7 * 24 * 60 * 60;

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

pub struct Journal {
    conn: Connection,
}

pub enum Admission {
    Start(String),
    Replay(Run),
}

impl Journal {
    pub fn open(path: &Path) -> Result<Self, FailureCode> {
        let conn = Connection::open(path).map_err(failure)?;
        conn.busy_timeout(Duration::from_millis(250))
            .map_err(failure)?;
        conn.execute_batch(
            "PRAGMA synchronous = FULL;
             PRAGMA foreign_keys = ON;
             CREATE TABLE IF NOT EXISTS runs (
                 workspace TEXT NOT NULL,
                 run_id TEXT NOT NULL,
                 request_key TEXT NOT NULL,
                 fingerprint BLOB NOT NULL CHECK (length(fingerprint) = 32),
                 state TEXT NOT NULL CHECK (state IN ('admitted','running','reconciling','completed','failed')),
                 attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count BETWEEN 0 AND 2),
                 history_id TEXT,
                 trace_id TEXT,
                 ended_at INTEGER,
                 PRIMARY KEY (workspace, run_id),
                 UNIQUE (workspace, request_key)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS run_recipes (
                 workspace TEXT NOT NULL,
                 run_id TEXT NOT NULL,
                 recipe BLOB NOT NULL CHECK (length(recipe) <= 2048),
                 PRIMARY KEY (workspace, run_id),
                 FOREIGN KEY (workspace, run_id) REFERENCES runs (workspace, run_id)
             ) STRICT;",
        ).map_err(failure)?;
        Ok(Self { conn })
    }

    pub fn admit(
        &mut self,
        workspace: &str,
        key: &str,
        digest: &[u8; 32],
        recipe: Option<&Recipe>,
        now: i64,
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
        let (count, occupied): (u32, bool) = tx
            .query_row(
                "SELECT COUNT(*), EXISTS(SELECT 1 FROM runs WHERE ended_at IS NULL) FROM runs",
                [],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .map_err(failure)?;
        if occupied || count >= CAPACITY {
            return Err(FailureCode::Busy);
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

    pub fn finish(&self, workspace: &str, run: &Run, now: i64) -> Result<(), FailureCode> {
        let changed = self.conn.execute(
            "UPDATE runs SET state = ?1, attempt_count = ?2, history_id = ?3, trace_id = ?4, ended_at = ?5
             WHERE workspace = ?6 AND run_id = ?7 AND state = 'reconciling'",
            params![run.state, run.attempt_count, run.history_id, run.trace_id, now, workspace, run.run_id],
        ).map_err(failure)?;
        if changed != 1 {
            return Err(FailureCode::UnavailableReference);
        }
        Ok(())
    }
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
