use super::{
    JsonObject, MAX_SAFE_INTEGER, OriginalEnvelope, SingleInputEnvelope, decode_original_envelope,
    decode_single_input_envelope, normalize_integer_zero, valid_id,
};
use serde::Deserialize;
use std::collections::BTreeSet;

const MAX_ENTRIES: usize = 4096;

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

/// Validate a v1 Git diff envelope and its normalized relative paths.
pub fn check_git_diff_envelope(bytes: &[u8]) -> Result<(), &'static str> {
    let invalid = "invalid_git_diff";
    let envelope: OriginalEnvelope<JsonObject<Diff>> =
        decode_original_envelope(bytes, "git_diff", "importer", invalid)?;
    let JsonObject(diff) = envelope.payload;
    if !valid_id(&diff.base)
        || !valid_id(&diff.head)
        || !(1..=MAX_ENTRIES).contains(&diff.files.len())
        || !unique_valid(&diff.files, valid_path)
    {
        return Err(invalid);
    }
    Ok(())
}

/// Validate a v1 impact report and its declared diff reference.
pub fn check_impact_report_envelope(bytes: &[u8]) -> Result<(), &'static str> {
    let invalid = "invalid_impact_report";
    let envelope: SingleInputEnvelope<ImpactReport> =
        decode_single_input_envelope(bytes, "impact_report", "entropy", invalid)?;
    let JsonObject(report) = envelope.payload;
    if report.changed.len() > MAX_ENTRIES
        || report.affected.len() > MAX_ENTRIES
        || report.suggested_scenarios.len() > MAX_ENTRIES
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
        return Err(invalid);
    }
    Ok(())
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
