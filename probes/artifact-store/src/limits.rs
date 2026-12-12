use super::{Result, StoreError};
use rusqlite::{OptionalExtension, Transaction, params};
use std::cmp::Ordering;

const DATABASE_BYTES: &str = "database_bytes";

/// Persistent admission limits for the embedded store.
#[derive(Clone, Copy)]
pub struct StoreLimits {
    pub artifact_ids_per_workspace: u32,
    pub grant_rows_per_workspace: u32,
    pub database_bytes: u64,
}

impl Default for StoreLimits {
    fn default() -> Self {
        Self {
            artifact_ids_per_workspace: 65_536,
            grant_rows_per_workspace: 65_536,
            database_bytes: 2 * 1024 * 1024 * 1024,
        }
    }
}

pub(super) fn load(tx: &Transaction<'_>, requested: Option<StoreLimits>) -> Result<StoreLimits> {
    let defaults = StoreLimits::default();
    let has_limits: bool = tx.query_row(
        "SELECT EXISTS(SELECT 1 FROM sqlite_schema WHERE type = 'table' AND name = 'store_limits')",
        [],
        |row| row.get(0),
    )?;
    let previous_bytes = if has_limits {
        stored_limit(tx, DATABASE_BYTES)?
    } else {
        None
    };
    let requested_bytes = requested
        .map(|limits| i64::try_from(limits.database_bytes))
        .transpose()
        .map_err(|_| StoreError::InvalidLimits)?;
    let database_bytes = select_limit(
        previous_bytes,
        i64::try_from(defaults.database_bytes).map_err(|_| StoreError::InvalidLimits)?,
        requested_bytes,
    )?;
    apply_database_limit(tx, database_bytes)?;

    tx.execute_batch(
        "CREATE TABLE IF NOT EXISTS store_limits (
            name TEXT PRIMARY KEY,
            maximum INTEGER NOT NULL CHECK (maximum >= 0)
         ) STRICT;",
    )?;
    persist_limit(tx, DATABASE_BYTES, previous_bytes, database_bytes)?;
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
        database_bytes: u64::try_from(database_bytes).map_err(|_| StoreError::InvalidLimits)?,
    })
}

fn stored_limit(tx: &Transaction<'_>, name: &str) -> Result<Option<i64>> {
    Ok(tx
        .query_row(
            "SELECT maximum FROM store_limits WHERE name = ?1",
            [name],
            |row| row.get(0),
        )
        .optional()?)
}

fn select_limit(previous: Option<i64>, default: i64, requested: Option<i64>) -> Result<i64> {
    let maximum = requested.or(previous).unwrap_or(default);
    if previous.is_some_and(|value| maximum < value) {
        return Err(StoreError::InvalidLimits);
    }
    Ok(maximum)
}

fn persist_limit(
    tx: &Transaction<'_>,
    name: &str,
    previous: Option<i64>,
    maximum: i64,
) -> Result<()> {
    if previous != Some(maximum) {
        tx.execute(
            "INSERT INTO store_limits (name, maximum) VALUES (?1, ?2)
             ON CONFLICT (name) DO UPDATE SET maximum = excluded.maximum",
            params![name, maximum],
        )?;
    }
    Ok(())
}

fn configure(
    tx: &Transaction<'_>,
    name: &str,
    default: i64,
    requested: Option<i64>,
) -> Result<i64> {
    let previous = stored_limit(tx, name)?;
    let maximum = select_limit(previous, default, requested)?;
    persist_limit(tx, name, previous, maximum)?;
    Ok(maximum)
}

fn apply_database_limit(tx: &Transaction<'_>, bytes: i64) -> Result<()> {
    let page_size: i64 = tx.pragma_query_value(None, "page_size", |row| row.get(0))?;
    let pages = bytes
        .checked_div(page_size)
        .filter(|count| *count > 0)
        .ok_or(StoreError::InvalidLimits)?;
    let applied: i64 =
        tx.pragma_update_and_check(None, "max_page_count", pages, |row| row.get(0))?;
    match applied.cmp(&pages) {
        Ordering::Equal => Ok(()),
        Ordering::Greater => Err(StoreError::QuotaExceeded),
        Ordering::Less => Err(StoreError::InvalidLimits),
    }
}
