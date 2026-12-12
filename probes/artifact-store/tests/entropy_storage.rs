use alchemy_artifact_store_probe::{RegisteredDelta, Scope, Store, StoreError};

const DIFF: &[u8] = include_bytes!("../../../examples/duplication/diff-1.json");
const HISTORY: &[u8] = include_bytes!("../../../examples/duplication/art_history.json");
const DAY: i64 = 24 * 60 * 60;
const DELTA: RegisteredDelta<'static> = RegisteredDelta {
    workspace: "inventory",
    base: "fixture-base",
    head: "fixture-head",
    files: &["lib/inventory/store.ex"],
};

#[test]
fn registered_diffs_require_the_importer_scope_and_a_current_grant() -> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("store.sqlite");
    let mut writer = Store::open(&path, 8192)?;
    let importer = Scope::new("inventory", "importer")?;
    let entropy = Scope::new("inventory", "entropy")?;
    let other_importer = Scope::new("other", "importer")?;
    let other_entropy = Scope::new("other", "entropy")?;
    let different_delta = RegisteredDelta {
        files: &["lib/inventory/worker.ex"],
        ..DELTA
    };
    assert_eq!(
        writer.publish_git_diff(&importer, DIFF, &different_delta, 0),
        Err(StoreError::InvalidArtifact)
    );
    assert_eq!(
        writer.publish_git_diff(&entropy, DIFF, &DELTA, 0),
        Err(StoreError::InvalidArtifact)
    );
    assert_eq!(
        writer.publish_git_diff(&other_importer, DIFF, &DELTA, 0),
        Err(StoreError::Unavailable)
    );
    let id = writer.publish_git_diff(&importer, DIFF, &DELTA, 0)?;
    let reader = Store::open(&path, 8192)?;
    assert_eq!(reader.read_git_diff(&importer, &id, 1)?, DIFF);
    for scope in [&entropy, &other_importer, &other_entropy] {
        assert_eq!(
            reader.read_git_diff(scope, &id, 1),
            Err(StoreError::Unavailable)
        );
    }
    assert_eq!(
        writer.grant_git_diff_read(&importer, &other_entropy, &id, 1, DAY),
        Err(StoreError::Unavailable)
    );
    writer.grant_git_diff_read(&importer, &entropy, &id, 1, DAY)?;
    let lease = reader.lease_git_diff(&entropy, &id, 2)?;
    assert_eq!(lease.read(2)?, DIFF);
    assert_eq!(lease.read(32), Err(StoreError::Unavailable));
    writer.revoke_git_diff_read(&importer, &entropy, &id)?;
    writer.grant_git_diff_read(&importer, &entropy, &id, 3, DAY)?;
    assert_eq!(lease.read(4), Err(StoreError::Unavailable));
    assert_eq!(reader.lease_git_diff(&entropy, &id, 4)?.read(4)?, DIFF);
    assert_eq!(
        reader.read_git_diff(&entropy, &id, DAY),
        Err(StoreError::Unavailable)
    );
    Ok(())
}

#[test]
fn diffs_share_existing_payload_quota_and_reserved_ids() -> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let quota = u32::try_from(DIFF.len() + HISTORY.len() - 1).map_err(|_| StoreError::Storage)?;
    let mut store = Store::open(&scratch.path().join("store.sqlite"), quota)?;
    let importer = Scope::new("inventory", "importer")?;
    let recorder = Scope::new("inventory", "ackcident")?;
    let id = store.publish_git_diff(&importer, DIFF, &DELTA, 0)?;
    let same_id = std::str::from_utf8(HISTORY)
        .map_err(|_| StoreError::Storage)?
        .replace("art_history", &id);
    assert_eq!(
        store.publish_history(&recorder, same_id.as_bytes(), 1),
        Err(StoreError::DuplicateId)
    );
    assert_eq!(
        store.publish_history(&recorder, HISTORY, 1),
        Err(StoreError::QuotaExceeded)
    );
    assert_eq!(store.sweep_expired(&recorder, DAY)?, 0);
    assert_eq!(store.sweep_expired(&importer, DAY)?, 1);
    store.publish_history(&recorder, HISTORY, DAY)?;
    assert_eq!(
        store.publish_history(&recorder, same_id.as_bytes(), DAY),
        Err(StoreError::DuplicateId)
    );
    Ok(())
}
