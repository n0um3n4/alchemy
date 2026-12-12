use std::{
    fs::File,
    io::{self, Read},
    path::{Path, PathBuf},
    process::ExitCode,
};

use alchemy_artifact_store_probe::{Scope, Store, StoreError};
use alchemy_contracts::{Verdict, check_history_envelope, tool_failure::FailureCode};
use alchemy_mcp::{
    JsonObject, ToolServer, decode_args, opaque_id, private_directory, serve_stdio, unix_seconds,
    valid_id,
};
use serde::Deserialize;
use serde_json::{Value, json};

const MAX_BYTES: usize = 1024 * 1024;
const QUOTA: u32 = 16 * 1024 * 1024;
const GRANT_SECONDS: i64 = 24 * 60 * 60;
const TOOLS: &[(&str, &str)] = &[
    (
        "paradox_check",
        "Check one authorized reservation history and publish a verdict.",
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
        })
    }

    fn dispatch(
        &self,
        tool: &str,
        arguments: JsonObject,
        cancelled: &dyn Fn() -> bool,
    ) -> Result<Value, FailureCode> {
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
                    .publish_reservation_verdict(&id, &id, now, cancelled)
                    .map_err(store_failure)?;
                Ok(json!({"verdict_id": id, "model": verdict.model,
                          "verdict": verdict.verdict, "reason": verdict.reason}))
            }
            "paradox_explain" => {
                let args: ExplainArgs = decode_args(arguments)?;
                if !valid_id(&args.verdict_id) {
                    return Err(FailureCode::InvalidInput);
                }
                let (bytes, elapsed_ms) = store
                    .read_reservation_verdict(&scope, &args.verdict_id, now)
                    .map_err(store_failure)?;
                let envelope: Value = serde_json::from_slice(&bytes)
                    .map_err(|_| FailureCode::UnavailableReference)?;
                let verdict = &envelope["payload"];
                Ok(json!({
                    "verdict_id": args.verdict_id, "history_id": envelope["input_ids"][0],
                    "model": verdict["model"], "verdict": verdict["verdict"], "reason": verdict["reason"],
                    "witness_op_ids": verdict["witness_op_ids"],
                    "budget": {"expanded_states": 0, "scratch_bytes": 0, "elapsed_ms": elapsed_ms},
                    "verification": "count_committed_effects",
                }))
            }
            _ => Err(FailureCode::InvalidInput),
        }
    }

    fn import(&self, file: &Path) -> Result<Value, FailureCode> {
        let history = read_history(file)?;
        validate(&history)?;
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
    match check_history_envelope(bytes) {
        Ok((_, verdict)) => Ok(verdict),
        Err(_) => {
            let version = serde_json::from_slice::<Value>(bytes)
                .ok()
                .and_then(|header| header["schema_version"].as_u64());
            if version.is_some_and(|value| value != 1) {
                Err(FailureCode::UnsupportedSchema)
            } else {
                Err(FailureCode::InvalidInput)
            }
        }
    }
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
                    let handler = ToolServer::new(
                        "paradox",
                        TOOLS,
                        move |tool: &str, args: JsonObject, cancelled: &dyn Fn() -> bool| {
                            paradox.dispatch(tool, args, cancelled)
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
