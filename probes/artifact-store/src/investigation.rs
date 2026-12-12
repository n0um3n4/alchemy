use super::{
    DERIVED_READ_GRANTS, DerivedKind, ReadLease, Result, Scope, SourceKind, Store, StoreError,
    valid_id,
};
use alchemy_contracts::agent_run_references;
use rusqlite::{OptionalExtension, Transaction, TransactionBehavior, params};

const RUN_TABLES: (&str, &str) = ("agent_runs", DERIVED_READ_GRANTS);

/// A short-lived lease on the exact trace and report used by a Synapse run.
pub struct InvestigationLease<'a> {
    trace: ReadLease<'a>,
    report_id: &'a str,
    report_generation: i64,
    adapter_revision: &'a str,
}

#[derive(Debug, PartialEq, Eq)]
pub struct StoredAgentRun {
    pub bytes: Vec<u8>,
    pub adapter_revision: String,
}

impl InvestigationLease<'_> {
    /// Commit the run bytes and the leased evidence in one transaction.
    pub fn publish_run(&self, bytes: &[u8], now: i64) -> Result<String> {
        let refs = agent_run_references(bytes).map_err(|_| StoreError::InvalidArtifact)?;
        if refs.trace_id != self.trace.id || refs.report_id != self.report_id {
            return Err(StoreError::InvalidArtifact);
        }

        let store = self.trace.store;
        let tx = Transaction::new_unchecked(&store.conn, TransactionBehavior::Immediate)?;
        self.trace.read(now)?;
        store.check_investigation_report(
            &tx,
            self.trace.scope,
            self.trace.id,
            self.report_id,
            now,
            Some(self.report_generation),
        )?;
        let id = refs.artifact_id;
        let (expires_at, digest) = self.trace.prepare_derived_write(&tx, &id, bytes, now)?;
        tx.execute(
            "INSERT INTO agent_runs
             (workspace, artifact_id, owner, expires_at, digest, bytes,
              trace_id, trace_generation, report_id, report_generation, adapter_revision)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7, ?8, ?9, ?10, ?11)",
            params![
                self.trace.scope.workspace,
                id,
                self.trace.scope.owner,
                expires_at,
                digest.as_slice(),
                bytes,
                self.trace.id,
                self.trace.generation,
                self.report_id,
                self.report_generation,
                self.adapter_revision,
            ],
        )?;
        tx.commit()?;
        Ok(id)
    }
}

impl Store {
    /// Bind the trace and its Blackbox report to the host-selected adapter revision.
    pub fn lease_investigation<'a>(
        &'a self,
        scope: &'a Scope,
        trace_id: &'a str,
        report_id: &'a str,
        adapter_revision: &'a str,
        now: i64,
    ) -> Result<InvestigationLease<'a>> {
        if scope.owner != "synapse" || !valid_id(adapter_revision) {
            return Err(StoreError::Unavailable);
        }
        let tx = self.conn.unchecked_transaction()?;
        let trace = self.lease_trace(scope, trace_id, now)?;
        let report_generation =
            self.check_investigation_report(&tx, scope, trace_id, report_id, now, None)?;
        tx.commit()?;
        Ok(InvestigationLease {
            trace,
            report_id,
            report_generation,
            adapter_revision,
        })
    }

    /// Read the run while its producer can still verify both leased parents.
    pub fn read_agent_run(&self, scope: &Scope, id: &str, now: i64) -> Result<StoredAgentRun> {
        let tx = self.conn.unchecked_transaction()?;
        let (bytes, _) = self.read_authorized(RUN_TABLES, scope, id, now, None)?;
        let refs = agent_run_references(&bytes).map_err(|_| StoreError::Unavailable)?;
        if refs.artifact_id != id {
            return Err(StoreError::Unavailable);
        }
        let (trace_generation, report_generation, adapter_revision): (i64, i64, String) = tx
            .query_row(
                "SELECT trace_generation, report_generation, adapter_revision FROM agent_runs
                 WHERE workspace = ?1 AND artifact_id = ?2 AND owner = 'synapse'
                   AND trace_id = ?3 AND report_id = ?4",
                params![scope.workspace, id, refs.trace_id, refs.report_id],
                |row| Ok((row.get(0)?, row.get(1)?, row.get(2)?)),
            )
            .optional()?
            .ok_or(StoreError::Unavailable)?;
        if !valid_id(&adapter_revision) {
            return Err(StoreError::Unavailable);
        }

        let producer = Scope::new(&scope.workspace, "synapse")?;
        self.read_authorized(
            SourceKind::FailureTrace.tables(),
            &producer,
            &refs.trace_id,
            now,
            Some(trace_generation),
        )?;
        self.check_investigation_report(
            &tx,
            &producer,
            &refs.trace_id,
            &refs.report_id,
            now,
            Some(report_generation),
        )?;
        tx.commit()?;
        Ok(StoredAgentRun {
            bytes,
            adapter_revision,
        })
    }

    /// Share the run record with a principal in the same workspace.
    pub fn grant_agent_run_read(
        &self,
        owner: &Scope,
        reader: &Scope,
        id: &str,
        now: i64,
        expires_at: i64,
    ) -> Result<()> {
        self.grant_artifact_read(RUN_TABLES, owner, reader, id, now..expires_at)
    }

    pub fn revoke_agent_run_read(&self, owner: &Scope, reader: &Scope, id: &str) -> Result<()> {
        self.revoke_artifact_read(RUN_TABLES, owner, reader, id)
    }

    fn check_investigation_report(
        &self,
        tx: &Transaction<'_>,
        scope: &Scope,
        trace_id: &str,
        report_id: &str,
        now: i64,
        expected_generation: Option<i64>,
    ) -> Result<i64> {
        let report = self.read_derived_in_snapshot(
            tx,
            DerivedKind::IncidentReport,
            scope,
            report_id,
            now,
            expected_generation,
        )?;
        if report.source_id != trace_id {
            return Err(StoreError::Unavailable);
        }
        Ok(report.reader_generation)
    }
}
