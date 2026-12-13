use std::{
    fs::File,
    io::{self, Read},
    path::{Path, PathBuf},
    process::ExitCode,
};

use alchemy_artifact_store_probe::{Scope, Store, StoreError};
use alchemy_contracts::{
    RegisterLimits, Verdict, check_history_envelope, check_register_history_envelope,
    register_history_id, tool_failure::FailureCode,
};
use alchemy_mcp::{
    JsonObject, ToolServer, decode_args, opaque_id, private_directory, serve_stdio, unix_seconds,
    valid_id,
};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::sync::Semaphore;

const MAX_BYTES: usize = 1024 * 1024;
const QUOTA: u32 = 16 * 1024 * 1024;
const GRANT_SECONDS: i64 = 24 * 60 * 60;
const MAX_CONCURRENT: usize = 4;
const TOOLS: &[(&str, &str)] = &[
    (
        "paradox_check",
        "Check one authorized reservation or register history and publish a verdict.",
    ),
    (
        "paradox_explain",
        "Read a verdict, its input and its independent witness.",
    ),
];

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CheckArgs {
    history_id: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ExplainArgs {
    verdict_id: String,
}

struct Paradox {
    path: PathBuf,
    workspace: String,
    permits: Semaphore,
    limits: RegisterLimits,
}

impl Paradox {
    fn open(directory: &Path, workspace: &str) -> Result<Self, FailureCode> {
        if !valid_id(workspace) {
            return Err(FailureCode::InvalidInput);
        }
        let path = private_directory(directory)?.join("artifacts.sqlite");
        Store::open(&path, QUOTA).map_err(store_failure)?;
        Ok(Self {
            path,
            workspace: workspace.into(),
            permits: Semaphore::new(MAX_CONCURRENT),
            limits: RegisterLimits::default(),
        })
    }

    fn dispatch(
        &self,
        tool: &str,
        arguments: JsonObject,
        build_sha256: &str,
        cancelled: &dyn Fn() -> bool,
    ) -> Result<Value, FailureCode> {
        let _permit = if tool == "paradox_check" {
            Some(self.permits.try_acquire().map_err(|_| FailureCode::Busy)?)
        } else {
            None
        };
        let scope = Scope::new(&self.workspace, "paradox").map_err(store_failure)?;
        let store = Store::open(&self.path, QUOTA).map_err(store_failure)?;
        let now = unix_seconds()?;
        match tool {
            "paradox_check" => {
                let args: CheckArgs = decode_args(arguments)?;
                if !valid_id(&args.history_id) {
                    return Err(FailureCode::InvalidInput);
                }
                let lease = store
                    .lease_history(&scope, &args.history_id, now)
                    .map_err(store_failure)?;
                let id = opaque_id()?;
                let verdict = lease
                    .publish_paradox_verdict(
                        &id,
                        &id,
                        build_sha256,
                        self.limits,
                        &|| unix_seconds().map_err(|_| StoreError::Storage),
                        cancelled,
                    )
                    .map_err(store_failure)?;
                Ok(json!({"verdict_id": id, "model": verdict.model,
                          "verdict": verdict.verdict, "reason": verdict.reason}))
            }
            "paradox_explain" => {
                let args: ExplainArgs = decode_args(arguments)?;
                if !valid_id(&args.verdict_id) {
                    return Err(FailureCode::InvalidInput);
                }
                let (bytes, charges) = store
                    .read_paradox_verdict(&scope, &args.verdict_id, now)
                    .map_err(store_failure)?;
                let envelope: Value = serde_json::from_slice(&bytes)
                    .map_err(|_| FailureCode::UnavailableReference)?;
                let verdict = &envelope["payload"];
                let verification = if verdict["model"] == "register_v1" {
                    "verify_register_history"
                } else {
                    "count_committed_effects"
                };
                Ok(json!({
                    "verdict_id": args.verdict_id, "history_id": envelope["input_ids"][0],
                    "model": verdict["model"], "verdict": verdict["verdict"], "reason": verdict["reason"],
                    "witness_op_ids": verdict["witness_op_ids"],
                    "budget": charges,
                    "verification": verification,
                }))
            }
            _ => Err(FailureCode::InvalidInput),
        }
    }

    fn import(&self, file: &Path) -> Result<Value, FailureCode> {
        let history = read_history(file)?;
        check_history_envelope(&history)
            .map(|(id, _)| id)
            .or_else(|_| register_history_id(&history))
            .map_err(|_| invalid_history(&history))?;
        let owner = Scope::new(&self.workspace, "ackcident").map_err(store_failure)?;
        let mut store = Store::open(&self.path, QUOTA).map_err(store_failure)?;
        let id = store
            .publish_history(&owner, &history, unix_seconds()?)
            .map_err(store_failure)?;
        Ok(json!({"history_id": id}))
    }

    fn access(&self, id: &str, grant: bool) -> Result<Value, FailureCode> {
        if !valid_id(id) {
            return Err(FailureCode::InvalidInput);
        }
        let owner = Scope::new(&self.workspace, "ackcident").map_err(store_failure)?;
        let reader = Scope::new(&self.workspace, "paradox").map_err(store_failure)?;
        let store = Store::open(&self.path, QUOTA).map_err(store_failure)?;
        if grant {
            let now = unix_seconds()?;
            store
                .grant_read(&owner, &reader, id, now, now + GRANT_SECONDS)
                .map_err(store_failure)?;
        } else {
            store
                .revoke_read(&owner, &reader, id)
                .map_err(store_failure)?;
        }
        Ok(json!({"history_id": id, "granted": grant}))
    }
}

fn read_history(path: &Path) -> Result<Vec<u8>, FailureCode> {
    let mut bytes = Vec::new();
    File::open(path)
        .and_then(|file| file.take(MAX_BYTES as u64 + 1).read_to_end(&mut bytes))
        .map_err(|_| FailureCode::UnavailableReference)?;
    if bytes.len() > MAX_BYTES {
        return Err(FailureCode::InvalidInput);
    }
    Ok(bytes)
}

fn validate(bytes: &[u8]) -> Result<Verdict, FailureCode> {
    if let Ok((_, verdict)) = check_history_envelope(bytes) {
        return Ok(verdict);
    }
    check_register_history_envelope(bytes, RegisterLimits::default(), &|| false)
        .map(|result| result.verdict)
        .map_err(|_| invalid_history(bytes))
}

fn invalid_history(bytes: &[u8]) -> FailureCode {
    let version = serde_json::from_slice::<Value>(bytes)
        .ok()
        .and_then(|header| header["schema_version"].as_u64());
    if version.is_some_and(|value| value != 1) {
        FailureCode::UnsupportedSchema
    } else {
        FailureCode::InvalidInput
    }
}

fn build_identity() -> Result<String, FailureCode> {
    let mut file = File::open("/proc/self/exe").map_err(|_| FailureCode::Internal)?;
    let mut digest = Sha256::new();
    let mut buffer = [0; 16 * 1024];
    loop {
        let size = file.read(&mut buffer).map_err(|_| FailureCode::Internal)?;
        if size == 0 {
            break;
        }
        digest.update(&buffer[..size]);
    }
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut encoded = String::with_capacity(64);
    for byte in digest.finalize() {
        encoded.push(char::from(HEX[usize::from(byte >> 4)]));
        encoded.push(char::from(HEX[usize::from(byte & 15)]));
    }
    Ok(encoded)
}

fn store_failure(error: StoreError) -> FailureCode {
    match error {
        StoreError::InvalidArtifact | StoreError::InvalidScope => FailureCode::InvalidInput,
        StoreError::Unavailable => FailureCode::UnavailableReference,
        StoreError::DuplicateId => FailureCode::Conflict,
        StoreError::QuotaExceeded => FailureCode::Busy,
        StoreError::Cancelled => FailureCode::Cancelled,
        StoreError::Storage | StoreError::InvalidLimits => FailureCode::Internal,
    }
}

async fn run() -> Result<ExitCode, FailureCode> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let value = match args.as_slice() {
        [mode, file] if mode == "analyze" => {
            serde_json::to_value(validate(&read_history(Path::new(file))?)?)
                .map_err(|_| FailureCode::Internal)?
        }
        [mode, directory, workspace, tail @ ..] => {
            let workspace = workspace.to_str().ok_or(FailureCode::InvalidInput)?;
            let paradox = Paradox::open(Path::new(directory), workspace)?;
            match (mode.to_str(), tail) {
                (Some("stdio"), []) => {
                    let build_sha256 = build_identity()?;
                    let handler = ToolServer::with_concurrency(
                        "paradox",
                        TOOLS,
                        MAX_CONCURRENT,
                        move |tool: &str, args: JsonObject, cancelled: &dyn Fn() -> bool| {
                            paradox.dispatch(tool, args, &build_sha256, cancelled)
                        },
                    )?;
                    return Ok(serve_stdio(handler, "paradox").await);
                }
                (Some("import"), [file]) => paradox.import(Path::new(file))?,
                (Some(mode @ ("grant" | "revoke")), [id]) => paradox.access(
                    id.to_str().ok_or(FailureCode::InvalidInput)?,
                    mode == "grant",
                )?,
                _ => return Err(FailureCode::InvalidInput),
            }
        }
        _ => return Err(FailureCode::InvalidInput),
    };
    serde_json::to_writer(io::stdout().lock(), &value).map_err(|_| FailureCode::Internal)?;
    println!();
    Ok(ExitCode::SUCCESS)
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    match run().await {
        Ok(code) => code,
        Err(code) => {
            let _ = alchemy_mcp::tool_failure(code);
            ExitCode::FAILURE
        }
    }
}

#[cfg(test)]
mod qualification;

#[cfg(test)]
mod tests {
    use std::{cell::Cell, time::Duration};

    use super::*;

    #[test]
    fn bounded_checks_release_the_live_execution_permit() -> Result<(), String> {
        let temporary = tempfile::tempdir().map_err(|error| error.to_string())?;
        let state = temporary.path().join("store");
        let file = temporary.path().join("register.json");
        std::fs::write(
            &file,
            json!({
                "schema_version": 1, "kind": "history", "producer": "ackcident",
                "artifact_id": "test_history", "run_id": "test_run",
                "payload": {"model": "register_v1", "complete": true, "operations": [
                    {"op_id": "op_a", "client_id": "a", "key": "r", "action": "write",
                     "start_tick": 1, "end_tick": 4, "outcome": "committed", "value": 5, "result": null},
                    {"op_id": "op_b", "client_id": "b", "key": "r", "action": "read",
                     "start_tick": 2, "end_tick": 3, "outcome": "committed", "value": null, "result": 0}
                ]}
            })
            .to_string(),
        )
        .map_err(|error| error.to_string())?;
        let describe = |failure| format!("{failure:?}");
        let mut paradox = Paradox::open(&state, "test").map_err(describe)?;
        paradox.import(&file).map_err(describe)?;
        paradox.access("test_history", true).map_err(describe)?;
        let arguments = || JsonObject::from_iter([("history_id".into(), json!("test_history"))]);
        let build = "0".repeat(64);
        let all_permits = paradox
            .permits
            .try_acquire_many(4)
            .map_err(|error| error.to_string())?;
        assert!(matches!(
            paradox.dispatch("paradox_check", arguments(), &build, &|| false),
            Err(FailureCode::Busy)
        ));
        drop(all_permits);

        let defaults = RegisterLimits::default();
        for limits in [
            RegisterLimits {
                expanded_states: 1,
                ..defaults
            },
            RegisterLimits {
                scratch_bytes: 16,
                ..defaults
            },
            RegisterLimits {
                elapsed: Duration::ZERO,
                ..defaults
            },
        ] {
            paradox.limits = limits;
            let result = paradox
                .dispatch("paradox_check", arguments(), &build, &|| false)
                .map_err(describe)?;
            assert_eq!(result["verdict"], "inconclusive");
            assert_eq!(result["reason"], "budget_exhausted");
            assert_eq!(paradox.permits.available_permits(), 4);
        }
        paradox.limits = defaults;
        let checks = Cell::new(0);
        let cancelled = || {
            checks.set(checks.get() + 1);
            checks.get() >= 4
        };
        assert!(matches!(
            paradox.dispatch("paradox_check", arguments(), &build, &cancelled),
            Err(FailureCode::Cancelled)
        ));
        assert_eq!(checks.get(), 4);
        assert_eq!(paradox.permits.available_permits(), 4);
        let result = paradox
            .dispatch("paradox_check", arguments(), &build, &|| false)
            .map_err(describe)?;
        assert_eq!(result["verdict"], "satisfied");
        Ok(())
    }
}
