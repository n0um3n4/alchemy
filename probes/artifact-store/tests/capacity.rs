use alchemy_artifact_store_probe::{DerivedKind, Scope, Store, StoreError, StoreLimits};
use std::{sync::Barrier, thread};

const HISTORY: &[u8] = include_bytes!("../../../examples/duplication/art_history.json");
const TRACE: &[u8] = include_bytes!("../../../examples/duplication/art_source.json");
const REPORT: &[u8] = include_bytes!("../../../examples/duplication/art_report.json");
const DAY: i64 = 24 * 60 * 60;

#[test]
fn each_workspace_reserves_artifact_ids_after_sweeping_and_reopening() -> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("evidence.sqlite");
    let limits = StoreLimits {
        artifact_ids_per_workspace: 2,
        ..StoreLimits::default()
    };
    let mut writer = Store::open_with_limits(&path, 8192, limits)?;
    let recorder = Scope::new("inventory", "ackcident")?;
    let paradox = Scope::new("inventory", "paradox")?;
    let other = Scope::new("other", "ackcident")?;
    let history = writer.publish_history(&recorder, HISTORY, 0)?;
    writer.grant_read(&recorder, &paradox, &history, 1, DAY)?;
    writer
        .lease_history(&paradox, &history, 2)?
        .publish_verdict("verdict", "run", 2)?;
    assert_eq!(
        writer.publish_trace(&recorder, TRACE, 2),
        Err(StoreError::QuotaExceeded)
    );
    assert_eq!(writer.publish_trace(&other, TRACE, 2)?, "art_source");

    assert_eq!(writer.sweep_expired(&recorder, DAY)?, 1);
    assert_eq!(writer.sweep_expired(&paradox, 7 * DAY + 2)?, 1);
    drop(writer);
    let mut reopened = Store::open(&path, 8192)?;
    assert_eq!(
        reopened.publish_history(&recorder, HISTORY, 7 * DAY + 3),
        Err(StoreError::DuplicateId)
    );
    assert_eq!(
        reopened.publish_trace(&recorder, TRACE, 7 * DAY + 3),
        Err(StoreError::QuotaExceeded)
    );

    let higher = StoreLimits {
        artifact_ids_per_workspace: 3,
        ..limits
    };
    let mut raised = Store::open_with_limits(&path, 8192, higher)?;
    let denied = Store::open_with_limits(&path, 8192, limits).err();
    assert_eq!(denied, Some(StoreError::InvalidLimits));
    assert_eq!(
        raised.publish_trace(&recorder, TRACE, 7 * DAY + 3)?,
        "art_source"
    );
    assert_eq!(
        raised.publish_history(&recorder, HISTORY, 7 * DAY + 3),
        Err(StoreError::DuplicateId)
    );
    Ok(())
}

#[test]
fn revoked_grants_keep_their_slots_and_can_be_renewed_at_capacity() -> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("evidence.sqlite");
    let limits = StoreLimits {
        grant_rows_per_workspace: 2,
        ..StoreLimits::default()
    };
    let mut writer = Store::open_with_limits(&path, 8192, limits)?;
    let recorder = Scope::new("inventory", "ackcident")?;
    let blackbox = Scope::new("inventory", "blackbox")?;
    let paradox = Scope::new("inventory", "paradox")?;
    let host = Scope::new("inventory", "host")?;
    let history = writer.publish_history(&recorder, HISTORY, 0)?;
    let trace = writer.publish_trace(&recorder, TRACE, 0)?;
    writer.grant_read(&recorder, &paradox, &history, 1, DAY)?;
    writer.grant_trace_read(&recorder, &blackbox, &trace, 1, DAY)?;
    let report = writer
        .lease_trace(&blackbox, &trace, 2)?
        .publish_incident_report(REPORT, 2)?;

    let observer = Store::open(&path, 8192)?;
    let old = observer.lease_history(&paradox, &history, 2)?;
    let kind = DerivedKind::IncidentReport;
    assert_eq!(
        observer.grant_derived_read(kind, &blackbox, &host, &report, 2, DAY),
        Err(StoreError::QuotaExceeded)
    );
    assert_eq!(
        observer.grant_derived_read(kind, &recorder, &host, &report, 2, DAY),
        Err(StoreError::Unavailable)
    );
    writer.revoke_read(&recorder, &paradox, &history)?;
    assert_eq!(
        observer.grant_derived_read(kind, &blackbox, &host, &report, 2, DAY),
        Err(StoreError::QuotaExceeded)
    );
    writer.grant_read(&recorder, &paradox, &history, 3, DAY)?;
    assert_eq!(old.read(3), Err(StoreError::Unavailable));
    assert_eq!(observer.read_history(&paradox, &history, 3)?, HISTORY);

    let higher = StoreLimits {
        grant_rows_per_workspace: 3,
        ..limits
    };
    drop(Store::open_with_limits(&path, 8192, higher)?);
    let reopened = Store::open(&path, 8192)?;
    reopened.grant_derived_read(kind, &blackbox, &host, &report, 3, DAY)?;
    assert_eq!(reopened.read_incident_report(&host, &report, 3)?, REPORT);
    Ok(())
}

#[test]
fn concurrent_writers_cannot_both_use_the_final_grant_slot() -> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("evidence.sqlite");
    let mut writer = Store::open_with_limits(
        &path,
        8192,
        StoreLimits {
            grant_rows_per_workspace: 1,
            ..StoreLimits::default()
        },
    )?;
    let other_writer = Store::open(&path, 8192)?;
    let owner = Scope::new("inventory", "ackcident")?;
    let paradox = Scope::new("inventory", "paradox")?;
    let blackbox = Scope::new("inventory", "blackbox")?;
    let history = writer.publish_history(&owner, HISTORY, 0)?;
    let trace = writer.publish_trace(&owner, TRACE, 0)?;
    let ready = Barrier::new(2);
    let (first, second) = thread::scope(|scope| {
        let owner = &owner;
        let ready = &ready;
        let first = scope.spawn(move || {
            ready.wait();
            writer.grant_read(owner, &paradox, &history, 1, DAY)
        });
        let second = scope.spawn(move || {
            ready.wait();
            other_writer.grant_trace_read(owner, &blackbox, &trace, 1, DAY)
        });
        (first.join(), second.join())
    });
    let first = first.map_err(|_| StoreError::Storage)?;
    let second = second.map_err(|_| StoreError::Storage)?;
    assert!(matches!(
        (first, second),
        (Ok(()), Err(StoreError::QuotaExceeded)) | (Err(StoreError::QuotaExceeded), Ok(()))
    ));
    Ok(())
}
