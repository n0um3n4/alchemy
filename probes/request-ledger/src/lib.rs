//! A local ledger for one synthetic reservation operation.

use alchemy_contracts::tool_failure::FailureCode;
use rusqlite::{Connection, ErrorCode, OptionalExtension, TransactionBehavior, params};
use sha2::{Digest, Sha256};
use std::{path::Path, time::Duration};

const RETENTION_SECONDS: i64 = 7 * 24 * 60 * 60;

type Result<T> = std::result::Result<T, FailureCode>;

#[derive(Clone, Copy)]
pub struct Scope<'a> {
    pub workspace: &'a str,
    pub actor: &'a str,
    pub profile_revision: u32,
}

#[derive(Clone, Copy)]
pub struct Reservation<'a> {
    pub request_key: &'a str,
    pub order_id: &'a str,
    pub units: u16,
}

#[derive(Debug, PartialEq, Eq)]
pub enum Admission {
    Committed(i64),
    Replayed(i64),
}

pub struct Ledger {
    connection: Connection,
    max_effects: i64,
}

impl Ledger {
    /// The host supplies a dedicated SQLite path and a retained-record limit.
    pub fn open(path: &Path, max_effects: u32) -> Result<Self> {
        if max_effects == 0 {
            return Err(FailureCode::InvalidInput);
        }
        let connection = Connection::open(path).map_err(storage_failure)?;
        connection
            .busy_timeout(Duration::from_millis(500))
            .map_err(storage_failure)?;
        connection
            .execute_batch(
                "PRAGMA synchronous = FULL;
                 PRAGMA foreign_keys = ON;
                 CREATE TABLE IF NOT EXISTS reservation_effects (
                    id INTEGER PRIMARY KEY,
                    units INTEGER NOT NULL CHECK (units BETWEEN 1 AND 100)
                 ) STRICT;
                 CREATE TABLE IF NOT EXISTS reservation_requests (
                    workspace TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    profile_revision INTEGER NOT NULL,
                    request_key TEXT NOT NULL,
                    digest BLOB NOT NULL CHECK (length(digest) = 32),
                    admitted_at INTEGER NOT NULL,
                    expires_at INTEGER NOT NULL,
                    effect_id INTEGER NOT NULL UNIQUE REFERENCES reservation_effects (id),
                    PRIMARY KEY (workspace, actor, profile_revision, request_key)
                 ) STRICT;",
            )
            .map_err(storage_failure)?;
        Ok(Self {
            connection,
            max_effects: i64::from(max_effects),
        })
    }

    /// Admit a synthetic reservation using the host's current scope and clock.
    pub fn reserve(
        &mut self,
        scope: Scope<'_>,
        input: Reservation<'_>,
        now: i64,
    ) -> Result<Admission> {
        if !valid_id(scope.workspace)
            || !valid_id(scope.actor)
            || !valid_id(input.request_key)
            || !valid_id(input.order_id)
            || scope.profile_revision == 0
            || !(1..=100).contains(&input.units)
            || now < 0
        {
            return Err(FailureCode::InvalidInput);
        }
        // A tuple gives these validated arguments a single JSON representation.
        let normalized = serde_json::to_vec(&(input.order_id, input.units))
            .map_err(|_| FailureCode::Internal)?;
        let digest: [u8; 32] = Sha256::digest(normalized).into();
        let tx = self
            .connection
            .transaction_with_behavior(TransactionBehavior::Immediate)
            .map_err(storage_failure)?;
        let prior = tx
            .query_row(
                "SELECT effect_id, digest, admitted_at, expires_at FROM reservation_requests
                 WHERE workspace = ?1 AND actor = ?2 AND profile_revision = ?3 AND request_key = ?4",
                params![scope.workspace, scope.actor, scope.profile_revision, input.request_key],
                |row| {
                    Ok((
                        row.get::<_, i64>(0)?,
                        row.get::<_, Vec<u8>>(1)?,
                        row.get::<_, i64>(2)?,
                        row.get::<_, i64>(3)?,
                    ))
                },
            )
            .optional()
            .map_err(storage_failure)?;
        if let Some((effect_id, previous_digest, admitted_at, expires_at)) = prior {
            if !(admitted_at..expires_at).contains(&now) {
                return Err(FailureCode::UnavailableReference);
            }
            return if previous_digest == digest {
                Ok(Admission::Replayed(effect_id))
            } else {
                Err(FailureCode::Conflict)
            };
        }

        let retained: i64 = tx
            .query_row("SELECT COUNT(*) FROM reservation_effects", [], |row| {
                row.get(0)
            })
            .map_err(storage_failure)?;
        if retained >= self.max_effects {
            return Err(FailureCode::Busy);
        }
        let expires_at = now
            .checked_add(RETENTION_SECONDS)
            .ok_or(FailureCode::InvalidInput)?;
        let effect_id = tx
            .query_row(
                "INSERT INTO reservation_effects (units) VALUES (?1) RETURNING id",
                [input.units],
                |row| row.get(0),
            )
            .map_err(storage_failure)?;
        tx.execute(
            "INSERT INTO reservation_requests
             (workspace, actor, profile_revision, request_key, digest, admitted_at, expires_at, effect_id)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)",
            params![
                scope.workspace, scope.actor, scope.profile_revision, input.request_key,
                digest.as_slice(), now, expires_at, effect_id,
            ],
        )
        .map_err(storage_failure)?;
        tx.commit().map_err(storage_failure)?;
        Ok(Admission::Committed(effect_id))
    }
}

fn valid_id(value: &str) -> bool {
    (1..=64).contains(&value.len())
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
}

fn storage_failure(error: rusqlite::Error) -> FailureCode {
    match error.sqlite_error_code() {
        Some(ErrorCode::DatabaseBusy | ErrorCode::DatabaseLocked) => FailureCode::Busy,
        _ => FailureCode::Internal,
    }
}
