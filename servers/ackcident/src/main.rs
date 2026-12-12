use std::{
    ffi::OsStr,
    fs, io,
    os::unix::fs::{DirBuilderExt, PermissionsExt},
    path::{Path, PathBuf},
    process::ExitCode,
};

use alchemy_artifact_store_probe::{Scope, Store};
use alchemy_contracts::tool_failure::FailureCode;
use alchemy_mcp::{JsonObject, ToolServer, decode_args, serve_stdio, valid_id};
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

use journal::{Admission, Journal, Run, now};
use lab::{DEADLINE_MS, Lab, REVISION, Scenario};

mod journal;
mod lab;

const ARTIFACT_QUOTA: u32 = 16 * 1024 * 1024;
const TOOLS: &[(&str, &str)] = &[
    (
        "ackcident_list_scenarios",
        "List the registered reservation schedules.",
    ),
    (
        "ackcident_run",
        "Start one synthetic reservation run in the configured local lab.",
    ),
    (
        "ackcident_status",
        "Read the state and evidence handles of an owned reservation run.",
    ),
];

#[derive(Clone)]
struct Coordinator {
    state: PathBuf,
    workspace: String,
    lab: Option<Lab>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct RunArgs {
    scenario: Scenario,
    variant: Variant,
    seed: f64,
    request_key: String,
    #[serde(default = "default_backend")]
    backend: String,
}

fn default_backend() -> String {
    "otp".into()
}

#[derive(Clone, Copy, Deserialize, serde::Serialize)]
#[serde(rename_all = "snake_case")]
enum Variant {
    Naive,
    Idempotent,
}

impl Variant {
    fn name(self) -> &'static str {
        match self {
            Self::Naive => "naive",
            Self::Idempotent => "idempotent",
        }
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct StatusArgs {
    run_id: String,
}

impl Coordinator {
    fn open(path: &Path, workspace: &str, lab: Option<Lab>) -> Result<Self, FailureCode> {
        if !valid_id(workspace) {
            return Err(FailureCode::InvalidInput);
        }
        if !path.exists() {
            fs::DirBuilder::new()
                .mode(0o700)
                .create(path)
                .map_err(|_| FailureCode::Internal)?;
        }
        let metadata = fs::symlink_metadata(path).map_err(|_| FailureCode::Internal)?;
        if !metadata.is_dir() || metadata.permissions().mode() & 0o077 != 0 {
            return Err(FailureCode::InvalidInput);
        }
        let state = fs::canonicalize(path).map_err(|_| FailureCode::Internal)?;
        Journal::open(&state.join("runs.sqlite"))?;
        Store::open(&state.join("artifacts.sqlite"), ARTIFACT_QUOTA)
            .map_err(|_| FailureCode::Internal)?;
        Ok(Self {
            state,
            workspace: workspace.into(),
            lab,
        })
    }

    fn dispatch(
        &self,
        name: &str,
        args: JsonObject,
        cancelled: &dyn Fn() -> bool,
    ) -> Result<Value, FailureCode> {
        match name {
            "ackcident_list_scenarios" if args.is_empty() => {
                let scenarios = Scenario::ALL.map(|scenario| {
                    json!({
                        "scenario": scenario.name(), "revision": REVISION,
                        "variants": ["naive", "idempotent"], "max_attempts": scenario.attempts(),
                        "deadline_ms": DEADLINE_MS,
                    })
                });
                Ok(json!({"scenarios": scenarios}))
            }
            "ackcident_run" => self.start(decode_args(args)?, cancelled),
            "ackcident_status" => {
                let args: StatusArgs = decode_args(args)?;
                if !valid_id(&args.run_id) {
                    return Err(FailureCode::InvalidInput);
                }
                let run = self.journal()?.status(&self.workspace, &args.run_id)?;
                serde_json::to_value(run).map_err(|_| FailureCode::Internal)
            }
            _ => Err(FailureCode::InvalidInput),
        }
    }

    fn start(&self, args: RunArgs, cancelled: &dyn Fn() -> bool) -> Result<Value, FailureCode> {
        if !valid_id(&args.request_key)
            || !(0.0..=f64::from(u32::MAX)).contains(&args.seed)
            || args.seed.fract() != 0.0
        {
            return Err(FailureCode::InvalidInput);
        }
        if args.backend != "otp" {
            return Err(FailureCode::UnavailableReference);
        }
        if cancelled() {
            return Err(FailureCode::Cancelled);
        }
        let normalized = serde_json::to_vec(&json!([
            REVISION,
            args.scenario,
            args.variant,
            args.seed as u32,
            "otp"
        ]))
        .map_err(|_| FailureCode::Internal)?;
        let digest = Sha256::digest(normalized).into();
        let available = self.lab.as_ref().is_some_and(Lab::available);
        match self.journal()?.admit(
            &self.workspace,
            &args.request_key,
            &digest,
            available,
            now()?,
        )? {
            Admission::Replay(run) => Ok(json!({"run_id": run.run_id, "state": run.state})),
            Admission::Start(id) => {
                let lab = self.lab.clone().ok_or(FailureCode::UnavailableReference)?;
                let worker = self.clone();
                let run_id = id.clone();
                tokio::task::spawn_blocking(move || {
                    if worker
                        .execute(&lab, &run_id, args.scenario, args.variant)
                        .is_err()
                    {
                        eprintln!("ackcident_run_reconciliation_failed");
                    }
                });
                Ok(json!({"run_id": id, "state": "admitted"}))
            }
        }
    }

    fn execute(
        &self,
        lab: &Lab,
        id: &str,
        scenario: Scenario,
        variant: Variant,
    ) -> Result<(), FailureCode> {
        let journal = self.journal()?;
        journal.transition(&self.workspace, id, "admitted", "running")?;
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(|_| FailureCode::Internal)?;
        let observation = runtime.block_on(lab.run(id, scenario, variant.name()));
        journal.transition(&self.workspace, id, "running", "reconciling")?;

        let mut run = Run {
            run_id: id.into(),
            state: "failed".into(),
            attempt_count: observation.attempt_count() as u32,
            history_id: None,
            trace_id: None,
        };
        let timestamp = now()?;
        let scope = Scope::new(&self.workspace, "ackcident").map_err(|_| FailureCode::Internal)?;
        let mut store = Store::open(&self.state.join("artifacts.sqlite"), ARTIFACT_QUOTA)
            .map_err(|_| FailureCode::Internal)?;
        if run.attempt_count > 0 {
            let history_id = format!("{id}_history");
            let history = serde_json::to_vec(&observation.history(id, &history_id))
                .map_err(|_| FailureCode::Internal)?;
            run.history_id = store.publish_history(&scope, &history, timestamp).ok();
        }
        let trace_id = format!("{id}_trace");
        if let Some(trace) = observation.trace(id, &trace_id) {
            let trace = serde_json::to_vec(&trace).map_err(|_| FailureCode::Internal)?;
            run.trace_id = store.publish_trace(&scope, &trace, timestamp).ok();
        }
        if observation.complete && run.history_id.is_some() && run.trace_id.is_some() {
            run.state = "completed".into();
        }
        journal.finish(&self.workspace, &run, timestamp)
    }

    fn journal(&self) -> Result<Journal, FailureCode> {
        Journal::open(&self.state.join("runs.sqlite"))
    }
}

async fn run() -> Result<ExitCode, FailureCode> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let [mode, state, workspace, rest @ ..] = args.as_slice() else {
        return Err(FailureCode::InvalidInput);
    };
    let workspace = workspace.to_str().ok_or(FailureCode::InvalidInput)?;
    let (lab, rest) = match rest {
        [flag, worker, socket, tail @ ..] if flag == "--lab" => {
            (Some(Lab::configured(worker.into(), socket.into())?), tail)
        }
        _ => (None, rest),
    };
    let coordinator = Coordinator::open(Path::new(state), workspace, lab)?;
    if mode == "stdio" && rest.is_empty() {
        let handler = ToolServer::new(
            "ackcident",
            TOOLS,
            move |name: &str, args: JsonObject, cancelled: &dyn Fn() -> bool| {
                coordinator.dispatch(name, args, cancelled)
            },
        )?;
        return Ok(serve_stdio(handler, "ackcident").await);
    }

    let (tool, args) = match (mode.to_str(), rest) {
        (Some("list"), []) => ("ackcident_list_scenarios", JsonObject::new()),
        (Some("run"), [args]) => ("ackcident_run", parse_json(args)?),
        (Some("status"), [args]) => ("ackcident_status", parse_json(args)?),
        _ => return Err(FailureCode::InvalidInput),
    };
    let value = coordinator.dispatch(tool, args, &|| false)?;
    serde_json::to_writer(io::stdout().lock(), &value).map_err(|_| FailureCode::Internal)?;
    println!();
    Ok(ExitCode::SUCCESS)
}

fn parse_json(args: &OsStr) -> Result<JsonObject, FailureCode> {
    let args = args.to_str().ok_or(FailureCode::InvalidInput)?;
    serde_json::from_str(args).map_err(|_| FailureCode::InvalidInput)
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
