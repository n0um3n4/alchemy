use alchemy_artifact_store_probe::{DerivedKind, Scope, Store, StoreError};
use rusqlite::Connection;

const TRACE: &[u8] = include_bytes!("../../../examples/duplication/art_source.json");
const REPORT: &[u8] = include_bytes!("../../../examples/duplication/art_report.json");
const FIXED_TRACE: &[u8] = include_bytes!("../../../examples/duplication/art_source_fixed.json");
const FIXED_REPORT: &[u8] = include_bytes!("../../../examples/duplication/art_report_fixed.json");
const DAY: i64 = 24 * 60 * 60;

#[test]
fn a_report_grant_delivers_one_report_while_the_producers_source_grant_is_live()
-> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("evidence.sqlite");
    let mut writer = Store::open(&path, 8192)?;
    let recorder = Scope::new("demo", "ackcident")?;
    let investigator = Scope::new("demo", "blackbox")?;
    let synapse = Scope::new("demo", "synapse")?;
    let other = Scope::new("other", "synapse")?;
    let kind = DerivedKind::IncidentReport;
    let trace = writer.publish_trace(&recorder, TRACE, 0)?;
    writer.grant_trace_read(&recorder, &investigator, &trace, 1, DAY)?;
    let report = writer
        .lease_trace(&investigator, &trace, 2)?
        .publish_incident_report(REPORT, 2)?;
    let reader = Store::open(&path, 8192)?;
    assert_eq!(
        reader.read_incident_report(&synapse, &report, 3),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        writer.grant_derived_read(kind, &recorder, &synapse, &report, 3, 8),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        writer.grant_derived_read(kind, &investigator, &other, &report, 3, 8),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        writer.grant_derived_read(
            DerivedKind::ImpactReport,
            &investigator,
            &synapse,
            &report,
            3,
            8
        ),
        Err(StoreError::Unavailable)
    );
    writer.grant_derived_read(kind, &investigator, &synapse, &report, 3, 8)?;
    assert_eq!(reader.read_incident_report(&synapse, &report, 3)?, REPORT);
    assert_eq!(
        reader.read_incident_report(&other, &report, 3),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        reader.read_trace(&synapse, &trace, 3),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        reader.read_incident_report(&synapse, &report, 8),
        Err(StoreError::Unavailable)
    );

    writer.grant_derived_read(kind, &investigator, &synapse, &report, 8, DAY)?;
    writer.revoke_derived_read(kind, &recorder, &synapse, &report)?;
    assert_eq!(reader.read_incident_report(&synapse, &report, 9)?, REPORT);
    writer.revoke_derived_read(kind, &investigator, &synapse, &report)?;
    assert_eq!(
        reader.read_incident_report(&synapse, &report, 9),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        reader.read_incident_report(&investigator, &report, 9)?,
        REPORT
    );

    writer.grant_derived_read(kind, &investigator, &synapse, &report, 9, DAY)?;
    writer.revoke_trace_read(&recorder, &investigator, &trace)?;
    writer.grant_trace_read(&recorder, &investigator, &trace, 10, DAY)?;
    assert_eq!(
        reader.read_incident_report(&synapse, &report, 10),
        Err(StoreError::Unavailable)
    );
    Ok(())
}

#[test]
fn the_report_and_trace_grant_are_rechecked_after_reopen() -> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("evidence.sqlite");
    let mut writer = Store::open(&path, 8192)?;
    let recorder = Scope::new("demo", "ackcident")?;
    let investigator = Scope::new("demo", "blackbox")?;
    let checker = Scope::new("demo", "paradox")?;
    let other = Scope::new("other", "blackbox")?;
    let trace = writer.publish_trace(&recorder, TRACE, 0)?;
    let corrected_trace = writer.publish_trace(&recorder, FIXED_TRACE, 0)?;
    writer.grant_trace_read(&recorder, &investigator, &trace, 1, DAY * 2)?;
    writer.grant_trace_read(&recorder, &investigator, &corrected_trace, 1, DAY * 2)?;
    writer.grant_trace_read(&recorder, &checker, &trace, 1, DAY * 2)?;

    let lease = writer.lease_trace(&investigator, &trace, 2)?;
    assert_eq!(
        lease.publish_incident_report(FIXED_REPORT, 2),
        Err(StoreError::InvalidArtifact)
    );
    assert_eq!(
        writer
            .lease_trace(&checker, &trace, 2)?
            .publish_incident_report(REPORT, 2),
        Err(StoreError::InvalidArtifact)
    );
    let report = lease.publish_incident_report(REPORT, 2)?;
    let corrected = writer
        .lease_trace(&investigator, &corrected_trace, 2)?
        .publish_incident_report(FIXED_REPORT, 2)?;

    let reader = Store::open(&path, 8192)?;
    assert_eq!(
        reader.read_incident_report(&investigator, &report, 3)?,
        REPORT
    );
    assert_eq!(
        reader.read_incident_report(&investigator, &corrected, 3)?,
        FIXED_REPORT
    );
    assert_eq!(
        reader.read_incident_report(&other, &report, 3),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        reader.read_incident_report(&recorder, &report, 3),
        Err(StoreError::Unavailable)
    );

    writer.revoke_trace_read(&recorder, &investigator, &trace)?;
    assert_eq!(
        lease.publish_incident_report(REPORT, 4),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        reader.read_incident_report(&investigator, &report, 4),
        Err(StoreError::Unavailable)
    );
    writer.grant_trace_read(&recorder, &investigator, &trace, 5, DAY * 2)?;
    assert_eq!(
        reader.read_incident_report(&investigator, &report, 6),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        reader.read_incident_report(&investigator, &corrected, 6)?,
        FIXED_REPORT
    );
    assert_eq!(
        reader.read_incident_report(&investigator, &corrected, DAY),
        Err(StoreError::Unavailable)
    );
    Ok(())
}

#[test]
fn invalid_evidence_and_a_failed_insert_leave_quota_for_the_valid_report() -> Result<(), StoreError>
{
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("evidence.sqlite");
    let quota = u32::try_from(TRACE.len() + REPORT.len()).map_err(|_| StoreError::Storage)?;
    let mut store = Store::open(&path, quota)?;
    let recorder = Scope::new("demo", "ackcident")?;
    let investigator = Scope::new("demo", "blackbox")?;
    let trace = store.publish_trace(&recorder, TRACE, 0)?;
    store.grant_trace_read(&recorder, &investigator, &trace, 1, 60)?;
    let lease = store.lease_trace(&investigator, &trace, 2)?;

    let mut forged: serde_json::Value =
        serde_json::from_slice(REPORT).map_err(|_| StoreError::Storage)?;
    forged["payload"]["findings"][0]["evidence"][1]["seq"] = 2.into();
    let forged = serde_json::to_vec(&forged).map_err(|_| StoreError::Storage)?;
    assert_eq!(
        lease.publish_incident_report(&forged, 2),
        Err(StoreError::InvalidArtifact)
    );

    let synthetic_db = Connection::open(&path)?;
    synthetic_db.execute_batch(
        "CREATE TRIGGER interrupt_report BEFORE INSERT ON incident_reports
         BEGIN SELECT RAISE(ABORT, 'synthetic interrupted write'); END;",
    )?;
    assert_eq!(
        lease.publish_incident_report(REPORT, 2),
        Err(StoreError::Storage)
    );
    assert_eq!(
        store.read_incident_report(&investigator, "art_report", 2),
        Err(StoreError::Unavailable)
    );
    synthetic_db.execute_batch("DROP TRIGGER interrupt_report;")?;
    let report = lease.publish_incident_report(REPORT, 2)?;
    assert_eq!(
        lease.publish_incident_report(REPORT, 3),
        Err(StoreError::DuplicateId)
    );
    let another = std::str::from_utf8(REPORT)
        .map_err(|_| StoreError::Storage)?
        .replace("art_report", "art_retry1");
    assert_eq!(
        lease.publish_incident_report(another.as_bytes(), 3),
        Err(StoreError::QuotaExceeded)
    );

    synthetic_db.execute("UPDATE incident_reports SET digest = zeroblob(32)", [])?;
    for id in [report.as_str(), "absent"] {
        assert_eq!(
            store.read_incident_report(&investigator, id, 3),
            Err(StoreError::Unavailable)
        );
    }
    assert_eq!(store.sweep_expired(&recorder, DAY)?, 1);
    assert_eq!(store.sweep_expired(&investigator, DAY)?, 0);
    assert_eq!(store.sweep_expired(&investigator, 7 * DAY + 2)?, 1);
    let same_id = std::str::from_utf8(TRACE)
        .map_err(|_| StoreError::Storage)?
        .replace("art_source", &report);
    assert_eq!(
        store.publish_trace(&recorder, same_id.as_bytes(), 7 * DAY + 2),
        Err(StoreError::DuplicateId)
    );
    Ok(())
}
