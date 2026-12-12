use alchemy_artifact_store_probe::{DerivedKind, Scope, Store, StoreError};
use rusqlite::Connection;

const WORKSPACE: &str = "inventory";
const REVISION: &str = "blackbox-v1";
const DAY: i64 = 24 * 60 * 60;
const TRACE: &[u8] = include_bytes!("../../../examples/duplication/art_source.json");
const REPORT: &[u8] = include_bytes!("../../../examples/duplication/art_report.json");
const RUN: &[u8] = include_bytes!("../../../examples/duplication/art_agent.json");
const FIXED_TRACE: &[u8] = include_bytes!("../../../examples/duplication/art_source_fixed.json");
const FIXED_REPORT: &[u8] = include_bytes!("../../../examples/duplication/art_report_fixed.json");
const FIXED_RUN: &[u8] = include_bytes!("../../../examples/duplication/art_agent_fixed.json");

fn publish_incident(
    store: &mut Store,
    trace: &[u8],
    report: &[u8],
) -> Result<(String, String), StoreError> {
    let recorder = Scope::new(WORKSPACE, "ackcident")?;
    let blackbox = Scope::new(WORKSPACE, "blackbox")?;
    let trace_id = store.publish_trace(&recorder, trace, 0)?;
    store.grant_trace_read(&recorder, &blackbox, &trace_id, 1, DAY)?;
    let report_id = store
        .lease_trace(&blackbox, &trace_id, 2)?
        .publish_incident_report(report, 2)?;
    Ok((trace_id, report_id))
}

#[test]
fn a_run_lease_requires_both_grants_and_a_report_about_the_leased_trace() -> Result<(), StoreError>
{
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let mut store = Store::open(&scratch.path().join("evidence.sqlite"), 8192)?;
    let recorder = Scope::new(WORKSPACE, "ackcident")?;
    let blackbox = Scope::new(WORKSPACE, "blackbox")?;
    let synapse = Scope::new(WORKSPACE, "synapse")?;
    let other_workspace = Scope::new("other", "synapse")?;
    let (trace, report) = publish_incident(&mut store, TRACE, REPORT)?;
    let (fixed_trace, fixed_report) = publish_incident(&mut store, FIXED_TRACE, FIXED_REPORT)?;
    store.grant_derived_read(
        DerivedKind::IncidentReport,
        &blackbox,
        &synapse,
        &report,
        2,
        DAY,
    )?;
    assert_eq!(
        store
            .lease_investigation(&synapse, &trace, &report, REVISION, 3)
            .err(),
        Some(StoreError::Unavailable)
    );
    store.grant_trace_read(&recorder, &synapse, &trace, 3, DAY)?;
    store.grant_trace_read(&recorder, &synapse, &fixed_trace, 3, DAY)?;
    assert_eq!(
        store
            .lease_investigation(&synapse, &fixed_trace, &fixed_report, REVISION, 3)
            .err(),
        Some(StoreError::Unavailable)
    );
    store.grant_derived_read(
        DerivedKind::IncidentReport,
        &blackbox,
        &synapse,
        &fixed_report,
        3,
        DAY,
    )?;
    for (scope, source, output, revision) in [
        (&synapse, &trace, &fixed_report, REVISION),
        (&other_workspace, &trace, &report, REVISION),
        (&blackbox, &trace, &report, REVISION),
        (&synapse, &trace, &report, "invalid revision"),
    ] {
        assert_eq!(
            store
                .lease_investigation(scope, source, output, revision, 3)
                .err(),
            Some(StoreError::Unavailable)
        );
    }

    let lease = store.lease_investigation(&synapse, &trace, &report, REVISION, 3)?;
    assert_eq!(
        lease.publish_run(FIXED_RUN, 3),
        Err(StoreError::InvalidArtifact)
    );
    let run = lease.publish_run(RUN, 3)?;
    let fixed = store.lease_investigation(&synapse, &fixed_trace, &fixed_report, REVISION, 3)?;
    let fixed_run = fixed.publish_run(FIXED_RUN, 4)?;
    assert_eq!(store.read_agent_run(&synapse, &run, 4)?.bytes, RUN);
    assert_eq!(
        store.read_agent_run(&synapse, &fixed_run, 4)?.bytes,
        FIXED_RUN
    );
    assert_eq!(lease.publish_run(RUN, 33), Err(StoreError::Unavailable));
    Ok(())
}

#[test]
fn run_reads_recheck_consumer_access_and_each_original_parent_grant() -> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("evidence.sqlite");
    let mut writer = Store::open(&path, 8192)?;
    let recorder = Scope::new(WORKSPACE, "ackcident")?;
    let blackbox = Scope::new(WORKSPACE, "blackbox")?;
    let synapse = Scope::new(WORKSPACE, "synapse")?;
    let host = Scope::new(WORKSPACE, "host")?;
    let other = Scope::new("other", "host")?;
    let (trace, report) = publish_incident(&mut writer, TRACE, REPORT)?;
    writer.grant_trace_read(&recorder, &synapse, &trace, 2, DAY)?;
    writer.grant_derived_read(
        DerivedKind::IncidentReport,
        &blackbox,
        &synapse,
        &report,
        2,
        DAY,
    )?;
    let reader = Store::open(&path, 8192)?;
    let lease = reader.lease_investigation(&synapse, &trace, &report, REVISION, 3)?;
    let id = lease.publish_run(RUN, 3)?;
    let confirmed = reader.read_agent_run(&synapse, &id, 4)?;
    assert_eq!(confirmed.bytes, RUN);
    assert_eq!(confirmed.adapter_revision, REVISION);
    assert_eq!(
        reader.read_agent_run(&host, &id, 4),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        writer.grant_agent_run_read(&synapse, &other, &id, 4, 6),
        Err(StoreError::Unavailable)
    );
    writer.grant_agent_run_read(&synapse, &host, &id, 4, 6)?;
    assert_eq!(reader.read_agent_run(&host, &id, 5)?, confirmed);
    assert_eq!(
        reader.read_trace(&host, &trace, 5),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        reader.read_incident_report(&host, &report, 5),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        reader.read_agent_run(&host, &id, 6),
        Err(StoreError::Unavailable)
    );
    writer.grant_agent_run_read(&synapse, &host, &id, 6, DAY)?;
    writer.revoke_agent_run_read(&synapse, &host, &id)?;
    assert_eq!(
        reader.read_agent_run(&host, &id, 6),
        Err(StoreError::Unavailable)
    );
    writer.grant_agent_run_read(&synapse, &host, &id, 6, DAY)?;

    writer.revoke_derived_read(DerivedKind::IncidentReport, &blackbox, &synapse, &report)?;
    assert_eq!(
        reader.read_agent_run(&host, &id, 7),
        Err(StoreError::Unavailable)
    );
    writer.grant_derived_read(
        DerivedKind::IncidentReport,
        &blackbox,
        &synapse,
        &report,
        7,
        DAY,
    )?;
    assert_eq!(
        reader.read_agent_run(&synapse, &id, 7),
        Err(StoreError::Unavailable)
    );
    assert_eq!(lease.publish_run(RUN, 7), Err(StoreError::Unavailable));

    let next = std::str::from_utf8(RUN)
        .map_err(|_| StoreError::Storage)?
        .replace("art_agent", "art_retry")
        .replace("run_syn_1", "run_syn_2");
    let current = reader.lease_investigation(&synapse, &trace, &report, REVISION, 7)?;
    let next_id = current.publish_run(next.as_bytes(), 7)?;
    assert_eq!(
        reader.read_agent_run(&synapse, &next_id, 7)?.bytes,
        next.as_bytes()
    );
    writer.revoke_trace_read(&recorder, &synapse, &trace)?;
    assert_eq!(reader.read_incident_report(&synapse, &report, 8)?, REPORT);
    assert_eq!(
        reader.read_agent_run(&synapse, &next_id, 8),
        Err(StoreError::Unavailable)
    );
    writer.grant_trace_read(&recorder, &synapse, &trace, 8, DAY)?;
    assert_eq!(
        current.publish_run(next.as_bytes(), 8),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        reader.read_agent_run(&synapse, &next_id, 8),
        Err(StoreError::Unavailable)
    );

    let third = next
        .replace("art_retry", "art_third")
        .replace("run_syn_2", "run_syn_3");
    let fresh = reader.lease_investigation(&synapse, &trace, &report, REVISION, 8)?;
    let third_id = fresh.publish_run(third.as_bytes(), 8)?;
    writer.revoke_trace_read(&recorder, &blackbox, &trace)?;
    assert_eq!(
        reader.read_agent_run(&synapse, &third_id, 9),
        Err(StoreError::Unavailable)
    );
    Ok(())
}

#[test]
fn interrupted_publication_leaves_room_for_the_same_run_and_preserves_the_id_after_expiry()
-> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("evidence.sqlite");
    let quota =
        u32::try_from(TRACE.len() + REPORT.len() + RUN.len()).map_err(|_| StoreError::Storage)?;
    let mut writer = Store::open(&path, quota)?;
    let recorder = Scope::new(WORKSPACE, "ackcident")?;
    let blackbox = Scope::new(WORKSPACE, "blackbox")?;
    let synapse = Scope::new(WORKSPACE, "synapse")?;
    let (trace, report) = publish_incident(&mut writer, TRACE, REPORT)?;
    writer.grant_trace_read(&recorder, &synapse, &trace, 2, DAY)?;
    writer.grant_derived_read(
        DerivedKind::IncidentReport,
        &blackbox,
        &synapse,
        &report,
        2,
        DAY,
    )?;
    let reader = Store::open(&path, quota)?;
    let lease = reader.lease_investigation(&synapse, &trace, &report, REVISION, 3)?;
    let synthetic_db = Connection::open(&path)?;
    synthetic_db.execute_batch(
        "CREATE TRIGGER interrupt_run BEFORE INSERT ON agent_runs
         BEGIN SELECT RAISE(ABORT, 'synthetic interrupted write'); END;",
    )?;
    assert_eq!(lease.publish_run(RUN, 3), Err(StoreError::Storage));
    assert_eq!(
        writer.read_agent_run(&synapse, "art_agent", 3),
        Err(StoreError::Unavailable)
    );
    synthetic_db.execute_batch("DROP TRIGGER interrupt_run;")?;

    let id = lease.publish_run(RUN, 3)?;
    assert_eq!(writer.read_agent_run(&synapse, &id, 4)?.bytes, RUN);
    assert_eq!(lease.publish_run(RUN, 4), Err(StoreError::DuplicateId));
    let another = std::str::from_utf8(RUN)
        .map_err(|_| StoreError::Storage)?
        .replace("art_agent", "art_retry")
        .replace("run_syn_1", "run_syn_2");
    assert_eq!(
        lease.publish_run(another.as_bytes(), 4),
        Err(StoreError::QuotaExceeded)
    );
    assert_eq!(
        writer.read_agent_run(&synapse, &id, DAY),
        Err(StoreError::Unavailable)
    );
    synthetic_db.execute("UPDATE agent_runs SET digest = zeroblob(32)", [])?;
    assert_eq!(
        writer.read_agent_run(&synapse, &id, 4),
        Err(StoreError::Unavailable)
    );

    assert_eq!(writer.sweep_expired(&synapse, 7 * DAY + 2)?, 0);
    assert_eq!(writer.sweep_expired(&synapse, 7 * DAY + 3)?, 1);
    let reused = std::str::from_utf8(TRACE)
        .map_err(|_| StoreError::Storage)?
        .replace("art_source", &id);
    assert_eq!(
        writer.publish_trace(&recorder, reused.as_bytes(), 7 * DAY + 4),
        Err(StoreError::DuplicateId)
    );
    Ok(())
}
