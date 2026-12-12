use super::{Result, StoreError};
use rusqlite::{OptionalExtension, Transaction, params};

/// Persistent admission limits for the embedded store.
#[derive(Clone, Copy)]
pub struct StoreLimits {
    pub artifact_ids_per_workspace: u32,
    pub grant_rows_per_workspace: u32,
}

impl Default for StoreLimits {
    fn default() -> Self {
        Self {
            artifact_ids_per_workspace: 65_536,
            grant_rows_per_workspace: 65_536,
        }
    }
}

pub(super) fn load(tx: &Transaction<'_>, requested: Option<StoreLimits>) -> Result<StoreLimits> {
    tx.execute_batch(
        "CREATE TABLE IF NOT EXISTS store_limits (
            name TEXT PRIMARY KEY,
            maximum INTEGER NOT NULL CHECK (maximum >= 0)
         ) STRICT;",
    )?;
    let defaults = StoreLimits::default();
    let artifact_ids = configure(
        tx,
        "artifact_ids_per_workspace",
        i64::from(defaults.artifact_ids_per_workspace),
        requested.map(|limits| i64::from(limits.artifact_ids_per_workspace)),
    )?;
    let grant_rows = configure(
        tx,
        "grant_rows_per_workspace",
        i64::from(defaults.grant_rows_per_workspace),
        requested.map(|limits| i64::from(limits.grant_rows_per_workspace)),
    )?;
    Ok(StoreLimits {
        artifact_ids_per_workspace: u32::try_from(artifact_ids)
            .map_err(|_| StoreError::InvalidLimits)?,
        grant_rows_per_workspace: u32::try_from(grant_rows)
            .map_err(|_| StoreError::InvalidLimits)?,
    })
}

fn configure(
    tx: &Transaction<'_>,
    name: &str,
    default: i64,
    requested: Option<i64>,
) -> Result<i64> {
    let previous: Option<i64> = tx
        .query_row(
            "SELECT maximum FROM store_limits WHERE name = ?1",
            [name],
            |row| row.get(0),
        )
        .optional()?;
    let maximum = requested.or(previous).unwrap_or(default);
    if previous.is_some_and(|value| maximum < value) {
        return Err(StoreError::InvalidLimits);
    }
    if previous != Some(maximum) {
        tx.execute(
            "INSERT INTO store_limits (name, maximum) VALUES (?1, ?2)
             ON CONFLICT (name) DO UPDATE SET maximum = excluded.maximum",
            params![name, maximum],
        )?;
    }
    Ok(maximum)
}
