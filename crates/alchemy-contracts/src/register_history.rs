use serde::Deserialize;
use serde_json::value::RawValue;

use crate::{
    JsonObject, OperationSequence, OriginalEnvelope, decode_original_envelope,
    normalize_integer_zero, valid_id,
};

const INVALID: &str = "invalid_register_history";
const MAX_OPERATIONS: usize = 24;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RegisterHistory {
    model: String,
    #[serde(rename = "complete")]
    _complete: bool,
    operations: Vec<JsonObject<RegisterOperation>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RegisterOperation {
    op_id: String,
    client_id: String,
    key: String,
    action: Action,
    #[serde(deserialize_with = "normalize_integer_zero")]
    start_tick: u64,
    #[serde(deserialize_with = "normalize_integer_zero")]
    end_tick: u64,
    outcome: Outcome,
    #[serde(deserialize_with = "normalize_integer_zero")]
    value: Option<i32>,
    #[serde(deserialize_with = "normalize_integer_zero")]
    result: Option<i32>,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Action {
    Read,
    Write,
}

#[derive(Deserialize)]
#[serde(rename_all = "snake_case")]
enum Outcome {
    Committed,
    Aborted,
    Unknown,
}

/// Validate the proposed v1 single-register evidence envelope.
pub fn validate_register_history_envelope(input: &[u8]) -> Result<(), &'static str> {
    let envelope: OriginalEnvelope<&RawValue> =
        decode_original_envelope(input, "history", "ackcident", INVALID)?;
    let JsonObject(mut history): JsonObject<RegisterHistory> =
        serde_json::from_str(envelope.payload.get()).map_err(|_| INVALID)?;
    if history.model != "register_v1" || history.operations.len() > MAX_OPERATIONS {
        return Err(INVALID);
    }
    history
        .operations
        .sort_by_key(|JsonObject(op)| op.start_tick);
    let Some(JsonObject(first)) = history.operations.first() else {
        return Err(INVALID);
    };
    let key = &first.key;
    if !valid_id(key) {
        return Err(INVALID);
    }

    let mut sequence = OperationSequence::default();
    for JsonObject(op) in &history.operations {
        let valid_value_and_result = matches!(
            (&op.action, &op.outcome, op.value, op.result),
            (Action::Write, _, Some(_), None)
                | (Action::Read, Outcome::Committed, None, Some(_))
                | (
                    Action::Read,
                    Outcome::Aborted | Outcome::Unknown,
                    None,
                    None
                )
        );
        if &op.key != key
            || !valid_value_and_result
            || !sequence.record(&op.op_id, &op.client_id, op.start_tick, op.end_tick)
        {
            return Err(INVALID);
        }
    }
    Ok(())
}
