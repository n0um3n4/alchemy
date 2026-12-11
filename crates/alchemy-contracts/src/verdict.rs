use super::{JsonObject, MAX_BYTES, MODEL, valid_id};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Envelope {
    schema_version: u32,
    kind: String,
    artifact_id: String,
    run_id: String,
    producer: String,
    input_ids: [String; 1],
    payload: JsonObject<Payload>,
}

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
    if bytes.len() > MAX_BYTES {
        return Err("too_large");
    }
    let JsonObject(envelope): JsonObject<Envelope> =
        serde_json::from_slice(bytes).map_err(|_| "invalid_verdict_envelope")?;
    let [history_id] = envelope.input_ids;
    if envelope.schema_version != 1
        || envelope.kind != "verdict"
        || envelope.producer != "paradox"
        || !valid_id(&envelope.artifact_id)
        || !valid_id(&envelope.run_id)
        || !valid_id(&history_id)
        || envelope.artifact_id == history_id
    {
        return Err("invalid_verdict_envelope");
    }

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
