use std::{cell::Cell, env, fs, path::PathBuf, process::Command, time::Instant};

use serde_json::json;

use crate::{
    FailureCode, Store, digest, impact,
    parser::{self, LanguageKind},
};

#[test]
#[ignore = "uses the full sealed qualification fixture"]
fn cancel_large_traversal() -> Result<(), String> {
    let state = env::var_os("ALCHEMY_ENTROPY_CANCEL_STATE")
        .map(PathBuf::from)
        .ok_or("missing scratch store")?;
    let store = Store::open(&state, "lab").map_err(|error| format!("{error:?}"))?;
    let polls = Cell::new(0);
    let triggered = Cell::new(None);
    let cancelled = || {
        polls.set(polls.get() + 1);
        // A 40,000-edge reverse map is built first. Poll 80 occurs in its traversal.
        if polls.get() == 80 {
            triggered.set(Some(Instant::now()));
        }
        triggered.get().is_some()
    };
    let result = impact(&store, "edit0", &cancelled);
    let elapsed = triggered
        .get()
        .ok_or("traversal completed before cancellation")?
        .elapsed();
    assert_eq!(result, Err(FailureCode::Cancelled));
    assert!(elapsed.as_secs_f64() <= 2.0);
    assert!(!state.join("lab/.publishing").exists());
    assert_eq!(polls.get(), 80);
    println!(
        "{}",
        json!({"cancel_delay_ms": elapsed.as_secs_f64() * 1000.0, "callback_poll": polls.get()})
    );
    Ok(())
}

const SEED: u64 = 8_496_051;
const RUST: &[u8] =
    b"use crate::store;\npub fn decide(x: u32) -> bool { crate::store::ready() && x > 0 }";
const ELIXIR: &[u8] = b"defmodule Inventory.Worker do\n  alias Inventory.Store\n  def run(x) when x > 0, do: Store.reserve(x)\nend\n";
const DIFF: &[u8] = include_bytes!("../../../examples/duplication/diff-1.json");

struct Generator(u64);

impl Generator {
    fn index(&mut self, length: usize) -> usize {
        self.0 ^= self.0 << 13;
        self.0 ^= self.0 >> 7;
        self.0 ^= self.0 << 17;
        (self.0 % length as u64) as usize
    }

    fn mutation(&mut self, example: &[u8]) -> Vec<u8> {
        const TOKENS: &[&[u8]] = &[
            b"\0",
            b"\n",
            b"\"",
            b"\\u0000",
            b"[]",
            b"null",
            b"{}",
            b"//",
            b"def",
            b"../",
            b"::",
            b"%{}",
            b"if",
            b"999999999999999999999999",
            "é".as_bytes(),
            b"\xff",
        ];
        let mut input = example.to_vec();
        for _ in 0..=self.index(12) {
            let position = self.index(input.len() + 1);
            let length = self.index((input.len() - position).min(24) + 1);
            let token = TOKENS[self.index(TOKENS.len())];
            let operation = self.index(3);
            if operation == 0 {
                input.drain(position..position + length);
            } else if operation == 1 {
                input.splice(position..position, token.iter().copied());
            } else {
                input.splice(position..position + length, token.iter().copied());
            }
        }
        input
    }
}

fn cpu_ticks() -> Result<u64, String> {
    let data = fs::read_to_string("/proc/self/stat").map_err(|error| error.to_string())?;
    let (_, fields) = data.rsplit_once(") ").ok_or("invalid process statistics")?;
    fields
        .split_whitespace()
        .skip(11)
        .take(2)
        .map(|field| field.parse::<u64>().map_err(|error| error.to_string()))
        .try_fold(0, |sum, value| Ok(sum + value?))
}

fn detect(check: &impl Fn(usize, &[u8]) -> bool, case: usize, bytes: &[u8]) -> bool {
    !matches!(
        std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| check(case, bytes))),
        Ok(true)
    )
}

fn minimize(mut bytes: Vec<u8>, still_fails: impl Fn(&[u8]) -> bool) -> Vec<u8> {
    let mut length = bytes.len();
    while length > 0 {
        let mut offset = 0;
        while offset < bytes.len() {
            let end = (offset + length).min(bytes.len());
            let mut shorter = bytes.clone();
            shorter.drain(offset..end);
            if still_fails(&shorter) {
                bytes = shorter;
            } else {
                offset += length;
            }
        }
        length /= 2;
    }
    bytes
}

fn run(name: &str, examples: &[&[u8]], check: impl Fn(usize, &[u8]) -> bool) -> Result<(), String> {
    let output = env::var_os("ALCHEMY_ENTROPY_FUZZ_OUTPUT")
        .map(PathBuf::from)
        .ok_or("missing fuzz evidence path")?;
    let seconds = env::var("ALCHEMY_ENTROPY_FUZZ_SECONDS")
        .map_err(|error| error.to_string())?
        .parse::<u64>()
        .map_err(|error| error.to_string())?;
    let clock = Command::new("getconf")
        .arg("CLK_TCK")
        .output()
        .map_err(|error| error.to_string())?;
    assert!(clock.status.success());
    let ticks_per_second = String::from_utf8_lossy(&clock.stdout)
        .trim()
        .parse::<u64>()
        .map_err(|error| error.to_string())?;
    let start = cpu_ticks()?;
    let mut count = 0_u64;
    let mut random = Generator(SEED);
    let mut measured = 0;
    for (case, example) in examples.iter().enumerate() {
        assert!(check(case, example));
    }
    while measured < seconds * ticks_per_second {
        for _ in 0..1024 {
            let case = random.index(examples.len());
            let input = random.mutation(examples[case]);
            if detect(&check, case, &input) {
                fs::write(output.with_extension("failure"), &input)
                    .map_err(|error| error.to_string())?;
                let minimal = minimize(input, |bytes| detect(&check, case, bytes));
                fs::write(output.with_extension("minimal"), minimal)
                    .map_err(|error| error.to_string())?;
                return Err(format!(
                    "invalid outcome for {name}, seed {SEED}, input {count}, corpus entry {case}"
                ));
            }
            count += 1;
        }
        measured = cpu_ticks()? - start;
    }
    fs::write(
        &output,
        json!({
            "workload": name, "seed": SEED, "trials": count, "cpu_ticks": measured,
            "ticks_per_second": ticks_per_second, "minimum_seconds": seconds, "failures": 0
        })
        .to_string(),
    )
    .map_err(|error| error.to_string())
}

#[test]
#[ignore = "collects CPU-hour qualification evidence"]
fn source_parsers() -> Result<(), String> {
    run("source_parsers", &[RUST, ELIXIR], |kind, bytes| {
        let Ok(text) = std::str::from_utf8(bytes) else {
            return true;
        };
        let (language, path) = if kind == 0 {
            (LanguageKind::Rust, "src/worker.rs")
        } else {
            (LanguageKind::Elixir, "lib/worker.ex")
        };
        let signature = digest(bytes);
        let Ok(result) = parser::parse(language, path, text, &signature) else {
            return false;
        };
        let lines = text.lines().count().max(1);
        result.is_none_or(|parsed| {
            parser::valid_module(&parsed.module)
                && parsed
                    .additional_modules
                    .iter()
                    .all(|name| parser::valid_module(name))
                && parsed.references.iter().all(|reference| {
                    reference.source_id == signature
                        && (1..=lines).contains(&reference.line)
                        && (reference.line..=lines + 1).contains(&reference.end_line)
                })
        })
    })
}

#[test]
#[ignore = "collects CPU-hour qualification evidence"]
fn registered_diffs() -> Result<(), String> {
    let baseline: serde_json::Value =
        serde_json::from_slice(DIFF).map_err(|error| error.to_string())?;
    let payload = &baseline["payload"];
    let base = payload["base"].as_str().ok_or("missing base")?;
    let head = payload["head"].as_str().ok_or("missing head")?;
    let files: Vec<_> = payload["files"]
        .as_array()
        .ok_or("missing files")?
        .iter()
        .filter_map(serde_json::Value::as_str)
        .collect();
    assert!(alchemy_contracts::check_git_diff_delta(DIFF, base, head, &files).is_ok());
    run("registered_diffs", &[DIFF], |_, bytes| {
        if let Ok(identifier) = alchemy_contracts::check_git_diff_delta(bytes, base, head, &files) {
            let declared: serde_json::Value =
                serde_json::from_slice(bytes).map_or(serde_json::Value::Null, |raw| raw);
            declared["artifact_id"] == identifier
                && alchemy_contracts::check_git_diff_delta(bytes, "wrong_base", head, &files)
                    .is_err()
                && alchemy_contracts::check_git_diff_delta(bytes, base, head, &[]).is_err()
        } else {
            true
        }
    })
}
