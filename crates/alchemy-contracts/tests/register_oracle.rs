use std::cell::Cell;
use std::time::Duration;

use alchemy_contracts::{RegisterError, RegisterLimits, check_register_history_envelope};
use serde_json::{Value, json};

#[path = "register_oracle/qualification.rs"]
mod qualification;

#[derive(Clone, Copy)]
enum Call {
    Read(i32),
    Write(i32),
}

#[derive(Clone, Copy)]
struct Operation {
    start: u64,
    end: u64,
    call: Call,
}

fn history(ops: &[Operation]) -> Vec<u8> {
    let operations: Vec<_> = ops
        .iter()
        .enumerate()
        .map(|(index, op)| {
            let (action, value, result) = match op.call {
                Call::Write(value) => ("write", json!(value), Value::Null),
                Call::Read(value) => ("read", Value::Null, json!(value)),
            };
            json!({
                "op_id": format!("op_{index}"), "client_id": format!("client_{index}"),
                "key": "example_register", "start_tick": op.start, "end_tick": op.end,
                "outcome": "committed", "action": action, "value": value, "result": result,
            })
        })
        .collect();
    json!({
        "schema_version": 1, "kind": "history", "producer": "ackcident",
        "run_id": "register_run", "artifact_id": "register_history",
        "payload": {"model": "register_v1", "complete": true, "operations": operations}
    })
    .to_string()
    .into_bytes()
}

// The oracle checks only complete permutations. It evaluates precedence using
// their positions and replays the register from zero for every candidate.
fn legal(ops: &[Operation], order: &[usize]) -> bool {
    if order.len() != ops.len() {
        return false;
    }
    let mut seen = [false; 7];
    let mut register = 0;
    for &index in order {
        if index >= ops.len() || seen[index] {
            return false;
        }
        let op = ops[index];
        if ops
            .iter()
            .enumerate()
            .any(|(before, prior)| prior.end < op.start && !seen[before])
        {
            return false;
        }
        match op.call {
            Call::Read(value) if value != register => return false,
            Call::Read(_) => (),
            Call::Write(value) => register = value,
        }
        seen[index] = true;
    }
    true
}

fn oracle(ops: &[Operation], order: &mut [usize], prefix: usize) -> bool {
    if prefix == order.len() {
        return legal(ops, order);
    }
    for next in prefix..order.len() {
        order.swap(prefix, next);
        if oracle(ops, order, prefix + 1) {
            return true;
        }
        order.swap(prefix, next);
    }
    false
}

fn write(start: u64, end: u64, value: i32) -> Operation {
    Operation {
        start,
        end,
        call: Call::Write(value),
    }
}

fn read(start: u64, end: u64, value: i32) -> Operation {
    Operation {
        start,
        end,
        call: Call::Read(value),
    }
}

fn witness(ids: &[String]) -> Result<Vec<usize>, Box<dyn std::error::Error>> {
    ids.iter()
        .map(|id| {
            Ok(id
                .strip_prefix("op_")
                .ok_or("unexpected witness ID")?
                .parse()?)
        })
        .collect()
}

#[test]
fn stale_reads_and_overlapping_writes_have_independently_checkable_witnesses()
-> Result<(), Box<dyn std::error::Error>> {
    let stale = [write(1, 2, 5), read(3, 4, 0)];
    let overlap = [write(1, 4, 5), read(2, 3, 0)];
    let competing = [write(1, 4, 1), write(2, 5, 2), read(6, 7, 1)];
    for (ops, expected) in [
        (stale.as_slice(), None),
        (overlap.as_slice(), Some(vec![1, 0])),
        (competing.as_slice(), Some(vec![1, 0, 2])),
    ] {
        let result =
            check_register_history_envelope(&history(ops), RegisterLimits::default(), &|| false)
                .map_err(|error| format!("{error:?}"))?;
        let mut enumeration = (0..ops.len()).collect::<Vec<_>>();
        assert_eq!(oracle(ops, &mut enumeration, 0), expected.is_some());
        if let Some(order) = expected {
            assert_eq!(result.verdict.reason, "legal_order");
            let actual = witness(&result.verdict.witness_op_ids)?;
            assert_eq!(actual, order);
            assert!(legal(ops, &actual));
        } else {
            assert_eq!(result.verdict.reason, "no_legal_order");
            assert_eq!(result.verdict.witness_op_ids, ["op_0", "op_1"]);
        }
    }
    Ok(())
}

fn draw(state: &mut u64, bound: u64) -> u64 {
    *state = state
        .wrapping_mul(6364136223846793005)
        .wrapping_add(1442695040888963407);
    (*state >> 32) % bound
}

fn generated(seed: u64) -> Vec<Operation> {
    let mut state = seed;
    let count = 1 + draw(&mut state, 7);
    (0..count)
        .map(|index| {
            let (start, end) = match seed % 3 {
                0 => (2 * index + 1, 2 * index + 2),
                1 => (index + 1, count * 2 - index),
                _ => (3 * index + 1, 3 * index + 5),
            };
            let value = draw(&mut state, 3) as i32 - 1;
            if draw(&mut state, 2) == 0 {
                read(start, end, value)
            } else {
                write(start, end, value)
            }
        })
        .collect()
}

#[test]
fn ten_thousand_seeded_histories_agree_with_permutation_oracle()
-> Result<(), Box<dyn std::error::Error>> {
    for seed in 1..=10_000 {
        let ops = generated(seed);
        let mut bytes = history(&ops);
        let invalid = seed % 41 == 0;
        if invalid {
            let mut value: Value = serde_json::from_slice(&bytes)?;
            value["payload"]["operations"][0]["result"] = json!("invalid");
            bytes = serde_json::to_vec(&value)?;
        }
        let result = check_register_history_envelope(&bytes, RegisterLimits::default(), &|| false);
        if invalid {
            assert!(
                matches!(result, Err(RegisterError::InvalidHistory)),
                "seed {seed}"
            );
            continue;
        }
        let result = result.map_err(|error| format!("seed {seed}: {error:?}"))?;
        let mut order = (0..ops.len()).collect::<Vec<_>>();
        let possible = oracle(&ops, &mut order, 0);
        assert_eq!(
            result.verdict.reason,
            if possible {
                "legal_order"
            } else {
                "no_legal_order"
            },
            "seed {seed}: {}",
            String::from_utf8_lossy(&bytes),
        );
        if possible {
            assert!(
                legal(&ops, &witness(&result.verdict.witness_op_ids)?),
                "seed {seed}"
            );
        }
    }
    Ok(())
}

#[test]
fn reports_each_exhaustion_and_can_cancel_during_expansion()
-> Result<(), Box<dyn std::error::Error>> {
    let bytes = history(&[write(1, 4, 5), read(2, 3, 0)]);
    let default = RegisterLimits::default();
    for limits in [
        RegisterLimits {
            expanded_states: 1,
            ..default
        },
        RegisterLimits {
            scratch_bytes: 16,
            ..default
        },
        RegisterLimits {
            elapsed: Duration::ZERO,
            ..default
        },
    ] {
        let result = check_register_history_envelope(&bytes, limits, &|| false)
            .map_err(|error| format!("{error:?}"))?;
        assert_eq!(result.verdict.reason, "budget_exhausted");
        assert!(result.verdict.witness_op_ids.is_empty());
        assert!(result.charges.expanded_states <= limits.expanded_states);
        assert!(result.charges.scratch_bytes <= limits.scratch_bytes);
    }
    let checks = Cell::new(0);
    let interrupted = check_register_history_envelope(&bytes, default, &|| {
        checks.set(checks.get() + 1);
        checks.get() == 3
    });
    assert!(matches!(interrupted, Err(RegisterError::Cancelled)));
    Ok(())
}
