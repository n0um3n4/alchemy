use super::{
    InputEnvelope, JsonObject, MAX_SAFE_INTEGER, decode_input_envelope, trace::decode_failure_trace,
};
use serde::Deserialize;
use std::collections::BTreeSet;

const INVALID_REPORT: &str = "invalid_incident_report";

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
    decode_incident_report(bytes).map(drop)
}

fn decode_incident_report(
    bytes: &[u8],
) -> Result<InputEnvelope<Report, [String; 1]>, &'static str> {
    let envelope: InputEnvelope<Report, [String; 1]> =
        decode_input_envelope(bytes, "incident_report", "blackbox", INVALID_REPORT)?;
    let [source_id] = &envelope.input_ids;
    let JsonObject(report) = &envelope.payload;
    if report.findings.len() > 4096 || report.gaps.len() > 4096 {
        return Err(INVALID_REPORT);
    }

    let mut previous_end = 0;
    for JsonObject(gap) in &report.gaps {
        if gap.from <= previous_end || gap.to < gap.from || gap.to > MAX_SAFE_INTEGER {
            return Err(INVALID_REPORT);
        }
        previous_end = gap.to;
    }

    for JsonObject(finding) in &report.findings {
        let [JsonObject(first), JsonObject(second)] = &finding.evidence;
        if finding.rule != "duplicate_commit"
            || finding.confidence != "observed"
            || first.source_id != *source_id
            || second.source_id != *source_id
            || first.seq == 0
            || first.seq >= second.seq
            || second.seq > MAX_SAFE_INTEGER
            || in_gap(&report.gaps, first.seq)
            || in_gap(&report.gaps, second.seq)
        {
            return Err(INVALID_REPORT);
        }
    }
    Ok(envelope)
}

fn in_gap(gaps: &[JsonObject<Gap>], seq: u64) -> bool {
    let next = gaps.partition_point(|JsonObject(gap)| gap.to < seq);
    gaps.get(next)
        .is_some_and(|JsonObject(gap)| gap.from <= seq)
}

/// Verify a report's stated findings and gaps against its original trace.
pub fn check_incident_report_source(
    bytes: &[u8],
    trace: &[u8],
) -> Result<(String, String), &'static str> {
    let envelope = decode_incident_report(bytes)?;
    let trace = decode_failure_trace(trace)?;
    let [source_id] = envelope.input_ids;
    if trace.artifact_id != source_id {
        return Err(INVALID_REPORT);
    }

    let JsonObject(report) = envelope.payload;
    let events = &trace.payload.0.events;
    let mut previous = 0;
    let gaps = events.iter().filter_map(|JsonObject(event)| {
        let start = previous + 1;
        previous = event.seq;
        (start < event.seq).then_some((start, event.seq - 1))
    });
    if !gaps.eq(report.gaps.iter().map(|JsonObject(gap)| (gap.from, gap.to))) {
        return Err(INVALID_REPORT);
    }

    let event_at = |index: u64| {
        events
            .binary_search_by_key(&index, |JsonObject(event)| event.seq)
            .ok()
            .map(|offset| &events[offset].0)
    };
    let mut findings = BTreeSet::new();
    for JsonObject(finding) in &report.findings {
        let [JsonObject(first), JsonObject(second)] = &finding.evidence;
        let (Some(first), Some(second)) = (event_at(first.seq), event_at(second.seq)) else {
            return Err(INVALID_REPORT);
        };
        if first.event != "committed"
            || second.event != "committed"
            || first.operation_id != second.operation_id
            || first.attempt == second.attempt
            || !findings.insert(first.operation_id.as_str())
        {
            return Err(INVALID_REPORT);
        }
    }
    Ok((envelope.artifact_id, source_id))
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};

    const TRACE: &[u8] = include_bytes!("../../../examples/duplication/art_source.json");
    const REPORT: &[u8] = include_bytes!("../../../examples/duplication/art_report.json");
    const FIXED_TRACE: &[u8] =
        include_bytes!("../../../examples/duplication/art_source_fixed.json");
    const FIXED_REPORT: &[u8] =
        include_bytes!("../../../examples/duplication/art_report_fixed.json");

    #[test]
    fn linked_report_requires_observed_commit_attempts() -> Result<(), Box<dyn std::error::Error>> {
        assert_eq!(
            check_incident_report_source(REPORT, TRACE),
            Ok(("art_report".into(), "art_source".into()))
        );
        assert!(check_incident_report_source(FIXED_REPORT, FIXED_TRACE).is_ok());
        assert_eq!(
            check_incident_report_source(REPORT, FIXED_TRACE),
            Err(INVALID_REPORT)
        );
        let mut report: Value = serde_json::from_slice(REPORT)?;
        let duplicate = report["payload"]["findings"][0].clone();
        report["payload"]["findings"] = json!([duplicate.clone(), duplicate]);
        assert_eq!(
            check_incident_report_source(&serde_json::to_vec(&report)?, TRACE),
            Err(INVALID_REPORT)
        );

        let mut report: Value = serde_json::from_slice(REPORT)?;
        report["payload"]["findings"][0]["evidence"][1]["seq"] = json!(2);
        let wrong_evidence = serde_json::to_vec(&report)?;
        assert!(check_incident_report_envelope(&wrong_evidence).is_ok());
        assert_eq!(
            check_incident_report_source(&wrong_evidence, TRACE),
            Err(INVALID_REPORT)
        );

        let trace: Value = serde_json::from_slice(TRACE)?;
        for (field, value) in [
            ("attempt", json!(1)),
            ("operation_id", json!("different_order")),
            ("event", json!("deduplicated")),
        ] {
            let mut changed = trace.clone();
            changed["payload"]["events"][3][field] = value;
            let changed = serde_json::to_vec(&changed)?;
            assert!(crate::check_failure_trace_envelope(&changed).is_ok());
            assert_eq!(
                check_incident_report_source(REPORT, &changed),
                Err(INVALID_REPORT)
            );
        }
        Ok(())
    }

    #[test]
    fn linked_report_records_only_the_gaps_in_the_source() -> Result<(), Box<dyn std::error::Error>>
    {
        let mut trace: Value = serde_json::from_slice(TRACE)?;
        trace["payload"]["events"][3]["seq"] = json!(5);
        let trace = serde_json::to_vec(&trace)?;
        let mut report: Value = serde_json::from_slice(REPORT)?;
        report["payload"]["findings"][0]["evidence"][1]["seq"] = json!(5);

        for gaps in [
            json!([]),
            json!([{"from": 4, "to": 4}, {"from": 6, "to": 7}]),
        ] {
            report["payload"]["gaps"] = gaps;
            let wrong_gaps = serde_json::to_vec(&report)?;
            assert!(check_incident_report_envelope(&wrong_gaps).is_ok());
            assert_eq!(
                check_incident_report_source(&wrong_gaps, &trace),
                Err(INVALID_REPORT)
            );
        }
        report["payload"]["gaps"] = json!([{"from": 4, "to": 4}]);
        assert!(check_incident_report_source(&serde_json::to_vec(&report)?, &trace).is_ok());
        Ok(())
    }
}
