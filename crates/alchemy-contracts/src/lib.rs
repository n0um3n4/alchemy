//! Offline artifact validators and reservation checker for the proposed v1 evidence profiles.
//! The reservation model checks for at most one durable effect per order.
use serde::de::{MapAccess, Visitor, value::MapAccessDeserializer};
use serde::{Deserialize, Deserializer, Serialize};
use serde_json::value::RawValue;
use std::collections::{BTreeMap, BTreeSet};
use std::{fmt, marker::PhantomData};

mod agent_run;
mod entropy;
mod incident_report;
mod register_history;
mod register_search;
pub mod tool_failure;
mod trace;
mod verdict;
pub use agent_run::{AgentRunReferences, agent_run_references, check_agent_run_envelope};
pub use entropy::{
    ImpactReportReferences, MAX_ENTROPY_ARTIFACT_ENTRIES, check_git_diff_delta,
    check_git_diff_envelope, check_impact_report_envelope, impact_report_references,
};
pub use incident_report::{check_incident_report_envelope, check_incident_report_source};
pub use register_history::{register_history_id, validate_register_history_envelope};
pub use register_search::{
    RegisterAnalysis, RegisterError, RegisterLimits, SearchCharges, check_register_history_envelope,
};
pub use trace::{check_failure_trace_envelope, failure_trace_id};
pub use verdict::{check_paradox_verdict_envelope, check_verdict_envelope};

const MODEL: &str = "reservation_once_v1";
/// Maximum serialized size of a v1 artifact envelope.
pub const MAX_ENVELOPE_BYTES: usize = 1_048_576;
const MAX_SAFE_INTEGER: u64 = 9_007_199_254_740_991;

// Derived structs also accept sequences. The contract requires JSON objects.
#[derive(Deserialize)]
#[serde(transparent, bound(deserialize = "T: Deserialize<'de>"))]
struct JsonObject<T>(#[serde(deserialize_with = "deserialize_object")] T);

fn deserialize_object<'de, D, T>(decoder: D) -> Result<T, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    struct ObjectVisitor<T>(PhantomData<T>);

    impl<'de, T: Deserialize<'de>> Visitor<'de> for ObjectVisitor<T> {
        type Value = T;

        fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
            formatter.write_str("a JSON object")
        }

        fn visit_map<M: MapAccess<'de>>(self, fields: M) -> Result<T, M::Error> {
            T::deserialize(MapAccessDeserializer::new(fields))
        }
    }

    decoder.deserialize_map(ObjectVisitor(PhantomData))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct OriginalEnvelope<T> {
    schema_version: u32,
    kind: String,
    artifact_id: String,
    run_id: String,
    producer: String,
    payload: T,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct InputEnvelope<T, Inputs> {
    schema_version: u32,
    kind: String,
    artifact_id: String,
    run_id: String,
    producer: String,
    input_ids: Inputs,
    payload: JsonObject<T>,
}

fn decode_input_envelope<'de, T, Inputs>(
    bytes: &'de [u8],
    kind: &str,
    producer: &str,
    invalid: &'static str,
) -> Result<InputEnvelope<T, Inputs>, &'static str>
where
    T: Deserialize<'de>,
    Inputs: Deserialize<'de> + AsRef<[String]>,
{
    if bytes.len() > MAX_ENVELOPE_BYTES {
        return Err("too_large");
    }
    let JsonObject(envelope): JsonObject<InputEnvelope<T, Inputs>> =
        serde_json::from_slice(bytes).map_err(|_| invalid)?;
    if envelope.schema_version != 1
        || envelope.kind != kind
        || envelope.producer != producer
        || !valid_id(&envelope.artifact_id)
        || !valid_id(&envelope.run_id)
        || envelope
            .input_ids
            .as_ref()
            .iter()
            .any(|input_id| !valid_id(input_id) || input_id == &envelope.artifact_id)
    {
        return Err(invalid);
    }
    Ok(envelope)
}

fn decode_original_envelope<'de, T: Deserialize<'de>>(
    bytes: &'de [u8],
    kind: &str,
    producer: &str,
    invalid: &'static str,
) -> Result<OriginalEnvelope<T>, &'static str> {
    if bytes.len() > MAX_ENVELOPE_BYTES {
        return Err("too_large");
    }
    let JsonObject(envelope): JsonObject<OriginalEnvelope<T>> =
        serde_json::from_slice(bytes).map_err(|_| invalid)?;
    if envelope.schema_version != 1
        || envelope.kind != kind
        || envelope.producer != producer
        || !valid_id(&envelope.artifact_id)
        || !valid_id(&envelope.run_id)
    {
        return Err(invalid);
    }
    Ok(envelope)
}

/// Check a v1 history envelope and its exact JSON payload.
pub fn check_history_envelope(bytes: &[u8]) -> Result<(String, Verdict), &'static str> {
    let envelope: OriginalEnvelope<&RawValue> =
        decode_original_envelope(bytes, "history", "ackcident", "invalid_history_envelope")?;
    let verdict = check(envelope.payload.get().as_bytes())?;
    Ok((envelope.artifact_id, verdict))
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct History {
    model: String,
    complete: bool,
    operations: Vec<JsonObject<Operation>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Operation {
    op_id: String,
    client_id: String,
    key: String,
    action: String,
    #[serde(deserialize_with = "normalize_integer_zero")]
    start_tick: u64,
    #[serde(deserialize_with = "normalize_integer_zero")]
    end_tick: u64,
    outcome: String,
    #[serde(deserialize_with = "normalize_integer_zero")]
    result: serde_json::Value,
}

// Both JSON spellings of integer zero have the same value in this profile.
fn normalize_integer_zero<'de, D, T>(decoder: D) -> Result<T, D::Error>
where
    D: Deserializer<'de>,
    T: serde::de::DeserializeOwned,
{
    let value = <&RawValue>::deserialize(decoder)?.get();
    serde_json::from_str(if value == "-0" { "0" } else { value }).map_err(serde::de::Error::custom)
}

#[derive(Debug, PartialEq, Eq, Serialize)]
pub struct Verdict {
    pub model: &'static str,
    pub verdict: &'static str,
    pub reason: &'static str,
    pub witness_op_ids: Vec<String>,
}

fn valid_id(value: &str) -> bool {
    (1..=64).contains(&value.len())
        && value
            .bytes()
            .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

#[derive(Default)]
struct OperationSequence<'a> {
    ids: BTreeSet<&'a str>,
    ticks: BTreeSet<u64>,
    client_ends: BTreeMap<&'a str, u64>,
}

impl<'a> OperationSequence<'a> {
    fn record(&mut self, id: &'a str, client: &'a str, start: u64, end: u64) -> bool {
        valid_id(id)
            && valid_id(client)
            && start < end
            && end <= MAX_SAFE_INTEGER
            && self.ids.insert(id)
            && self.ticks.insert(start)
            && self.ticks.insert(end)
            && self
                .client_ends
                .insert(client, end)
                .is_none_or(|last| last < start)
    }
}

/// Verify a bounded JSON history payload, returning only stable diagnostic codes.
/// Validate every operation before publishing a result, including a violation.
pub fn check(input: &[u8]) -> Result<Verdict, &'static str> {
    if input.len() > MAX_ENVELOPE_BYTES {
        return Err("too_large");
    }
    let JsonObject(mut h): JsonObject<History> =
        serde_json::from_slice(input).map_err(|_| "invalid_history")?;
    if h.model != MODEL || !(1..=2048).contains(&h.operations.len()) {
        return Err("unsupported_model_or_count");
    }
    let mut sequence = OperationSequence::default();
    let mut effects = BTreeMap::new();
    let mut duplicate = Vec::new();
    let mut unknown = false;
    h.operations.sort_by_key(|JsonObject(op)| op.start_tick);
    for JsonObject(op) in &h.operations {
        if !valid_id(&op.key)
            || op.action != "reserve"
            || !sequence.record(&op.op_id, &op.client_id, op.start_tick, op.end_tick)
        {
            return Err("invalid_operation");
        }
        match (op.outcome.as_str(), op.result.as_u64()) {
            ("unknown", None) if op.result.is_null() => unknown = true,
            ("aborted" | "committed", Some(0)) => (),
            ("committed", Some(1)) => {
                if let Some(first) = effects.insert(&op.key, &op.op_id)
                    && duplicate.is_empty()
                {
                    duplicate = vec![first.clone(), op.op_id.clone()];
                }
            }
            _ => return Err("invalid_effect"),
        }
    }
    let (verdict, reason) = if !duplicate.is_empty() {
        ("violated", "duplicate_effect")
    } else if !h.complete {
        ("inconclusive", "incomplete_history")
    } else if unknown {
        ("inconclusive", "unknown_outcome")
    } else {
        ("satisfied", "no_duplicate")
    };
    Ok(Verdict {
        model: MODEL,
        verdict,
        reason,
        witness_op_ids: duplicate,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};

    fn sample() -> Value {
        json!({"model":MODEL, "complete":true, "operations":[
          {"op_id":"a","client_id":"x","key":"k","action":"reserve","start_tick":1,
           "end_tick":2,"outcome":"committed","result":1},
          {"op_id":"b","client_id":"y","key":"k","action":"reserve","start_tick":3,
           "end_tick":4,"outcome":"committed","result":1}]})
    }

    #[test]
    fn finds_duplicate_even_if_history_is_incomplete() -> Result<(), &'static str> {
        let mut h = sample();
        h["complete"] = json!(false);
        let v = check(h.to_string().as_bytes())?;
        assert_eq!(v.verdict, "violated");
        assert_eq!(v.witness_op_ids, ["a", "b"]);
        Ok(())
    }

    #[test]
    fn independent_keys_and_deduplication() -> Result<(), &'static str> {
        let mut h = sample();
        h["operations"][0]["key"] = json!("other");
        assert_eq!(check(h.to_string().as_bytes())?.verdict, "satisfied");
        let mut h = sample();
        h["operations"][1]["result"] = json!(0);
        assert_eq!(check(h.to_string().as_bytes())?.verdict, "satisfied");
        h["complete"] = json!(false);
        assert_eq!(
            check(h.to_string().as_bytes())?.reason,
            "incomplete_history"
        );
        Ok(())
    }

    #[test]
    fn unknown_is_never_success() -> Result<(), &'static str> {
        let mut h = sample();
        h["operations"][1]["result"] = Value::Null;
        h["operations"][1]["outcome"] = json!("unknown");
        assert_eq!(check(h.to_string().as_bytes())?.reason, "unknown_outcome");
        Ok(())
    }

    #[test]
    fn rejects_overlapping_client_calls_and_unsafe_ticks() {
        let mut h = sample();
        h["operations"][0]["end_tick"] = json!(5);
        assert!(check(h.to_string().as_bytes()).is_ok());
        h["operations"][0]["client_id"] = json!("y");
        assert_eq!(check(h.to_string().as_bytes()), Err("invalid_operation"));
        let mut h = sample();
        h["operations"][1]["end_tick"] = json!(9_007_199_254_740_992_u64);
        assert_eq!(check(h.to_string().as_bytes()), Err("invalid_operation"));
    }

    #[test]
    fn rejects_bad_fields_and_limits() {
        for (field, value) in [
            ("op_id", json!("a")),
            ("result", json!(3)),
            ("end_tick", json!(1)),
            ("outcome", json!("aborted")),
            ("client_id", json!("x/y")),
        ] {
            let mut h = sample();
            h["operations"][1][field] = value;
            assert!(check(h.to_string().as_bytes()).is_err());
        }
        assert_eq!(check(&vec![0; 1_048_577]), Err("too_large"));
    }
}
