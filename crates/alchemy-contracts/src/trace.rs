use super::{JsonObject, MAX_SAFE_INTEGER, OriginalEnvelope, decode_original_envelope, valid_id};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Trace {
    events: Vec<JsonObject<Event>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Event {
    seq: u64,
    event: String,
    operation_id: String,
    attempt: u64,
}

/// Validate a bounded v1 failure trace in its recorded order.
pub fn check_failure_trace_envelope(bytes: &[u8]) -> Result<(), &'static str> {
    let envelope: OriginalEnvelope<JsonObject<Trace>> =
        decode_original_envelope(bytes, "failure_trace", "ackcident", "invalid_trace")?;
    let JsonObject(trace) = envelope.payload;
    if !(1..=4096).contains(&trace.events.len()) {
        return Err("invalid_trace");
    }

    let mut previous = 0;
    for JsonObject(row) in trace.events {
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
    Ok(())
}
