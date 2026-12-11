//! Offline reference checker for the reservation_once_v1 fixture payload.
//! This models at-most-one effect, not eventual delivery or general linearizability.
use serde::{Deserialize, Serialize};
use std::collections::{BTreeMap, BTreeSet};

const MODEL: &str = "reservation_once_v1";

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct History {
    model: String,
    complete: bool,
    operations: Vec<Operation>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Operation {
    op_id: String,
    client_id: String,
    key: String,
    action: String,
    start_tick: u64,
    end_tick: u64,
    outcome: String,
    result: serde_json::Value,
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

/// Verify a bounded JSON history payload, returning only stable diagnostic codes.
/// Validate every operation before publishing a result, including a violation.
pub fn check(input: &[u8]) -> Result<Verdict, &'static str> {
    if input.len() > 1_048_576 {
        return Err("too_large");
    }
    let mut h: History = serde_json::from_slice(input).map_err(|_| "invalid_history")?;
    if h.model != MODEL || !(1..=2048).contains(&h.operations.len()) {
        return Err("unsupported_model_or_count");
    }
    let mut ids = BTreeSet::new();
    let mut ticks = BTreeSet::new();
    let mut effects = BTreeMap::new();
    let mut ends = BTreeMap::new();
    let mut duplicate = Vec::new();
    let mut unknown = false;
    h.operations.sort_by_key(|op| op.start_tick);
    for op in &h.operations {
        if ![&op.op_id, &op.client_id, &op.key]
            .iter()
            .all(|x| valid_id(x))
            || !ids.insert(&op.op_id)
            || op.action != "reserve"
            || op.end_tick > 9_007_199_254_740_991
            || ends
                .insert(&op.client_id, op.end_tick)
                .is_some_and(|previous| previous >= op.start_tick)
            || op.end_tick <= op.start_tick
            || !ticks.insert(op.start_tick)
            || !ticks.insert(op.end_tick)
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
