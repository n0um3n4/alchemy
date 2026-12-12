use alchemy_artifact_store_probe::{Scope, Store, StoreError};
use rusqlite::Connection;

const HISTORY: &[u8] = include_bytes!("../../../examples/duplication/art_history.json");
const TRACE: &[u8] = include_bytes!("../../../examples/duplication/art_source.json");
const DAY: i64 = 24 * 60 * 60;

#[test]
fn trace_leases_recheck_workspace_principal_and_grant_across_connections() -> Result<(), StoreError>
{
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("evidence.sqlite");
    let mut writer = Store::open(&path, 8192)?;
    let recorder = Scope::new("demo", "ackcident")?;
    let investigator = Scope::new("demo", "blackbox")?;
    let other = Scope::new("other", "blackbox")?;
    let checker = Scope::new("demo", "paradox")?;

    assert_eq!(
        writer.publish_trace(&investigator, TRACE, 0),
        Err(StoreError::InvalidArtifact)
    );
    assert_eq!(
        writer.publish_history(&recorder, TRACE, 0),
        Err(StoreError::InvalidArtifact)
    );
    let id = writer.publish_trace(&recorder, TRACE, 0)?;
    let reader = Store::open(&path, 8192)?;
    assert_eq!(reader.read_trace(&recorder, &id, 1)?, TRACE);
    assert_eq!(
        reader.read_trace(&investigator, &id, 1),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        writer.grant_read(&recorder, &investigator, &id, 1, 45),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        writer.grant_trace_read(&recorder, &other, &id, 1, 45),
        Err(StoreError::Unavailable)
    );

    writer.grant_trace_read(&recorder, &investigator, &id, 1, 45)?;
    let lease = reader.lease_trace(&investigator, &id, 2)?;
    assert_eq!(lease.read(3)?, TRACE);
    assert_eq!(
        reader.read_history(&investigator, &id, 3),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        reader.read_trace(&other, &id, 3),
        Err(StoreError::Unavailable)
    );
    writer.grant_trace_read(&recorder, &checker, &id, 2, 45)?;
    assert_eq!(
        reader
            .lease_trace(&checker, &id, 3)?
            .publish_verdict("verdict", "run_1", 3),
        Err(StoreError::InvalidArtifact)
    );
    writer.revoke_trace_read(&recorder, &investigator, &id)?;
    writer.grant_trace_read(&recorder, &investigator, &id, 4, 45)?;
    assert_eq!(lease.read(5), Err(StoreError::Unavailable));
    let renewed = reader.lease_trace(&investigator, &id, 5)?;
    assert_eq!(renewed.read(6)?, TRACE);
    assert_eq!(renewed.read(35), Err(StoreError::Unavailable));
    assert_eq!(
        reader.read_trace(&investigator, &id, 45),
        Err(StoreError::Unavailable)
    );
    Ok(())
}

#[test]
fn traces_share_history_quota_and_keep_their_ids_after_sweep() -> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("evidence.sqlite");
    let quota = u32::try_from(HISTORY.len() + TRACE.len()).map_err(|_| StoreError::Storage)?;
    let mut store = Store::open(&path, quota)?;
    let recorder = Scope::new("demo", "ackcident")?;
    let other = Scope::new("other", "ackcident")?;
    let trace = std::str::from_utf8(TRACE).map_err(|_| StoreError::Storage)?;
    let reused = trace.replace("art_source", "art_history");
    let fresh = trace.replace("art_source", "art_retry1");

    store.publish_history(&recorder, HISTORY, 1)?;
    assert_eq!(
        store.publish_trace(&recorder, reused.as_bytes(), 1),
        Err(StoreError::DuplicateId)
    );
    let id = store.publish_trace(&recorder, TRACE, 1)?;
    store.publish_trace(&other, TRACE, 1)?;
    assert_eq!(
        store.publish_trace(&recorder, fresh.as_bytes(), 2),
        Err(StoreError::QuotaExceeded)
    );
    assert_eq!(
        store.read_trace(&recorder, &id, DAY + 1),
        Err(StoreError::Unavailable)
    );
    assert_eq!(store.sweep_expired(&recorder, DAY + 1)?, 2);
    assert_eq!(store.sweep_expired(&recorder, DAY + 1)?, 0);
    assert_eq!(store.sweep_expired(&other, DAY + 1)?, 1);
    assert_eq!(
        store.publish_trace(&recorder, TRACE, DAY + 1),
        Err(StoreError::DuplicateId)
    );
    assert_eq!(
        store.publish_trace(&recorder, fresh.as_bytes(), DAY + 1)?,
        "art_retry1"
    );
    Ok(())
}

#[test]
fn an_edited_trace_digest_returns_the_same_error_as_an_absent_trace() -> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("evidence.sqlite");
    let mut store = Store::open(&path, 8192)?;
    let recorder = Scope::new("demo", "ackcident")?;
    let id = store.publish_trace(&recorder, TRACE, 0)?;
    Connection::open(&path)?.execute("UPDATE failure_traces SET digest = zeroblob(32)", [])?;
    for reference in [&id[..], "absent", "../fixture.json"] {
        assert_eq!(
            store.read_trace(&recorder, reference, 1),
            Err(StoreError::Unavailable)
        );
        assert!(matches!(
            store.lease_trace(&recorder, reference, 1),
            Err(StoreError::Unavailable)
        ));
    }
    Ok(())
}
