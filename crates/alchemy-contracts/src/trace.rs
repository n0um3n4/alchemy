use super::{JsonObject, MAX_SAFE_INTEGER, OriginalEnvelope, decode_original_envelope, valid_id};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Trace {
    pub(super) events: Vec<JsonObject<Event>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Event {
    pub(super) seq: u64,
    pub(super) event: String,
    pub(super) operation_id: String,
    pub(super) attempt: u64,
}

/// Validate a bounded v1 failure trace in its recorded order.
pub fn check_failure_trace_envelope(bytes: &[u8]) -> Result<(), &'static str> {
    decode_failure_trace(bytes).map(drop)
}

/// Return the published ID after validating the complete failure trace.
pub fn failure_trace_id(bytes: &[u8]) -> Result<String, &'static str> {
    Ok(decode_failure_trace(bytes)?.artifact_id)
}

pub(super) fn decode_failure_trace(
    bytes: &[u8],
) -> Result<OriginalEnvelope<JsonObject<Trace>>, &'static str> {
    let envelope: OriginalEnvelope<JsonObject<Trace>> =
        decode_original_envelope(bytes, "failure_trace", "ackcident", "invalid_trace")?;
    let JsonObject(trace) = &envelope.payload;
    if !(1..=4096).contains(&trace.events.len()) {
        return Err("invalid_trace");
    }

    let mut previous = 0;
    for JsonObject(row) in &trace.events {
        if row.seq <= previous
            || row.seq > MAX_SAFE_INTEGER
            || !(1..=MAX_SAFE_INTEGER).contains(&row.attempt)
            || !matches!(
                row.event.as_str(),
                "committed" | "worker_crashed" | "redelivered" | "deduplicated"
            )
            || !valid_id(&row.operation_id)
        {
            return Err("invalid_trace");
        }
        previous = row.seq;
    }
    Ok(envelope)
}
