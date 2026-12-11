use super::{JsonObject, MAX_SAFE_INTEGER, SingleInputEnvelope, decode_single_input_envelope};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Report {
    findings: Vec<JsonObject<Finding>>,
    gaps: Vec<JsonObject<Gap>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Finding {
    rule: String,
    confidence: String,
    evidence: [JsonObject<Evidence>; 2],
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Evidence {
    source_id: String,
    seq: u64,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Gap {
    from: u64,
    to: u64,
}

/// Validate a v1 incident report's lineage, evidence references, and gaps.
pub fn check_incident_report_envelope(bytes: &[u8]) -> Result<(), &'static str> {
    let invalid = "invalid_incident_report";
    let envelope: SingleInputEnvelope<Report> =
        decode_single_input_envelope(bytes, "incident_report", "blackbox", invalid)?;
    let [source_id] = envelope.input_ids;
    let JsonObject(report) = envelope.payload;
    if report.findings.len() > 4096 || report.gaps.len() > 4096 {
        return Err(invalid);
    }

    let mut previous_end = 0;
    for JsonObject(gap) in &report.gaps {
        if gap.from <= previous_end || gap.to < gap.from || gap.to > MAX_SAFE_INTEGER {
            return Err(invalid);
        }
        previous_end = gap.to;
    }

    for JsonObject(finding) in report.findings {
        let [JsonObject(first), JsonObject(second)] = finding.evidence;
        if finding.rule != "duplicate_commit"
            || finding.confidence != "observed"
            || first.source_id != source_id
            || second.source_id != source_id
            || first.seq == 0
            || first.seq >= second.seq
            || second.seq > MAX_SAFE_INTEGER
            || in_gap(&report.gaps, first.seq)
            || in_gap(&report.gaps, second.seq)
        {
            return Err(invalid);
        }
    }
    Ok(())
}

fn in_gap(gaps: &[JsonObject<Gap>], seq: u64) -> bool {
    let next = gaps.partition_point(|JsonObject(gap)| gap.to < seq);
    gaps.get(next)
        .is_some_and(|JsonObject(gap)| gap.from <= seq)
}
