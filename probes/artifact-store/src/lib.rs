//! Embedded M1.2 storage experiment for synthetic evidence.
//! The host supplies the scope, private database location, quota, and clock.

use rusqlite::{
    Connection, ErrorCode, OptionalExtension, Transaction, TransactionBehavior, params,
};
use sha2::{Digest, Sha256};
use std::{collections::BTreeSet, ops::Range, path::Path, time::Instant};

mod capability;
mod investigation;
mod limits;
pub use capability::{AuthorizedCheck, CapabilityPolicy};
pub use investigation::{InvestigationLease, StoredAgentRun};
pub use limits::StoreLimits;

const RETENTION_SECONDS: i64 = 24 * 60 * 60;
const DERIVED_RETENTION_SECONDS: i64 = 7 * RETENTION_SECONDS;
const LEASE_SECONDS: i64 = 30;
const SWEEP_LIMIT: u32 = 64;
const DERIVED_READ_GRANTS: &str = "derived_read_grants";

#[derive(Debug, PartialEq, Eq)]
pub enum StoreError {
    InvalidArtifact,
    InvalidScope,
    InvalidLimits,
    DuplicateId,
    QuotaExceeded,
    Unavailable,
    Cancelled,
    Storage,
}

impl From<rusqlite::Error> for StoreError {
    fn from(error: rusqlite::Error) -> Self {
        match error.sqlite_error_code() {
            Some(ErrorCode::DiskFull) => Self::QuotaExceeded,
            _ => Self::Storage,
        }
    }
}

type Result<T> = std::result::Result<T, StoreError>;

pub struct Scope {
    workspace: String,
    owner: String,
}

impl Scope {
    /// Construct a scope from the host's trusted identity configuration.
    pub fn new(workspace: &str, owner: &str) -> Result<Self> {
        if !valid_id(workspace) || !valid_id(owner) {
            return Err(StoreError::InvalidScope);
        }
        Ok(Self {
            workspace: workspace.into(),
            owner: owner.into(),
        })
    }
}

pub struct Store {
    conn: Connection,
    quota_bytes: i64,
    limits: StoreLimits,
}

/// A snapshot delta supplied by the host's scoped source registry.
pub struct RegisteredDelta<'a> {
    pub workspace: &'a str,
    pub base: &'a str,
    pub head: &'a str,
    pub files: &'a [&'a str],
}

/// Approved recommendations for a diff, resolved by the host's scenario registry.
pub struct ScenarioMap<'a> {
    pub workspace: &'a str,
    pub diff_id: &'a str,
    pub revision: &'a str,
    pub scenarios: &'a [&'a str],
}

#[derive(Debug, PartialEq, Eq)]
pub struct StoredImpactReport {
    pub bytes: Vec<u8>,
    pub scenario_map_revision: Option<String>,
}

struct DerivedRecord {
    bytes: Vec<u8>,
    source_id: String,
    scenario_map_revision: Option<String>,
    reader_generation: i64,
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum SourceKind {
    History,
    FailureTrace,
    GitDiff,
}

impl SourceKind {
    fn producer(self) -> &'static str {
        match self {
            Self::History | Self::FailureTrace => "ackcident",
            Self::GitDiff => "importer",
        }
    }

    fn tables(self) -> (&'static str, &'static str) {
        match self {
            Self::History => ("histories", "history_read_grants"),
            Self::FailureTrace => ("failure_traces", "trace_read_grants"),
            Self::GitDiff => ("git_diffs", "diff_read_grants"),
        }
    }
}

/// Derived artifacts with one source, available for explicit read grants.
#[derive(Clone, Copy)]
pub enum DerivedKind {
    Verdict,
    IncidentReport,
    ImpactReport,
}

impl DerivedKind {
    fn producer(self) -> &'static str {
        match self {
            Self::Verdict => "paradox",
            Self::IncidentReport => "blackbox",
            Self::ImpactReport => "entropy",
        }
    }

    fn source(self) -> SourceKind {
        match self {
            Self::Verdict => SourceKind::History,
            Self::IncidentReport => SourceKind::FailureTrace,
            Self::ImpactReport => SourceKind::GitDiff,
        }
    }

    fn columns(self) -> (&'static str, &'static str, &'static str) {
        match self {
            Self::Verdict => ("verdicts", "history_id", "history_generation"),
            Self::IncidentReport => ("incident_reports", "trace_id", "trace_generation"),
            Self::ImpactReport => ("impact_reports", "diff_id", "diff_generation"),
        }
    }
}

/// A short-lived authorization handle. The store checks access again on use.
pub struct ReadLease<'a> {
    store: &'a Store,
    scope: &'a Scope,
    kind: SourceKind,
    id: &'a str,
    generation: i64,
    issued_at: i64,
    expires_at: i64,
}

impl ReadLease<'_> {
    pub fn read(&self, now: i64) -> Result<Vec<u8>> {
        if !(self.issued_at..self.expires_at).contains(&now) {
            return Err(StoreError::Unavailable);
        }
        self.store
            .read_authorized(
                self.kind.tables(),
                self.scope,
                self.id,
                now,
                Some(self.generation),
            )
            .map(|(bytes, _)| bytes)
    }

    /// Derive a reservation verdict and record its lineage under the same
    /// transaction that checks the source lease.
    pub fn publish_verdict(&self, id: &str, run_id: &str, now: i64) -> Result<()> {
        self.publish_reservation_verdict(id, run_id, now, &|| false)
            .map(drop)
    }

    pub fn publish_reservation_verdict(
        &self,
        id: &str,
        run_id: &str,
        now: i64,
        cancelled: &dyn Fn() -> bool,
    ) -> Result<alchemy_contracts::Verdict> {
        if self.kind != SourceKind::History
            || self.scope.owner != "paradox"
            || !valid_id(id)
            || !valid_id(run_id)
        {
            return Err(StoreError::InvalidArtifact);
        }
        let tx = Transaction::new_unchecked(&self.store.conn, TransactionBehavior::Immediate)?;
        let source = self.read(now)?;
        let started = Instant::now();
        let (_, verdict) = alchemy_contracts::check_history_envelope(&source)
            .map_err(|_| StoreError::Unavailable)?;
        let elapsed_ms =
            i64::try_from(started.elapsed().as_millis()).map_err(|_| StoreError::Storage)?;
        if cancelled() {
            return Err(StoreError::Cancelled);
        }
        self.insert_verdict(&tx, id, run_id, &verdict, elapsed_ms, now)?;
        if cancelled() {
            return Err(StoreError::Cancelled);
        }
        tx.commit()?;
        Ok(verdict)
    }

    /// Check a leased history, then recheck the source and publish the analysis atomically.
    pub fn publish_paradox_verdict(
        &self,
        id: &str,
        run_id: &str,
        build_sha256: &str,
        limits: alchemy_contracts::RegisterLimits,
        clock: &dyn Fn() -> Result<i64>,
        cancelled: &dyn Fn() -> bool,
    ) -> Result<alchemy_contracts::Verdict> {
        use alchemy_contracts::{RegisterError, SearchCharges};

        if self.kind != SourceKind::History
            || self.scope.owner != "paradox"
            || !valid_id(id)
            || !valid_id(run_id)
            || build_sha256.len() != 64
            || !build_sha256
                .bytes()
                .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
        {
            return Err(StoreError::InvalidArtifact);
        }
        let source = self.read(clock()?)?;
        if cancelled() {
            return Err(StoreError::Cancelled);
        }
        let started = Instant::now();
        let (verdict, charges) = match alchemy_contracts::check_history_envelope(&source) {
            Ok((_, verdict)) => (verdict, SearchCharges::default()),
            Err(_) => {
                let analysis =
                    alchemy_contracts::check_register_history_envelope(&source, limits, cancelled)
                        .map_err(|error| match error {
                            RegisterError::InvalidHistory => StoreError::Unavailable,
                            RegisterError::Cancelled => StoreError::Cancelled,
                        })?;
                (analysis.verdict, analysis.charges)
            }
        };
        let elapsed_ms =
            i64::try_from(started.elapsed().as_millis()).map_err(|_| StoreError::Storage)?;
        if cancelled() {
            return Err(StoreError::Cancelled);
        }
        let tx = Transaction::new_unchecked(&self.store.conn, TransactionBehavior::Immediate)?;
        let now = clock()?;
        if self.read(now)? != source {
            return Err(StoreError::Unavailable);
        }
        self.insert_verdict(&tx, id, run_id, &verdict, elapsed_ms, now)?;
        let scratch_bytes =
            i64::try_from(charges.scratch_bytes).map_err(|_| StoreError::Storage)?;
        tx.execute(
            "INSERT INTO verdict_analyses (workspace, artifact_id, model, build_sha256, expanded_states, scratch_bytes)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6)",
            params![self.scope.workspace, id, verdict.model, build_sha256,
                    charges.expanded_states, scratch_bytes],
        )?;
        if cancelled() {
            return Err(StoreError::Cancelled);
        }
        tx.commit()?;
        Ok(verdict)
    }

    fn insert_verdict(
        &self,
        tx: &Transaction<'_>,
        id: &str,
        run_id: &str,
        verdict: &alchemy_contracts::Verdict,
        elapsed_ms: i64,
        now: i64,
    ) -> Result<()> {
        let bytes = serde_json::to_vec(&serde_json::json!({
            "schema_version": 1,
            "kind": "verdict",
            "artifact_id": id,
            "run_id": run_id,
            "producer": "paradox",
            "input_ids": [self.id],
            "payload": verdict,
        }))
        .map_err(|_| StoreError::Storage)?;
        self.insert_derived(tx, DerivedKind::Verdict, id, &bytes, now)?;
        tx.execute(
            "INSERT INTO verdict_timings (workspace, artifact_id, elapsed_ms) VALUES (?1, ?2, ?3)",
            params![self.scope.workspace, id, elapsed_ms],
        )?;
        Ok(())
    }

    /// Record a Blackbox report only after checking its claims and current trace lease.
    pub fn publish_incident_report(&self, bytes: &[u8], now: i64) -> Result<String> {
        if self.kind != SourceKind::FailureTrace || self.scope.owner != "blackbox" {
            return Err(StoreError::InvalidArtifact);
        }
        let tx = Transaction::new_unchecked(&self.store.conn, TransactionBehavior::Immediate)?;
        let trace = self.read(now)?;
        let (id, trace_id) = alchemy_contracts::check_incident_report_source(bytes, &trace)
            .map_err(|_| StoreError::InvalidArtifact)?;
        if trace_id != self.id {
            return Err(StoreError::Unavailable);
        }
        self.insert_derived(&tx, DerivedKind::IncidentReport, &id, bytes, now)?;
        tx.commit()?;
        Ok(id)
    }

    /// Record an Entropy report for the leased diff and its approved scenario map.
    pub fn publish_impact_report(
        &self,
        bytes: &[u8],
        scenario_map: Option<&ScenarioMap<'_>>,
        now: i64,
    ) -> Result<String> {
        if self.kind != SourceKind::GitDiff || self.scope.owner != "entropy" {
            return Err(StoreError::InvalidArtifact);
        }
        let report = alchemy_contracts::impact_report_references(bytes)
            .map_err(|_| StoreError::InvalidArtifact)?;
        if report.diff_id != self.id {
            return Err(StoreError::InvalidArtifact);
        }
        let revision = match scenario_map {
            Some(map) => {
                if map.workspace != self.scope.workspace || map.diff_id != self.id {
                    return Err(StoreError::Unavailable);
                }
                let approved: BTreeSet<_> = map.scenarios.iter().copied().collect();
                if !valid_id(map.revision)
                    || !report
                        .suggested_scenarios
                        .iter()
                        .all(|scenario| approved.contains(scenario.as_str()))
                {
                    return Err(StoreError::InvalidArtifact);
                }
                Some(map.revision)
            }
            None if report.suggested_scenarios.is_empty() => None,
            None => return Err(StoreError::InvalidArtifact),
        };

        let tx = Transaction::new_unchecked(&self.store.conn, TransactionBehavior::Immediate)?;
        self.read(now)?;
        let id = report.artifact_id;
        let (expires_at, digest) = self.prepare_derived_write(&tx, &id, bytes, now)?;
        tx.execute(
            "INSERT INTO impact_reports
             (workspace, artifact_id, owner, expires_at, digest, bytes, diff_id, diff_generation, scenario_map_revision)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9)",
            params![self.scope.workspace, id, self.scope.owner, expires_at, digest.as_slice(),
                bytes, self.id, self.generation, revision],
        )?;
        tx.commit()?;
        Ok(id)
    }

    fn insert_derived(
        &self,
        tx: &Transaction<'_>,
        kind: DerivedKind,
        id: &str,
        bytes: &[u8],
        now: i64,
    ) -> Result<()> {
        let (expires_at, digest) = self.prepare_derived_write(tx, id, bytes, now)?;
        let (table, source_id, source_generation) = kind.columns();
        tx.execute(
            &format!(
                "INSERT INTO {table}
                 (workspace, artifact_id, owner, expires_at, digest, bytes, {source_id}, {source_generation})
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8)"
            ),
            params![self.scope.workspace, id, self.scope.owner, expires_at, digest.as_slice(),
                bytes, self.id, self.generation],
        )?;
        Ok(())
    }

    fn prepare_derived_write(
        &self,
        tx: &Transaction<'_>,
        id: &str,
        bytes: &[u8],
        now: i64,
    ) -> Result<(i64, [u8; 32])> {
        self.store
            .validate_capacity(tx, self.scope, id, bytes.len())?;
        let expires_at = now
            .checked_add(DERIVED_RETENTION_SECONDS)
            .ok_or(StoreError::Storage)?;
        Ok((expires_at, Sha256::digest(bytes).into()))
    }
}

impl Store {
    /// Open a probe database under an operator-controlled private directory.
    pub fn open(path: &Path, quota_bytes: u32) -> Result<Self> {
        Self::open_database(path, quota_bytes, None)
    }

    /// Create a database with explicit limits or raise the persisted limits.
    pub fn open_with_limits(path: &Path, quota_bytes: u32, limits: StoreLimits) -> Result<Self> {
        Self::open_database(path, quota_bytes, Some(limits))
    }

    /// Return the persisted limits applied when this connection opened.
    pub fn limits(&self) -> StoreLimits {
        self.limits
    }

    fn open_database(
        path: &Path,
        quota_bytes: u32,
        requested: Option<StoreLimits>,
    ) -> Result<Self> {
        let mut conn = Connection::open(path)?;
        conn.execute_batch(
            "PRAGMA synchronous = FULL;
             PRAGMA foreign_keys = ON;",
        )?;
        let tx = conn.transaction_with_behavior(TransactionBehavior::Immediate)?;
        let limits = limits::load(&tx, requested)?;
        tx.execute_batch(
            "CREATE TABLE IF NOT EXISTS histories (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                owner TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                digest BLOB NOT NULL CHECK (length(digest) = 32),
                bytes BLOB CHECK (length(bytes) BETWEEN 1 AND 1048576),
                PRIMARY KEY (workspace, artifact_id)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS history_read_grants (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                reader TEXT NOT NULL,
                generation INTEGER NOT NULL CHECK (generation > 0),
                expires_at INTEGER,
                PRIMARY KEY (workspace, artifact_id, reader),
                FOREIGN KEY (workspace, artifact_id) REFERENCES histories (workspace, artifact_id)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS failure_traces (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                owner TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                digest BLOB NOT NULL CHECK (length(digest) = 32),
                bytes BLOB CHECK (length(bytes) BETWEEN 1 AND 1048576),
                PRIMARY KEY (workspace, artifact_id)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS trace_read_grants (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                reader TEXT NOT NULL,
                generation INTEGER NOT NULL CHECK (generation > 0),
                expires_at INTEGER,
                PRIMARY KEY (workspace, artifact_id, reader),
                FOREIGN KEY (workspace, artifact_id) REFERENCES failure_traces (workspace, artifact_id)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS verdicts (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                owner TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                digest BLOB NOT NULL CHECK (length(digest) = 32),
                bytes BLOB CHECK (length(bytes) BETWEEN 1 AND 1048576),
                history_id TEXT NOT NULL,
                history_generation INTEGER NOT NULL CHECK (history_generation > 0),
                PRIMARY KEY (workspace, artifact_id),
                FOREIGN KEY (workspace, history_id) REFERENCES histories (workspace, artifact_id)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS verdict_timings (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                elapsed_ms INTEGER NOT NULL CHECK (elapsed_ms BETWEEN 0 AND 9007199254740991),
                PRIMARY KEY (workspace, artifact_id),
                FOREIGN KEY (workspace, artifact_id) REFERENCES verdicts (workspace, artifact_id)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS verdict_analyses (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                model TEXT NOT NULL CHECK (model IN ('reservation_once_v1','register_v1')),
                build_sha256 TEXT NOT NULL CHECK (length(build_sha256) = 64),
                expanded_states INTEGER NOT NULL CHECK (expanded_states BETWEEN 0 AND 100000),
                scratch_bytes INTEGER NOT NULL CHECK (scratch_bytes BETWEEN 0 AND 67108864),
                PRIMARY KEY (workspace, artifact_id),
                FOREIGN KEY (workspace, artifact_id) REFERENCES verdicts (workspace, artifact_id)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS incident_reports (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                owner TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                digest BLOB NOT NULL CHECK (length(digest) = 32),
                bytes BLOB CHECK (length(bytes) BETWEEN 1 AND 1048576),
                trace_id TEXT NOT NULL,
                trace_generation INTEGER NOT NULL CHECK (trace_generation > 0),
                PRIMARY KEY (workspace, artifact_id),
                FOREIGN KEY (workspace, trace_id) REFERENCES failure_traces (workspace, artifact_id)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS git_diffs (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                owner TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                digest BLOB NOT NULL CHECK (length(digest) = 32),
                bytes BLOB CHECK (length(bytes) BETWEEN 1 AND 1048576),
                PRIMARY KEY (workspace, artifact_id)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS diff_read_grants (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                reader TEXT NOT NULL,
                generation INTEGER NOT NULL CHECK (generation > 0),
                expires_at INTEGER,
                PRIMARY KEY (workspace, artifact_id, reader),
                FOREIGN KEY (workspace, artifact_id) REFERENCES git_diffs (workspace, artifact_id)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS impact_reports (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                owner TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                digest BLOB NOT NULL CHECK (length(digest) = 32),
                bytes BLOB CHECK (length(bytes) BETWEEN 1 AND 1048576),
                diff_id TEXT NOT NULL,
                diff_generation INTEGER NOT NULL CHECK (diff_generation > 0),
                scenario_map_revision TEXT CHECK (length(scenario_map_revision) BETWEEN 1 AND 64),
                PRIMARY KEY (workspace, artifact_id),
                FOREIGN KEY (workspace, diff_id) REFERENCES git_diffs (workspace, artifact_id)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS derived_read_grants (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                reader TEXT NOT NULL,
                generation INTEGER NOT NULL CHECK (generation > 0),
                expires_at INTEGER,
                PRIMARY KEY (workspace, artifact_id, reader)
             ) STRICT;
             CREATE TABLE IF NOT EXISTS agent_runs (
                workspace TEXT NOT NULL,
                artifact_id TEXT NOT NULL,
                owner TEXT NOT NULL,
                expires_at INTEGER NOT NULL,
                digest BLOB NOT NULL CHECK (length(digest) = 32),
                bytes BLOB CHECK (length(bytes) BETWEEN 1 AND 1048576),
                trace_id TEXT NOT NULL,
                trace_generation INTEGER NOT NULL CHECK (trace_generation > 0),
                report_id TEXT NOT NULL,
                report_generation INTEGER NOT NULL CHECK (report_generation > 0),
                adapter_revision TEXT NOT NULL CHECK (length(adapter_revision) BETWEEN 1 AND 64),
                PRIMARY KEY (workspace, artifact_id),
                FOREIGN KEY (workspace, trace_id) REFERENCES failure_traces (workspace, artifact_id),
                FOREIGN KEY (workspace, report_id) REFERENCES incident_reports (workspace, artifact_id)
             ) STRICT;",
        )?;
        tx.commit()?;
        Ok(Self {
            conn,
            quota_bytes: i64::from(quota_bytes),
            limits,
        })
    }

    /// Commit the original bytes and their digest together. Incoming IDs name
    /// synthetic fixtures and never participate in filesystem resolution.
    pub fn publish_history(&mut self, scope: &Scope, bytes: &[u8], now: i64) -> Result<String> {
        self.publish_source(SourceKind::History, scope, bytes, now, |bytes| {
            alchemy_contracts::check_history_envelope(bytes)
                .map(|(id, _)| id)
                .or_else(|_| alchemy_contracts::register_history_id(bytes))
        })
    }

    /// Commit a validated ACKcident failure trace with its original bytes.
    pub fn publish_trace(&mut self, scope: &Scope, bytes: &[u8], now: i64) -> Result<String> {
        self.publish_source(
            SourceKind::FailureTrace,
            scope,
            bytes,
            now,
            alchemy_contracts::failure_trace_id,
        )
    }

    /// Publish only a Git diff that matches the importer's registered delta.
    pub fn publish_git_diff(
        &mut self,
        scope: &Scope,
        bytes: &[u8],
        delta: &RegisteredDelta<'_>,
        now: i64,
    ) -> Result<String> {
        if scope.workspace != delta.workspace {
            return Err(StoreError::Unavailable);
        }
        self.publish_source(SourceKind::GitDiff, scope, bytes, now, |bytes| {
            alchemy_contracts::check_git_diff_delta(bytes, delta.base, delta.head, delta.files)
        })
    }

    fn publish_source(
        &mut self,
        kind: SourceKind,
        scope: &Scope,
        bytes: &[u8],
        now: i64,
        validate: impl FnOnce(&[u8]) -> std::result::Result<String, &'static str>,
    ) -> Result<String> {
        if scope.owner != kind.producer() {
            return Err(StoreError::InvalidArtifact);
        }
        let artifact_id = validate(bytes).map_err(|_| StoreError::InvalidArtifact)?;
        let expires_at = now
            .checked_add(RETENTION_SECONDS)
            .ok_or(StoreError::Storage)?;
        let digest: [u8; 32] = Sha256::digest(bytes).into();
        let tx = Transaction::new_unchecked(&self.conn, TransactionBehavior::Immediate)?;

        self.validate_capacity(&tx, scope, &artifact_id, bytes.len())?;
        let (table, _) = kind.tables();
        tx.execute(
            &format!(
                "INSERT INTO {table} (workspace, artifact_id, owner, expires_at, digest, bytes)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6)"
            ),
            params![
                scope.workspace,
                artifact_id,
                scope.owner,
                expires_at,
                digest.as_slice(),
                bytes
            ],
        )?;
        tx.commit()?;
        Ok(artifact_id)
    }

    fn validate_capacity(
        &self,
        tx: &Transaction<'_>,
        scope: &Scope,
        id: &str,
        size: usize,
    ) -> Result<()> {
        let existing: bool = tx.query_row(
            "SELECT EXISTS(SELECT 1 FROM histories WHERE workspace = ?1 AND artifact_id = ?2
               UNION ALL SELECT 1 FROM verdicts WHERE workspace = ?1 AND artifact_id = ?2
               UNION ALL SELECT 1 FROM failure_traces WHERE workspace = ?1 AND artifact_id = ?2
               UNION ALL SELECT 1 FROM incident_reports WHERE workspace = ?1 AND artifact_id = ?2
               UNION ALL SELECT 1 FROM git_diffs WHERE workspace = ?1 AND artifact_id = ?2
               UNION ALL SELECT 1 FROM impact_reports WHERE workspace = ?1 AND artifact_id = ?2
               UNION ALL SELECT 1 FROM agent_runs WHERE workspace = ?1 AND artifact_id = ?2)",
            params![scope.workspace, id],
            |row| row.get(0),
        )?;
        if existing {
            return Err(StoreError::DuplicateId);
        }

        let (used, artifact_ids): (i64, i64) = tx.query_row(
            "SELECT COALESCE(SUM(length(bytes)), 0), COUNT(*) FROM (
                 SELECT bytes FROM histories WHERE workspace = ?1
                 UNION ALL SELECT bytes FROM verdicts WHERE workspace = ?1
                 UNION ALL SELECT bytes FROM failure_traces WHERE workspace = ?1
                 UNION ALL SELECT bytes FROM incident_reports WHERE workspace = ?1
                 UNION ALL SELECT bytes FROM git_diffs WHERE workspace = ?1
                 UNION ALL SELECT bytes FROM impact_reports WHERE workspace = ?1
                 UNION ALL SELECT bytes FROM agent_runs WHERE workspace = ?1
             )",
            [&scope.workspace],
            |row| Ok((row.get(0)?, row.get(1)?)),
        )?;
        let size = i64::try_from(size).map_err(|_| StoreError::InvalidArtifact)?;
        if used > self.quota_bytes - size
            || artifact_ids >= i64::from(self.limits.artifact_ids_per_workspace)
        {
            return Err(StoreError::QuotaExceeded);
        }
        Ok(())
    }

    /// Resolve the verdict and its input against a single database snapshot.
    pub fn read_verdict(&self, scope: &Scope, id: &str, now: i64) -> Result<Vec<u8>> {
        self.read_derived(DerivedKind::Verdict, scope, id, now)
            .map(|record| record.bytes)
    }

    /// Read the analyzed result with its original elapsed time using the same authorization snapshot.
    pub fn read_reservation_verdict(
        &self,
        scope: &Scope,
        id: &str,
        now: i64,
    ) -> Result<(Vec<u8>, i64)> {
        let tx = self.conn.unchecked_transaction()?;
        let record =
            self.read_derived_in_snapshot(&tx, DerivedKind::Verdict, scope, id, now, None)?;
        let elapsed_ms = tx
            .query_row(
                "SELECT elapsed_ms FROM verdict_timings WHERE workspace = ?1 AND artifact_id = ?2",
                params![scope.workspace, id],
                |row| row.get(0),
            )
            .optional()?
            .ok_or(StoreError::Unavailable)?;
        tx.commit()?;
        Ok((record.bytes, elapsed_ms))
    }

    /// Read the verdict and its recorded charges while rechecking the source lease.
    pub fn read_paradox_verdict(
        &self,
        scope: &Scope,
        id: &str,
        now: i64,
    ) -> Result<(Vec<u8>, alchemy_contracts::SearchCharges)> {
        let tx = self.conn.unchecked_transaction()?;
        let record =
            self.read_derived_in_snapshot(&tx, DerivedKind::Verdict, scope, id, now, None)?;
        let (elapsed_ms, expanded_states, scratch_bytes) = tx.query_row(
            "SELECT timing.elapsed_ms, COALESCE(analysis.expanded_states, 0), COALESCE(analysis.scratch_bytes, 0)
             FROM verdict_timings timing LEFT JOIN verdict_analyses analysis USING (workspace, artifact_id)
             WHERE timing.workspace = ?1 AND timing.artifact_id = ?2",
            params![scope.workspace, id],
            |row| Ok((row.get::<_, i64>(0)?, row.get(1)?, row.get::<_, u32>(2)?)),
        ).optional()?.ok_or(StoreError::Unavailable)?;
        tx.commit()?;
        Ok((
            record.bytes,
            alchemy_contracts::SearchCharges {
                elapsed_ms: u64::try_from(elapsed_ms).map_err(|_| StoreError::Unavailable)?,
                expanded_states,
                scratch_bytes: scratch_bytes as usize,
            },
        ))
    }

    /// Resolve the report and its source trace against a single database snapshot.
    pub fn read_incident_report(&self, scope: &Scope, id: &str, now: i64) -> Result<Vec<u8>> {
        self.read_derived(DerivedKind::IncidentReport, scope, id, now)
            .map(|record| record.bytes)
    }

    /// Load the report and its map revision while rechecking the original diff grant.
    pub fn read_impact_report(
        &self,
        scope: &Scope,
        id: &str,
        now: i64,
    ) -> Result<StoredImpactReport> {
        let record = self.read_derived(DerivedKind::ImpactReport, scope, id, now)?;
        Ok(StoredImpactReport {
            bytes: record.bytes,
            scenario_map_revision: record.scenario_map_revision,
        })
    }

    fn read_derived(
        &self,
        kind: DerivedKind,
        scope: &Scope,
        id: &str,
        now: i64,
    ) -> Result<DerivedRecord> {
        let tx = self.conn.unchecked_transaction()?;
        let record = self.read_derived_in_snapshot(&tx, kind, scope, id, now, None)?;
        tx.commit()?;
        Ok(record)
    }

    fn read_derived_in_snapshot(
        &self,
        tx: &Transaction<'_>,
        kind: DerivedKind,
        scope: &Scope,
        id: &str,
        now: i64,
        expected_generation: Option<i64>,
    ) -> Result<DerivedRecord> {
        let (table, source_id, source_generation) = kind.columns();
        let (bytes, reader_generation) = self.read_authorized(
            (table, DERIVED_READ_GRANTS),
            scope,
            id,
            now,
            expected_generation,
        )?;
        let revision_column = match kind {
            DerivedKind::ImpactReport => "scenario_map_revision",
            _ => "NULL",
        };
        let (source_ref, generation, revision): (String, i64, Option<String>) = tx
            .query_row(
                &format!(
                    "SELECT {source_id}, {source_generation}, {revision_column} FROM {table}
                     WHERE workspace = ?1 AND artifact_id = ?2 AND owner = ?3"
                ),
                params![scope.workspace, id, kind.producer()],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
            )
            .optional()?
            .ok_or(StoreError::Unavailable)?;
        let producer = Scope::new(&scope.workspace, kind.producer())?;
        let (source, _) = self.read_authorized(
            kind.source().tables(),
            &producer,
            &source_ref,
            now,
            Some(generation),
        )?;
        let (artifact_id, source_id) = match kind {
            DerivedKind::Verdict => alchemy_contracts::check_paradox_verdict_envelope(&bytes),
            DerivedKind::IncidentReport => {
                alchemy_contracts::check_incident_report_source(&bytes, &source)
            }
            DerivedKind::ImpactReport => {
                let report = alchemy_contracts::impact_report_references(&bytes)
                    .map_err(|_| StoreError::Unavailable)?;
                if revision.as_deref().is_some_and(|value| !valid_id(value))
                    || (revision.is_none() && !report.suggested_scenarios.is_empty())
                {
                    return Err(StoreError::Unavailable);
                }
                Ok((report.artifact_id, report.diff_id))
            }
        }
        .map_err(|_| StoreError::Unavailable)?;
        if artifact_id != id || source_id != source_ref {
            return Err(StoreError::Unavailable);
        }
        Ok(DerivedRecord {
            bytes,
            source_id: source_ref,
            scenario_map_revision: revision,
            reader_generation,
        })
    }

    /// An inaccessible, missing, expired, or corrupted history is unavailable.
    pub fn read_history(&self, scope: &Scope, id: &str, now: i64) -> Result<Vec<u8>> {
        self.read_authorized(SourceKind::History.tables(), scope, id, now, None)
            .map(|(bytes, _)| bytes)
    }

    pub fn read_trace(&self, scope: &Scope, id: &str, now: i64) -> Result<Vec<u8>> {
        self.read_authorized(SourceKind::FailureTrace.tables(), scope, id, now, None)
            .map(|(bytes, _)| bytes)
    }

    pub fn read_git_diff(&self, scope: &Scope, id: &str, now: i64) -> Result<Vec<u8>> {
        self.read_authorized(SourceKind::GitDiff.tables(), scope, id, now, None)
            .map(|(bytes, _)| bytes)
    }

    pub fn lease_history<'a>(
        &'a self,
        scope: &'a Scope,
        id: &'a str,
        now: i64,
    ) -> Result<ReadLease<'a>> {
        self.lease_source(SourceKind::History, scope, id, now)
    }

    pub fn lease_trace<'a>(
        &'a self,
        scope: &'a Scope,
        id: &'a str,
        now: i64,
    ) -> Result<ReadLease<'a>> {
        self.lease_source(SourceKind::FailureTrace, scope, id, now)
    }

    pub fn lease_git_diff<'a>(
        &'a self,
        scope: &'a Scope,
        id: &'a str,
        now: i64,
    ) -> Result<ReadLease<'a>> {
        self.lease_source(SourceKind::GitDiff, scope, id, now)
    }

    fn lease_source<'a>(
        &'a self,
        kind: SourceKind,
        scope: &'a Scope,
        id: &'a str,
        now: i64,
    ) -> Result<ReadLease<'a>> {
        let expires_at = now
            .checked_add(LEASE_SECONDS)
            .ok_or(StoreError::Unavailable)?;
        let (_, generation) = self.read_authorized(kind.tables(), scope, id, now, None)?;
        Ok(ReadLease {
            store: self,
            scope,
            kind,
            id,
            generation,
            issued_at: now,
            expires_at,
        })
    }

    /// The artifact owner may grant one other principal in the same workspace
    /// access to one history. Renewing a grant invalidates earlier leases.
    pub fn grant_read(
        &self,
        owner: &Scope,
        reader: &Scope,
        id: &str,
        now: i64,
        expires_at: i64,
    ) -> Result<()> {
        self.grant_artifact_read(
            SourceKind::History.tables(),
            owner,
            reader,
            id,
            now..expires_at,
        )
    }

    pub fn grant_trace_read(
        &self,
        owner: &Scope,
        reader: &Scope,
        id: &str,
        now: i64,
        expires_at: i64,
    ) -> Result<()> {
        self.grant_artifact_read(
            SourceKind::FailureTrace.tables(),
            owner,
            reader,
            id,
            now..expires_at,
        )
    }

    pub fn grant_git_diff_read(
        &self,
        owner: &Scope,
        reader: &Scope,
        id: &str,
        now: i64,
        expires_at: i64,
    ) -> Result<()> {
        self.grant_artifact_read(
            SourceKind::GitDiff.tables(),
            owner,
            reader,
            id,
            now..expires_at,
        )
    }

    /// Share one derived artifact. The reader receives only the derived bytes.
    pub fn grant_derived_read(
        &self,
        kind: DerivedKind,
        owner: &Scope,
        reader: &Scope,
        id: &str,
        now: i64,
        expires_at: i64,
    ) -> Result<()> {
        let (table, _, _) = kind.columns();
        self.grant_artifact_read(
            (table, DERIVED_READ_GRANTS),
            owner,
            reader,
            id,
            now..expires_at,
        )
    }

    fn grant_artifact_read(
        &self,
        (table, grants): (&'static str, &'static str),
        owner: &Scope,
        reader: &Scope,
        id: &str,
        window: Range<i64>,
    ) -> Result<()> {
        if owner.workspace != reader.workspace
            || owner.owner == reader.owner
            || !valid_id(id)
            || window.is_empty()
        {
            return Err(StoreError::Unavailable);
        }
        let tx = Transaction::new_unchecked(&self.conn, TransactionBehavior::Immediate)?;
        let (expires_at, existing_grant): (i64, bool) = tx
            .query_row(
                &format!(
                    "SELECT a.expires_at, g.generation IS NOT NULL FROM {table} AS a
                     LEFT JOIN {grants} AS g
                       ON g.workspace = a.workspace AND g.artifact_id = a.artifact_id AND g.reader = ?4
                     WHERE a.workspace = ?1 AND a.artifact_id = ?2 AND a.owner = ?3
                       AND a.bytes IS NOT NULL AND a.expires_at > ?5"
                ),
                params![owner.workspace, id, owner.owner, reader.owner, window.start],
                |row| Ok((row.get(0)?, row.get(1)?)),
            )
            .optional()?
            .ok_or(StoreError::Unavailable)?;
        if !existing_grant {
            let grant_rows: i64 = tx.query_row(
                "SELECT (SELECT COUNT(*) FROM history_read_grants WHERE workspace = ?1)
                      + (SELECT COUNT(*) FROM trace_read_grants WHERE workspace = ?1)
                      + (SELECT COUNT(*) FROM diff_read_grants WHERE workspace = ?1)
                      + (SELECT COUNT(*) FROM derived_read_grants WHERE workspace = ?1)",
                [&owner.workspace],
                |row| row.get(0),
            )?;
            if grant_rows >= i64::from(self.limits.grant_rows_per_workspace) {
                return Err(StoreError::QuotaExceeded);
            }
        }
        tx.execute(
            &format!(
                "INSERT INTO {grants} (workspace, artifact_id, reader, generation, expires_at)
                 VALUES (?1, ?2, ?3, 1, ?4)
                 ON CONFLICT (workspace, artifact_id, reader) DO UPDATE SET
                    generation = {grants}.generation + 1, expires_at = excluded.expires_at"
            ),
            params![
                owner.workspace,
                id,
                reader.owner,
                expires_at.min(window.end),
            ],
        )?;
        tx.commit()?;
        Ok(())
    }

    /// Revocation is idempotent. Keep the generation so that a later grant
    /// cannot make a previously issued lease valid again.
    pub fn revoke_read(&self, owner: &Scope, reader: &Scope, id: &str) -> Result<()> {
        self.revoke_artifact_read(SourceKind::History.tables(), owner, reader, id)
    }

    pub fn revoke_trace_read(&self, owner: &Scope, reader: &Scope, id: &str) -> Result<()> {
        self.revoke_artifact_read(SourceKind::FailureTrace.tables(), owner, reader, id)
    }

    pub fn revoke_git_diff_read(&self, owner: &Scope, reader: &Scope, id: &str) -> Result<()> {
        self.revoke_artifact_read(SourceKind::GitDiff.tables(), owner, reader, id)
    }

    pub fn revoke_derived_read(
        &self,
        kind: DerivedKind,
        owner: &Scope,
        reader: &Scope,
        id: &str,
    ) -> Result<()> {
        let (table, _, _) = kind.columns();
        self.revoke_artifact_read((table, DERIVED_READ_GRANTS), owner, reader, id)
    }

    fn revoke_artifact_read(
        &self,
        (table, grants): (&'static str, &'static str),
        owner: &Scope,
        reader: &Scope,
        id: &str,
    ) -> Result<()> {
        if owner.workspace != reader.workspace || !valid_id(id) {
            return Err(StoreError::Unavailable);
        }
        self.conn.execute(
            &format!(
                "UPDATE {grants} SET expires_at = NULL
                 WHERE workspace = ?1 AND artifact_id = ?2 AND reader = ?4
                   AND EXISTS (SELECT 1 FROM {table}
                        WHERE workspace = ?1 AND artifact_id = ?2 AND owner = ?3)"
            ),
            params![owner.workspace, id, owner.owner, reader.owner],
        )?;
        Ok(())
    }

    fn read_authorized(
        &self,
        (table, grants): (&'static str, &'static str),
        scope: &Scope,
        id: &str,
        now: i64,
        expected_generation: Option<i64>,
    ) -> Result<(Vec<u8>, i64)> {
        if !valid_id(id) {
            return Err(StoreError::Unavailable);
        }
        let (bytes, stored_digest, generation): (Vec<u8>, Vec<u8>, i64) = self
            .conn
            .query_row(
                &format!(
                    "SELECT a.bytes, a.digest, CASE WHEN a.owner = ?3 THEN 0 ELSE g.generation END
                     FROM {table} AS a
                     LEFT JOIN {grants} AS g
                       ON g.workspace = a.workspace AND g.artifact_id = a.artifact_id AND g.reader = ?3
                     WHERE a.workspace = ?1 AND a.artifact_id = ?2 AND a.expires_at > ?4
                       AND (a.owner = ?3 OR g.expires_at > ?4)
                       AND (?5 IS NULL OR ?5 = CASE WHEN a.owner = ?3 THEN 0 ELSE g.generation END)
                       AND length(a.bytes) BETWEEN 1 AND 1048576 AND length(a.digest) = 32"
                ),
                params![scope.workspace, id, scope.owner, now, expected_generation],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
            )
            .optional()?
            .ok_or(StoreError::Unavailable)?;
        let digest: [u8; 32] = Sha256::digest(&bytes).into();
        if digest.as_slice() != stored_digest {
            return Err(StoreError::Unavailable);
        }
        Ok((bytes, generation))
    }

    /// Release expired payload quota in bounded batches. Keep each ID reserved
    /// so a stale reference can never resolve to a different artifact.
    pub fn sweep_expired(&mut self, scope: &Scope, now: i64) -> Result<usize> {
        let tx = self
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let mut released = 0;
        for table in [
            "histories",
            "verdicts",
            "failure_traces",
            "incident_reports",
            "git_diffs",
            "impact_reports",
            "agent_runs",
        ] {
            let remaining = SWEEP_LIMIT
                .saturating_sub(u32::try_from(released).map_err(|_| StoreError::Storage)?);
            if remaining == 0 {
                break;
            }
            released += tx.execute(
                &format!(
                    "UPDATE {table} SET bytes = NULL
                     WHERE rowid IN (
                        SELECT rowid FROM {table}
                        WHERE workspace = ?1 AND owner = ?2 AND expires_at <= ?3 AND bytes IS NOT NULL
                        ORDER BY expires_at, artifact_id LIMIT ?4
                     )"
                ),
                params![scope.workspace, scope.owner, now, remaining],
            )?;
        }
        tx.commit()?;
        Ok(released)
    }
}

fn valid_id(value: &str) -> bool {
    (1..=64).contains(&value.len())
        && value
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
}

#[cfg(test)]
mod tests {
    use super::*;

    const NAIVE: &[u8] = include_bytes!("../../../examples/duplication/art_history.json");
    const FIXED: &[u8] = include_bytes!("../../../examples/duplication/art_history_fixed.json");

    #[test]
    fn interrupted_analysis_leaves_no_result_or_charges() -> Result<()> {
        use std::cell::Cell;

        let mut store = Store::open(Path::new(":memory:"), 8192)?;
        let owner = Scope::new("demo", "ackcident")?;
        let checker = Scope::new("demo", "paradox")?;
        let history = store.publish_history(&owner, NAIVE, 0)?;
        store.grant_read(&owner, &checker, &history, 1, 100)?;
        let lease = store.lease_history(&checker, &history, 2)?;
        let build = "0".repeat(64);
        let polls = Cell::new(0);
        let cancelled = || {
            polls.set(polls.get() + 1);
            polls.get() == 3
        };
        assert!(matches!(
            lease.publish_paradox_verdict(
                "interrupted",
                "run",
                &build,
                Default::default(),
                &|| Ok(3),
                &cancelled,
            ),
            Err(StoreError::Cancelled)
        ));
        let count: u32 = store.conn.query_row(
            "SELECT (SELECT count(*) FROM verdicts) + (SELECT count(*) FROM verdict_timings)
                  + (SELECT count(*) FROM verdict_analyses)",
            [],
            |row| row.get(0),
        )?;
        assert_eq!(count, 0);
        Ok(())
    }

    #[test]
    fn verdicts_match_the_fixture_and_are_unavailable_after_source_revocation() -> Result<()> {
        let dir = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
        let path = dir.path().join("store.db");
        let mut writer = Store::open(&path, 8192)?;
        let reader = Store::open(&path, 8192)?;
        let owner = Scope::new("demo", "ackcident")?;
        let checker = Scope::new("demo", "paradox")?;
        let unrelated = Scope::new("demo", "blackbox")?;
        let history = writer.publish_history(&owner, NAIVE, 0)?;
        writer.grant_read(&owner, &checker, &history, 1, 100)?;
        let lease = reader.lease_history(&checker, &history, 2)?;
        lease.publish_verdict("art_verdict", "run_par_1", 3)?;
        let expected: serde_json::Value = serde_json::from_slice(include_bytes!(
            "../../../examples/duplication/art_verdict.json"
        ))
        .map_err(|_| StoreError::InvalidArtifact)?;
        let bytes = reader.read_verdict(&checker, "art_verdict", 4)?;
        assert_eq!(
            serde_json::from_slice::<serde_json::Value>(&bytes).ok(),
            Some(expected)
        );
        assert_eq!(
            reader.read_verdict(&unrelated, "art_verdict", 4),
            Err(StoreError::Unavailable)
        );
        assert_eq!(
            lease.publish_verdict("art_history", "other_run", 4),
            Err(StoreError::DuplicateId)
        );

        writer.revoke_read(&owner, &checker, &history)?;
        assert_eq!(
            lease.publish_verdict("art_new", "other_run", 5),
            Err(StoreError::Unavailable)
        );
        assert_eq!(
            reader.read_verdict(&checker, "art_verdict", 5),
            Err(StoreError::Unavailable)
        );
        writer.grant_read(&owner, &checker, &history, 6, 100)?;
        assert_eq!(
            reader.read_verdict(&checker, "art_verdict", 7),
            Err(StoreError::Unavailable)
        );
        let fresh = reader.lease_history(&checker, &history, 7)?;
        fresh.publish_verdict("art_new", "other_run", 8)?;
        assert!(reader.read_verdict(&checker, "art_new", 9).is_ok());
        Ok(())
    }

    #[test]
    fn verdict_envelope_must_match_the_stored_identity_and_lineage() -> Result<()> {
        let dir = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
        let mut store = Store::open(&dir.path().join("store.db"), 8192)?;
        let owner = Scope::new("demo", "ackcident")?;
        let checker = Scope::new("demo", "paradox")?;
        let history = store.publish_history(&owner, NAIVE, 0)?;
        store.grant_read(&owner, &checker, &history, 1, 100)?;
        store
            .lease_history(&checker, &history, 2)?
            .publish_verdict("verdict", "run", 3)?;
        let original: serde_json::Value =
            serde_json::from_slice(&store.read_verdict(&checker, "verdict", 4)?)
                .map_err(|_| StoreError::Storage)?;

        for (field, value) in [
            ("artifact_id", serde_json::json!("different_verdict")),
            ("input_ids", serde_json::json!(["different_history"])),
            ("payload", serde_json::json!(null)),
        ] {
            let mut edited = original.clone();
            edited[field] = value;
            let bytes = serde_json::to_vec(&edited).map_err(|_| StoreError::Storage)?;
            let digest = Sha256::digest(&bytes);
            store.conn.execute(
                "UPDATE verdicts SET bytes = ?1, digest = ?2 WHERE artifact_id = 'verdict'",
                params![bytes, digest.as_slice()],
            )?;
            assert_eq!(
                store.read_verdict(&checker, "verdict", 4).err(),
                Some(StoreError::Unavailable),
                "edited {field}"
            );
        }
        Ok(())
    }

    #[test]
    fn verdict_and_history_share_quota_and_expired_verdict_ids_stay_reserved() -> Result<()> {
        let dir = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
        let path = dir.path().join("store.db");
        let mut writer = Store::open(&path, NAIVE.len() as u32)?;
        let reader = Store::open(&path, NAIVE.len() as u32)?;
        let owner = Scope::new("demo", "ackcident")?;
        let checker = Scope::new("demo", "paradox")?;
        let history = writer.publish_history(&owner, NAIVE, 0)?;
        writer.grant_read(&owner, &checker, &history, 1, 100)?;
        assert_eq!(
            reader
                .lease_history(&checker, &history, 2)?
                .publish_verdict("verdict", "run", 3),
            Err(StoreError::QuotaExceeded)
        );
        drop(reader);
        let reader = Store::open(&path, 8192)?;
        reader
            .lease_history(&checker, &history, 2)?
            .publish_verdict("verdict", "run", 3)?;
        assert_eq!(
            writer.sweep_expired(&checker, DERIVED_RETENTION_SECONDS + 3)?,
            1
        );
        let bytes: Option<Vec<u8>> = writer.conn.query_row(
            "SELECT bytes FROM verdicts WHERE workspace = 'demo' AND artifact_id = 'verdict'",
            [],
            |row| row.get(0),
        )?;
        assert_eq!(bytes, None);
        Ok(())
    }

    #[test]
    fn read_grants_are_limited_to_one_artifact_and_principal() -> Result<()> {
        let dir = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
        let owner = Scope::new("demo", "ackcident")?;
        let reader = Scope::new("demo", "paradox")?;
        let other = Scope::new("other", "paradox")?;
        let third_party = Scope::new("demo", "blackbox")?;
        let mut store = Store::open(&dir.path().join("store.db"), 8192)?;
        let id = store.publish_history(&owner, NAIVE, 0)?;
        let fixed = store.publish_history(&owner, FIXED, 0)?;

        assert_eq!(
            store.grant_read(&owner, &other, &id, 1, 9),
            Err(StoreError::Unavailable)
        );
        store.grant_read(&owner, &reader, &id, 1, 9)?;
        assert_eq!(store.read_history(&reader, &id, 8)?, NAIVE);
        assert_eq!(
            store.read_history(&reader, &fixed, 8),
            Err(StoreError::Unavailable)
        );
        assert_eq!(
            store.read_history(&other, &id, 8),
            Err(StoreError::Unavailable)
        );
        assert_eq!(
            store.grant_read(&reader, &third_party, &id, 8, 9),
            Err(StoreError::Unavailable)
        );
        store.revoke_read(&third_party, &reader, &id)?;
        assert_eq!(store.read_history(&reader, &id, 8)?, NAIVE);
        assert_eq!(
            store.read_history(&reader, &id, 9),
            Err(StoreError::Unavailable)
        );
        assert_eq!(store.read_history(&owner, &id, 9)?, NAIVE);
        Ok(())
    }

    #[test]
    fn a_lease_observes_cross_connection_revocation_and_never_revives() -> Result<()> {
        let dir = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
        let owner = Scope::new("demo", "ackcident")?;
        let reader = Scope::new("demo", "paradox")?;
        let path = dir.path().join("store.db");
        let mut writer = Store::open(&path, 8192)?;
        let observer = Store::open(&path, 8192)?;
        let id = writer.publish_history(&owner, NAIVE, 0)?;
        writer.grant_read(&owner, &reader, &id, 1, 100)?;
        let lease = observer.lease_history(&reader, &id, 2)?;
        assert_eq!(lease.read(3)?, NAIVE);
        assert_eq!(lease.read(1), Err(StoreError::Unavailable));
        assert_eq!(lease.read(32), Err(StoreError::Unavailable));
        writer.revoke_read(&owner, &reader, &id)?;
        assert_eq!(lease.read(4), Err(StoreError::Unavailable));
        assert_eq!(
            observer.read_history(&reader, &id, 4),
            Err(StoreError::Unavailable)
        );
        writer.grant_read(&owner, &reader, &id, 5, 100)?;
        assert_eq!(lease.read(6), Err(StoreError::Unavailable));
        assert_eq!(observer.lease_history(&reader, &id, 6)?.read(7)?, NAIVE);
        Ok(())
    }

    #[test]
    fn publication_survives_reopen_and_preserves_exact_bytes() -> Result<()> {
        let dir = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
        let path = dir.path().join("store.db");
        let scope = Scope::new("demo", "ackcident")?;
        let mut store = Store::open(&path, 8192)?;
        assert_eq!(store.publish_history(&scope, NAIVE, 0)?, "art_history");
        drop(store);

        let store = Store::open(&path, 8192)?;
        assert_eq!(store.read_history(&scope, "art_history", 1)?, NAIVE);
        Ok(())
    }

    #[test]
    fn bad_reads_return_the_same_error() -> Result<()> {
        let dir = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
        let scope = Scope::new("demo", "ackcident")?;
        let mut store = Store::open(&dir.path().join("store.db"), 8192)?;
        let id = store.publish_history(&scope, NAIVE, 0)?;
        for (scope, id, now) in [
            (Scope::new("other", "ackcident")?, id.as_str(), 1),
            (Scope::new("demo", "blackbox")?, id.as_str(), 1),
            (Scope::new("demo", "ackcident")?, "missing", 1),
            (Scope::new("demo", "ackcident")?, "../art_history", 1),
            (
                Scope::new("demo", "ackcident")?,
                id.as_str(),
                RETENTION_SECONDS,
            ),
        ] {
            assert_eq!(
                store.read_history(&scope, id, now),
                Err(StoreError::Unavailable)
            );
        }
        store
            .conn
            .execute("UPDATE histories SET bytes = ?1", [FIXED])?;
        assert_eq!(
            store.read_history(&scope, &id, 1),
            Err(StoreError::Unavailable)
        );
        Ok(())
    }

    #[test]
    fn invalid_publication_never_consumes_quota() -> Result<()> {
        let dir = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
        let scope = Scope::new("demo", "ackcident")?;
        let quota = u32::try_from(NAIVE.len()).map_err(|_| StoreError::Storage)?;
        let mut store = Store::open(&dir.path().join("store.db"), quota)?;
        let wrong_producer = std::str::from_utf8(NAIVE)
            .map_err(|_| StoreError::InvalidArtifact)?
            .replace("ackcident", "blackbox");
        assert_eq!(
            store.publish_history(&scope, wrong_producer.as_bytes(), 0),
            Err(StoreError::InvalidArtifact)
        );
        let id = store.publish_history(&scope, NAIVE, 0)?;
        assert_eq!(
            store.publish_history(&scope, NAIVE, 0),
            Err(StoreError::DuplicateId)
        );
        assert_eq!(
            store.publish_history(&scope, FIXED, 0),
            Err(StoreError::QuotaExceeded)
        );
        assert_eq!(store.read_history(&scope, &id, 1)?, NAIVE);
        Ok(())
    }

    #[test]
    fn uncommitted_history_is_invisible_and_rollback_releases_quota() -> Result<()> {
        let dir = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
        let scope = Scope::new("demo", "ackcident")?;
        let quota = u32::try_from(NAIVE.len()).map_err(|_| StoreError::Storage)?;
        let path = dir.path().join("store.db");
        let mut writer = Store::open(&path, quota)?;
        let reader = Store::open(&path, quota)?;

        let tx = writer
            .conn
            .transaction_with_behavior(TransactionBehavior::Immediate)?;
        let digest: [u8; 32] = Sha256::digest(NAIVE).into();
        tx.execute(
            "INSERT INTO histories VALUES ('demo', 'art_history', 'ackcident', 100, ?1, ?2)",
            params![digest.as_slice(), NAIVE],
        )?;
        assert_eq!(
            reader.read_history(&scope, "art_history", 1),
            Err(StoreError::Unavailable)
        );
        drop(tx);
        assert_eq!(
            reader.read_history(&scope, "art_history", 1),
            Err(StoreError::Unavailable)
        );
        writer.publish_history(&scope, NAIVE, 0)?;
        assert_eq!(reader.read_history(&scope, "art_history", 1)?, NAIVE);
        Ok(())
    }

    #[test]
    fn interrupted_cleanup_preserves_payloads_and_successful_cleanup_reserves_ids() -> Result<()> {
        let dir = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
        let scope = Scope::new("demo", "ackcident")?;
        let other = Scope::new("other", "ackcident")?;
        let quota = u32::try_from(NAIVE.len() + FIXED.len()).map_err(|_| StoreError::Storage)?;
        let mut store = Store::open(&dir.path().join("store.db"), quota)?;
        store.publish_history(&scope, NAIVE, 0)?;
        store.publish_history(&scope, FIXED, 0)?;
        store.publish_history(&other, NAIVE, 0)?;
        let fresh = std::str::from_utf8(NAIVE)
            .map_err(|_| StoreError::InvalidArtifact)?
            .replace("art_history", "art_new");
        store.conn.execute_batch(
            "CREATE TRIGGER interrupt_sweep BEFORE UPDATE OF bytes ON histories
             WHEN OLD.artifact_id = 'art_history_fixed'
             BEGIN SELECT RAISE(ABORT, 'synthetic interruption'); END;",
        )?;
        assert_eq!(
            store.sweep_expired(&scope, RETENTION_SECONDS),
            Err(StoreError::Storage)
        );
        let retained: u32 = store.conn.query_row(
            "SELECT count(bytes) FROM histories WHERE workspace = 'demo'",
            [],
            |row| row.get(0),
        )?;
        assert_eq!(retained, 2);
        assert_eq!(
            store.publish_history(&scope, fresh.as_bytes(), RETENTION_SECONDS),
            Err(StoreError::QuotaExceeded)
        );

        store.conn.execute_batch("DROP TRIGGER interrupt_sweep;")?;
        assert_eq!(store.sweep_expired(&scope, RETENTION_SECONDS)?, 2);
        assert_eq!(store.sweep_expired(&scope, RETENTION_SECONDS)?, 0);
        assert_eq!(
            store.publish_history(&scope, NAIVE, RETENTION_SECONDS),
            Err(StoreError::DuplicateId)
        );
        assert_eq!(
            store.publish_history(&scope, fresh.as_bytes(), RETENTION_SECONDS)?,
            "art_new"
        );
        assert_eq!(store.read_history(&other, "art_history", 1)?, NAIVE);
        Ok(())
    }
}
