use super::{InputEnvelope, JsonObject, MODEL, decode_input_envelope, valid_id};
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
    check(bytes, |payload| {
        payload.model == MODEL && reservation(payload)
    })
}

/// Check a published Paradox verdict, including the bounded register model.
pub fn check_paradox_verdict_envelope(bytes: &[u8]) -> Result<(String, String), &'static str> {
    check(bytes, |payload| match payload.model.as_str() {
        MODEL => reservation(payload),
        "register_v1" => register(payload),
        _ => false,
    })
}

fn check(bytes: &[u8], valid: fn(&Payload) -> bool) -> Result<(String, String), &'static str> {
    let envelope: InputEnvelope<Payload, [String; 1]> =
        decode_input_envelope(bytes, "verdict", "paradox", "invalid_verdict_envelope")?;
    let [history_id] = envelope.input_ids;
    let JsonObject(payload) = envelope.payload;
    if !valid(&payload) {
        return Err("invalid_verdict");
    }
    Ok((envelope.artifact_id, history_id))
}

fn reservation(payload: &Payload) -> bool {
    match (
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
    }
}

fn register(payload: &Payload) -> bool {
    let ids = &payload.witness_op_ids;
    let valid_ids = || {
        ids.len() <= 24
            && ids
                .iter()
                .enumerate()
                .all(|(index, id)| valid_id(id) && !ids[..index].contains(id))
    };
    match (payload.verdict.as_str(), payload.reason.as_str()) {
        ("satisfied", "legal_order") => valid_ids(),
        ("violated", "no_legal_order") => !ids.is_empty() && valid_ids(),
        ("inconclusive", "unknown_outcome" | "incomplete_history" | "budget_exhausted") => {
            ids.is_empty()
        }
        _ => false,
    }
}
