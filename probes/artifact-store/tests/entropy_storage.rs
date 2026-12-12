use alchemy_artifact_store_probe::{RegisteredDelta, ScenarioMap, Scope, Store, StoreError};
use rusqlite::Connection;
use serde_json::{Value, json};

const DIFF: &[u8] = include_bytes!("../../../examples/duplication/diff-1.json");
const REPORT: &[u8] = include_bytes!("../../../examples/duplication/art_impact.json");
const HISTORY: &[u8] = include_bytes!("../../../examples/duplication/art_history.json");
const DAY: i64 = 24 * 60 * 60;
const DELTA: RegisteredDelta<'static> = RegisteredDelta {
    workspace: "inventory",
    base: "fixture-base",
    head: "fixture-head",
    files: &["lib/inventory/store.ex"],
};
const MAP: ScenarioMap<'static> = ScenarioMap {
    workspace: "inventory",
    diff_id: "diff-1",
    revision: "inventory-v1",
    scenarios: &["worker_crash_after_commit"],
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

#[test]
fn impact_reports_require_the_leased_diff_and_a_map_for_every_suggestion() -> Result<(), StoreError>
{
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let mut store = Store::open(&scratch.path().join("store.sqlite"), 8192)?;
    let importer = Scope::new("inventory", "importer")?;
    let entropy = Scope::new("inventory", "entropy")?;
    let other = Scope::new("inventory", "blackbox")?;
    let diff = store.publish_git_diff(&importer, DIFF, &DELTA, 0)?;
    store.grant_git_diff_read(&importer, &entropy, &diff, 1, DAY)?;
    store.grant_git_diff_read(&importer, &other, &diff, 1, DAY)?;
    let lease = store.lease_git_diff(&entropy, &diff, 2)?;
    assert_eq!(
        store
            .lease_git_diff(&other, &diff, 2)?
            .publish_impact_report(REPORT, Some(&MAP), 2),
        Err(StoreError::InvalidArtifact)
    );
    assert_eq!(
        lease.publish_impact_report(REPORT, None, 2),
        Err(StoreError::InvalidArtifact)
    );
    let other_workspace = ScenarioMap {
        workspace: "other",
        ..MAP
    };
    let other_diff = ScenarioMap {
        diff_id: "diff-2",
        ..MAP
    };
    for map in [&other_workspace, &other_diff] {
        assert_eq!(
            lease.publish_impact_report(REPORT, Some(map), 2),
            Err(StoreError::Unavailable)
        );
    }
    let wrong_scenario = ScenarioMap {
        scenarios: &["unrelated"],
        ..MAP
    };
    let invalid_revision = ScenarioMap {
        revision: "invalid revision",
        ..MAP
    };
    for map in [&wrong_scenario, &invalid_revision] {
        assert_eq!(
            lease.publish_impact_report(REPORT, Some(map), 2),
            Err(StoreError::InvalidArtifact)
        );
    }

    let mut report: Value = serde_json::from_slice(REPORT).map_err(|_| StoreError::Storage)?;
    report["input_ids"][0] = json!("diff-2");
    assert_eq!(
        lease.publish_impact_report(
            &serde_json::to_vec(&report).map_err(|_| StoreError::Storage)?,
            Some(&MAP),
            2
        ),
        Err(StoreError::InvalidArtifact)
    );
    report["input_ids"][0] = json!(diff);
    report["payload"]["suggested_scenarios"] = json!([]);
    let bytes = serde_json::to_vec(&report).map_err(|_| StoreError::Storage)?;
    let id = lease.publish_impact_report(&bytes, None, 2)?;
    let record = store.read_impact_report(&entropy, &id, 2)?;
    assert_eq!(record.bytes, bytes);
    assert_eq!(record.scenario_map_revision, None);
    Ok(())
}

#[test]
fn impact_report_keeps_its_exact_bytes_and_map_under_the_original_diff_grant()
-> Result<(), StoreError> {
    let scratch = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
    let path = scratch.path().join("store.sqlite");
    let quota = u32::try_from(DIFF.len() + REPORT.len()).map_err(|_| StoreError::Storage)?;
    let mut writer = Store::open(&path, quota)?;
    let importer = Scope::new("inventory", "importer")?;
    let entropy = Scope::new("inventory", "entropy")?;
    let diff = writer.publish_git_diff(&importer, DIFF, &DELTA, 0)?;
    writer.grant_git_diff_read(&importer, &entropy, &diff, 1, 60)?;
    let lease = writer.lease_git_diff(&entropy, &diff, 2)?;
    let test_db = Connection::open(&path)?;
    test_db.execute_batch(
        "CREATE TRIGGER interrupt_impact BEFORE INSERT ON impact_reports
         BEGIN SELECT RAISE(ABORT, 'synthetic interrupted write'); END;",
    )?;
    assert_eq!(
        lease.publish_impact_report(REPORT, Some(&MAP), 2),
        Err(StoreError::Storage)
    );
    let reader = Store::open(&path, quota)?;
    assert_eq!(
        reader.read_impact_report(&entropy, "art_impact", 2),
        Err(StoreError::Unavailable)
    );
    test_db.execute_batch("DROP TRIGGER interrupt_impact;")?;

    let id = lease.publish_impact_report(REPORT, Some(&MAP), 2)?;
    let record = reader.read_impact_report(&entropy, &id, 3)?;
    assert_eq!(record.bytes, REPORT);
    assert_eq!(record.scenario_map_revision.as_deref(), Some(MAP.revision));
    assert_eq!(
        reader.read_impact_report(&importer, &id, 3),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        lease.publish_impact_report(REPORT, Some(&MAP), 3),
        Err(StoreError::DuplicateId)
    );
    let another = std::str::from_utf8(REPORT)
        .map_err(|_| StoreError::Storage)?
        .replace("art_impact", "art_second");
    assert_eq!(
        lease.publish_impact_report(another.as_bytes(), Some(&MAP), 3),
        Err(StoreError::QuotaExceeded)
    );

    test_db.execute("UPDATE impact_reports SET scenario_map_revision = NULL", [])?;
    assert_eq!(
        reader.read_impact_report(&entropy, &id, 3),
        Err(StoreError::Unavailable)
    );
    test_db.execute(
        "UPDATE impact_reports SET scenario_map_revision = ?1",
        [MAP.revision],
    )?;
    writer.revoke_git_diff_read(&importer, &entropy, &diff)?;
    assert_eq!(
        lease.publish_impact_report(REPORT, Some(&MAP), 4),
        Err(StoreError::Unavailable)
    );
    assert_eq!(
        reader.read_impact_report(&entropy, &id, 4),
        Err(StoreError::Unavailable)
    );
    writer.grant_git_diff_read(&importer, &entropy, &diff, 5, DAY)?;
    assert_eq!(
        reader.read_impact_report(&entropy, &id, 6),
        Err(StoreError::Unavailable)
    );

    assert_eq!(writer.sweep_expired(&entropy, 7 * DAY + 1)?, 0);
    assert_eq!(writer.sweep_expired(&entropy, 7 * DAY + 2)?, 1);
    let reused_diff = std::str::from_utf8(DIFF)
        .map_err(|_| StoreError::Storage)?
        .replace("diff-1", &id);
    assert_eq!(
        writer.publish_git_diff(&importer, reused_diff.as_bytes(), &DELTA, 7 * DAY + 3),
        Err(StoreError::DuplicateId)
    );
    Ok(())
}
