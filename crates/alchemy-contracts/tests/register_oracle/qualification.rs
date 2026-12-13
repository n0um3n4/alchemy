use std::{env, fs, path::PathBuf, process::Command};

use super::*;
use alchemy_contracts::{check_history_envelope, register_history_id};

const SEED: u64 = 18_427_593;
const RESERVATION: &[u8] = include_bytes!("../../../../examples/duplication/art_history.json");

fn ticks() -> Result<u64, Box<dyn std::error::Error>> {
    let data = fs::read_to_string("/proc/self/stat")?;
    let fields: Vec<_> = data
        .rsplit_once(") ")
        .ok_or("missing process statistics")?
        .1
        .split_whitespace()
        .collect();
    Ok(fields.get(11).ok_or("missing user CPU")?.parse::<u64>()?
        + fields.get(12).ok_or("missing system CPU")?.parse::<u64>()?)
}

fn run(
    name: &str,
    case: impl Fn(u64) -> Result<(), Vec<u8>>,
) -> Result<(), Box<dyn std::error::Error>> {
    let output = env::var_os("ALCHEMY_PARADOX_FUZZ_OUTPUT")
        .map(PathBuf::from)
        .ok_or("missing report path")?;
    let seconds = env::var("ALCHEMY_PARADOX_FUZZ_SECONDS")?.parse::<u64>()?;
    let clock = Command::new("getconf").arg("CLK_TCK").output()?;
    let frequency = String::from_utf8(clock.stdout)?.trim().parse::<u64>()?;
    assert!(clock.status.success() && seconds > 0 && frequency > 0);
    let started = ticks()?;
    let mut count = 0;
    let mut elapsed = 0;
    let mut next_log = 60;
    while elapsed < seconds * frequency {
        for _ in 0..256 {
            if let Err(reduced) = case(SEED + count) {
                fs::write(output.with_extension("minimal"), reduced)?;
                return Err(format!("{name} failed for seed {}", SEED + count).into());
            }
            count += 1;
        }
        elapsed = ticks()? - started;
        if elapsed / frequency >= next_log {
            println!(
                "{name}: {count} inputs after {} CPU seconds",
                elapsed / frequency
            );
            next_log += 60;
        }
    }
    fs::write(
        output,
        json!({
            "workload": name, "first_seed": SEED, "cases": count, "cpu_ticks": elapsed,
            "ticks_per_second": frequency, "minimum_seconds": seconds, "failures": 0
        })
        .to_string(),
    )?;
    Ok(())
}

fn parser_consistent(bytes: &[u8]) -> bool {
    match (check_history_envelope(bytes), register_history_id(bytes)) {
        (Ok((id, result)), Err(_)) => {
            result.model == "reservation_once_v1"
                && id.len() <= 64
                && matches!(result.verdict, "satisfied" | "violated" | "inconclusive")
        }
        (Err(_), Ok(id)) => {
            id.len() <= 64
                && check_register_history_envelope(bytes, RegisterLimits::default(), &|| false)
                    .is_ok()
        }
        (Err(_), Err(_)) => matches!(
            check_register_history_envelope(bytes, RegisterLimits::default(), &|| false),
            Err(RegisterError::InvalidHistory)
        ),
        (Ok(_), Ok(_)) => false,
    }
}

fn parser_check(bytes: &[u8]) -> bool {
    matches!(
        std::panic::catch_unwind(|| parser_consistent(bytes)),
        Ok(true)
    )
}

fn minimize_bytes(mut bytes: Vec<u8>) -> Vec<u8> {
    let mut run = bytes.len() / 2;
    while run > 0 {
        let mut offset = 0;
        while offset < bytes.len() {
            let mut reduced = bytes.clone();
            reduced.drain(offset..(offset + run).min(bytes.len()));
            if parser_check(&reduced) {
                offset += run;
            } else {
                bytes = reduced;
            }
        }
        run /= 2;
    }
    bytes
}

#[test]
#[ignore = "collects CPU-hour qualification evidence"]
fn fuzz_history_parsers() -> Result<(), Box<dyn std::error::Error>> {
    assert!(check_history_envelope(RESERVATION).is_ok());
    run("history_parsers", |seed| {
        let mut state = seed;
        let mut bytes = if seed.is_multiple_of(2) {
            history(&generated(seed))
        } else {
            RESERVATION.to_vec()
        };
        let tokens = [
            b"null".as_slice(),
            b"0",
            b"{}",
            b"[]",
            b"\"",
            b"\n",
            b"\xff",
            b"unexpected",
            b"\\u0000",
        ];
        for _ in 0..=draw(&mut state, 12) {
            let offset = draw(&mut state, bytes.len() as u64 + 1) as usize;
            let width = draw(&mut state, 24) as usize;
            let token = tokens[draw(&mut state, tokens.len() as u64) as usize];
            let end = (offset + width).min(bytes.len());
            bytes.splice(offset..end, token.iter().copied());
        }
        if parser_check(&bytes) {
            Ok(())
        } else {
            Err(minimize_bytes(bytes))
        }
    })
}

fn state_input(ops: &[Operation], mode: u64) -> Vec<u8> {
    let bytes = history(ops);
    if mode > 1 {
        return bytes;
    }
    let Ok(mut value) = serde_json::from_slice::<Value>(&bytes) else {
        return bytes;
    };
    if mode == 0 {
        value["payload"]["complete"] = json!(false);
    } else {
        let first = &mut value["payload"]["operations"][0];
        first["outcome"] = json!("unknown");
        first["result"] = Value::Null;
    }
    value.to_string().into_bytes()
}

fn state_check(ops: &[Operation], mode: u64) -> bool {
    let bytes = state_input(ops, mode);
    let mut limits = RegisterLimits::default();
    let polls = Cell::new(0);
    if mode == 2 {
        limits.expanded_states = 1;
    }
    let result = check_register_history_envelope(&bytes, limits, &|| {
        polls.set(polls.get() + 1);
        mode == 3 && polls.get() == 2
    });
    if mode == 3 {
        return matches!(result, Err(RegisterError::Cancelled));
    }
    let Ok(analysis) = result else {
        return false;
    };
    let verdict = analysis.verdict;
    match verdict.reason {
        "incomplete_history" => {
            mode == 0 && verdict.verdict == "inconclusive" && verdict.witness_op_ids.is_empty()
        }
        "unknown_outcome" => {
            mode == 1 && verdict.verdict == "inconclusive" && verdict.witness_op_ids.is_empty()
        }
        "budget_exhausted" => {
            mode == 2
                && verdict.verdict == "inconclusive"
                && verdict.witness_op_ids.is_empty()
                && analysis.charges.expanded_states <= limits.expanded_states
        }
        outcome if mode >= 2 => {
            let mut order = (0..ops.len()).collect::<Vec<_>>();
            let possible = oracle(ops, &mut order, 0);
            if possible {
                outcome == "legal_order"
                    && verdict.verdict == "satisfied"
                    && witness(&verdict.witness_op_ids).is_ok_and(|order| legal(ops, &order))
            } else {
                outcome == "no_legal_order" && verdict.verdict == "violated"
            }
        }
        _ => false,
    }
}

#[test]
#[ignore = "collects CPU-hour qualification evidence"]
fn fuzz_verdict_transitions() -> Result<(), Box<dyn std::error::Error>> {
    run("verdict_transitions", |seed| {
        let mut ops = generated(seed);
        let mode = seed % 8;
        let passes = |ops: &[Operation]| {
            matches!(
                std::panic::catch_unwind(|| state_check(ops, mode)),
                Ok(true)
            )
        };
        if passes(&ops) {
            return Ok(());
        }
        let mut index = 0;
        while index < ops.len() && ops.len() > 1 {
            let mut reduced = ops.clone();
            reduced.remove(index);
            if passes(&reduced) {
                index += 1;
            } else {
                ops = reduced;
            }
        }
        Err(state_input(&ops, mode))
    })
}
