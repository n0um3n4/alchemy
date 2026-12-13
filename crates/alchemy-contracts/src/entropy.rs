use super::{
    InputEnvelope, JsonObject, MAX_SAFE_INTEGER, OriginalEnvelope, decode_input_envelope,
    decode_original_envelope, normalize_integer_zero, valid_id,
};
use serde::Deserialize;
use std::collections::BTreeSet;

/// Maximum entries in each array of the v1 Entropy artifacts.
pub const MAX_ENTROPY_ARTIFACT_ENTRIES: usize = 4096;
const INVALID_DIFF: &str = "invalid_git_diff";
const INVALID_REPORT: &str = "invalid_impact_report";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Diff {
    base: String,
    head: String,
    files: Vec<String>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ImpactReport {
    changed: Vec<String>,
    affected: Vec<String>,
    suggested_scenarios: Vec<String>,
    coverage: String,
    #[serde(deserialize_with = "normalize_integer_zero")]
    unresolved_edges: u64,
}

/// The source and scenario references of a validated impact report.
pub struct ImpactReportReferences {
    pub artifact_id: String,
    pub diff_id: String,
    pub suggested_scenarios: Vec<String>,
}

/// Validate a v1 Git diff envelope and its normalized relative paths.
pub fn check_git_diff_envelope(bytes: &[u8]) -> Result<(), &'static str> {
    decode_git_diff(bytes).map(drop)
}

/// Match a valid diff against the snapshot pair and changed paths from the registry.
pub fn check_git_diff_delta(
    bytes: &[u8],
    base: &str,
    head: &str,
    files: &[&str],
) -> Result<String, &'static str> {
    let envelope = decode_git_diff(bytes)?;
    let JsonObject(diff) = envelope.payload;
    if diff.base != base || diff.head != head || diff.files.len() != files.len() {
        return Err(INVALID_DIFF);
    }
    let declared: BTreeSet<_> = diff.files.iter().map(String::as_str).collect();
    let registered: BTreeSet<_> = files.iter().copied().collect();
    if declared != registered {
        return Err(INVALID_DIFF);
    }
    Ok(envelope.artifact_id)
}

fn decode_git_diff(bytes: &[u8]) -> Result<OriginalEnvelope<JsonObject<Diff>>, &'static str> {
    let envelope: OriginalEnvelope<JsonObject<Diff>> =
        decode_original_envelope(bytes, "git_diff", "importer", INVALID_DIFF)?;
    let JsonObject(diff) = &envelope.payload;
    if !valid_id(&diff.base)
        || !valid_id(&diff.head)
        || !(1..=MAX_ENTROPY_ARTIFACT_ENTRIES).contains(&diff.files.len())
        || !unique_valid(&diff.files, valid_path)
    {
        return Err(INVALID_DIFF);
    }
    Ok(envelope)
}

/// Validate a v1 impact report and its declared diff reference.
pub fn check_impact_report_envelope(bytes: &[u8]) -> Result<(), &'static str> {
    impact_report_references(bytes).map(drop)
}

/// Extract references only after all impact report fields pass validation.
pub fn impact_report_references(bytes: &[u8]) -> Result<ImpactReportReferences, &'static str> {
    let envelope: InputEnvelope<ImpactReport, [String; 1]> =
        decode_input_envelope(bytes, "impact_report", "entropy", INVALID_REPORT)?;
    let JsonObject(report) = envelope.payload;
    if report.changed.len() > MAX_ENTROPY_ARTIFACT_ENTRIES
        || report.affected.len() > MAX_ENTROPY_ARTIFACT_ENTRIES
        || report.suggested_scenarios.len() > MAX_ENTROPY_ARTIFACT_ENTRIES
        || !matches!(
            (report.coverage.as_str(), report.unresolved_edges),
            ("complete", 0) | ("partial", 0..=MAX_SAFE_INTEGER)
        )
        || !unique_valid(
            report.changed.iter().chain(&report.affected),
            valid_module_name,
        )
        || !unique_valid(&report.suggested_scenarios, valid_id)
    {
        return Err(INVALID_REPORT);
    }
    let [diff_id] = envelope.input_ids;
    Ok(ImpactReportReferences {
        artifact_id: envelope.artifact_id,
        diff_id,
        suggested_scenarios: report.suggested_scenarios,
    })
}

fn unique_valid<'a>(values: impl IntoIterator<Item = &'a String>, valid: fn(&str) -> bool) -> bool {
    let mut seen = BTreeSet::new();
    values
        .into_iter()
        .all(|value| valid(value) && seen.insert(value))
}

fn valid_path(path: &str) -> bool {
    (1..=512).contains(&path.len())
        && path.split('/').all(|component| {
            !matches!(component, "" | "." | "..") && component.bytes().all(valid_name_byte)
        })
}

fn valid_module_name(name: &str) -> bool {
    (1..=128).contains(&name.len()) && name.bytes().all(valid_name_byte)
}

fn valid_name_byte(byte: u8) -> bool {
    byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'.' | b'-')
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};

    const DIFF: &[u8] = include_bytes!("../../../examples/duplication/diff-1.json");
    const REPORT: &[u8] = include_bytes!("../../../examples/duplication/art_impact.json");

    #[test]
    fn diff_must_match_the_registered_snapshot_pair_and_entire_delta() -> serde_json::Result<()> {
        let base = "fixture-base";
        let head = "fixture-head";
        let mut diff: Value = serde_json::from_slice(DIFF)?;
        diff["payload"]["files"] = json!(["lib/inventory/store.ex", "lib/inventory/item.ex"]);
        let bytes = serde_json::to_vec(&diff)?;
        let registered = ["lib/inventory/item.ex", "lib/inventory/store.ex"];
        assert_eq!(
            check_git_diff_delta(&bytes, base, head, &registered),
            Ok("diff-1".into())
        );
        for (base, head, files) in [
            (head, base, registered.as_slice()),
            (base, head, &registered[..1]),
            (base, head, &[registered[0], registered[0]]),
            (base, head, &[registered[0], "lib/inventory/worker.ex"]),
        ] {
            assert_eq!(
                check_git_diff_delta(&bytes, base, head, files),
                Err(INVALID_DIFF)
            );
        }
        Ok(())
    }

    #[test]
    fn impact_references_require_a_valid_report() -> Result<(), Box<dyn std::error::Error>> {
        let report = impact_report_references(REPORT)?;
        assert_eq!(report.artifact_id, "art_impact");
        assert_eq!(report.diff_id, "diff-1");
        assert_eq!(report.suggested_scenarios, ["worker_crash_after_commit"]);

        let mut report: Value = serde_json::from_slice(REPORT)?;
        report["payload"]["coverage"] = json!("complete");
        assert!(impact_report_references(&serde_json::to_vec(&report)?).is_err());
        Ok(())
    }
}
