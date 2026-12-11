use super::{JsonObject, MODEL, SingleInputEnvelope, decode_single_input_envelope, valid_id};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Payload {
    model: String,
    verdict: String,
    reason: String,
    witness_op_ids: Vec<String>,
}

/// Validate a v1 reservation verdict and return its artifact ID and declared history ID.
pub fn check_verdict_envelope(bytes: &[u8]) -> Result<(String, String), &'static str> {
    let envelope: SingleInputEnvelope<Payload> =
        decode_single_input_envelope(bytes, "verdict", "paradox", "invalid_verdict_envelope")?;
    let [history_id] = envelope.input_ids;
    let JsonObject(payload) = envelope.payload;
    let consistent = match (
        payload.verdict.as_str(),
        payload.reason.as_str(),
        payload.witness_op_ids.as_slice(),
    ) {
        ("violated", "duplicate_effect", [first, second]) => {
            first != second && valid_id(first) && valid_id(second)
        }
        ("satisfied", "no_duplicate", [])
        | ("inconclusive", "unknown_outcome" | "incomplete_history" | "budget_exhausted", []) => {
            true
        }
        _ => false,
    };
    if payload.model != MODEL || !consistent {
        return Err("invalid_verdict");
    }
    Ok((envelope.artifact_id, history_id))
}
