use std::{
    ffi::OsStr,
    fs, io,
    os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    process::ExitCode,
    sync::{Arc, Mutex},
};

use alchemy_artifact_store_probe::{Scope, Store};
use alchemy_contracts::tool_failure::FailureCode;
use alchemy_mcp::{JsonObject, ToolServer, decode_args, serve_stdio, valid_id};
use serde::Deserialize;
use serde_json::{Value, json};

use journal::{Admission, Journal, Run, now};
use lab::{Backend, DEADLINE_MS, Lab, Observation, Scenario};
use recipe::{REVISION, Recipe, Schedule, Variant};

mod journal;
mod lab;
mod recipe;

const ARTIFACT_QUOTA: u32 = 16 * 1024 * 1024;
const TOOLS: &[(&str, &str)] = &[
    (
        "ackcident_cancel",
        "Request cancellation of an owned reservation run.",
    ),
    (
        "ackcident_list_scenarios",
        "List the registered reservation schedules.",
    ),
    (
        "ackcident_run",
        "Start one synthetic reservation run in the configured local lab.",
    ),
    (
        "ackcident_replay",
        "Run the saved reservation schedule with the selected worker variant.",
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
    ownership: Option<Arc<Ownership>>,
}

struct Ownership {
    _lock: fs::File,
    accepting: Mutex<bool>,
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

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReplayArgs {
    run_id: String,
    variant: Variant,
    request_key: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct StatusArgs {
    run_id: String,
}

impl Coordinator {
    fn open(
        path: &Path,
        workspace: &str,
        lab: Option<Lab>,
        launches: bool,
    ) -> Result<Self, FailureCode> {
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
        let ownership = if launches {
            Some(Arc::new(Ownership {
                _lock: claim_state(&state)?,
                accepting: Mutex::new(true),
            }))
        } else {
            None
        };
        let journal = Journal::open(&state.join("runs.sqlite"))?;
        if ownership.is_some() {
            journal.recover(now()?)?;
        }
        Store::open(&state.join("artifacts.sqlite"), ARTIFACT_QUOTA)
            .map_err(|_| FailureCode::Internal)?;
        Ok(Self {
            state,
            workspace: workspace.into(),
            lab,
            ownership,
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
            "ackcident_replay" => self.replay(decode_args(args)?, cancelled),
            "ackcident_cancel" => {
                let args: StatusArgs = decode_args(args)?;
                if !valid_id(&args.run_id) {
                    return Err(FailureCode::InvalidInput);
                }
                let run = self
                    .journal()?
                    .request_cancel(&self.workspace, &args.run_id)?;
                Ok(json!({"run_id": run.run_id, "state": run.state}))
            }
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
        let schedule = Schedule {
            scenario: args.scenario,
            variant: args.variant,
            seed: args.seed as u32,
            backend: Backend::parse(&args.backend)?,
        };
        if cancelled() {
            return Err(FailureCode::Cancelled);
        }
        let recipe = self
            .lab
            .as_ref()
            .and_then(|lab| lab.worker_hash(schedule.backend).ok())
            .map(|worker| Recipe::pin(schedule, worker));
        self.admit(
            &args.request_key,
            schedule.fingerprint(None)?,
            recipe,
            cancelled,
        )
    }

    fn replay(&self, args: ReplayArgs, cancelled: &dyn Fn() -> bool) -> Result<Value, FailureCode> {
        if !valid_id(&args.run_id) || !valid_id(&args.request_key) {
            return Err(FailureCode::InvalidInput);
        }
        if cancelled() {
            return Err(FailureCode::Cancelled);
        }
        let mut recipe = self.journal()?.recipe(&self.workspace, &args.run_id)?;
        let lab = self.lab.as_ref().ok_or(FailureCode::UnavailableReference)?;
        recipe.verify(&lab.worker_hash(recipe.schedule.backend)?)?;
        recipe.schedule.variant = args.variant;
        recipe.replay_of = Some(args.run_id);
        let digest = recipe.schedule.fingerprint(recipe.replay_of.as_deref())?;
        self.admit(&args.request_key, digest, Some(recipe), cancelled)
    }

    fn admit(
        &self,
        key: &str,
        digest: [u8; 32],
        recipe: Option<Recipe>,
        cancelled: &dyn Fn() -> bool,
    ) -> Result<Value, FailureCode> {
        let owner = self
            .ownership
            .as_ref()
            .ok_or(FailureCode::UnavailableReference)?;
        let accepting = owner.accepting.lock().map_err(|_| FailureCode::Internal)?;
        if !*accepting || cancelled() {
            return Err(FailureCode::Cancelled);
        }
        match self
            .journal()?
            .admit(&self.workspace, key, &digest, recipe.as_ref(), now()?)?
        {
            Admission::Replay(run) => Ok(json!({"run_id": run.run_id, "state": run.state})),
            Admission::Start(id) => {
                let lab = self.lab.clone().ok_or(FailureCode::UnavailableReference)?;
                let recipe = recipe.ok_or(FailureCode::Internal)?;
                let worker = self.clone();
                let run_id = id.clone();
                tokio::task::spawn_blocking(move || {
                    if worker.execute(&lab, &run_id, &recipe).is_err() {
                        eprintln!("ackcident_run_reconciliation_failed");
                    }
                });
                Ok(json!({"run_id": id, "state": "admitted"}))
            }
        }
    }

    fn execute(&self, lab: &Lab, id: &str, recipe: &Recipe) -> Result<(), FailureCode> {
        let journal = self.journal()?;
        journal.transition(&self.workspace, id, "admitted", "running")?;
        let runtime = tokio::runtime::Builder::new_current_thread()
            .enable_all()
            .build()
            .map_err(|_| FailureCode::Internal)?;
        let schedule = recipe.schedule;
        let observation = if lab
            .worker_hash(schedule.backend)
            .and_then(|digest| recipe.verify(&digest))
            .is_ok()
        {
            let cancelled = || {
                journal
                    .cancel_requested(&self.workspace, id)
                    .unwrap_or(true)
            };
            runtime.block_on(lab.run(
                id,
                schedule.scenario,
                schedule.variant.name(),
                schedule.backend,
                &cancelled,
            ))
        } else {
            Observation::decode(&[], schedule.scenario, false)
        };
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
        journal.finish(
            &self.workspace,
            &run,
            timestamp,
            observation.deadline,
            &observation.diagnostics,
        )
    }

    fn journal(&self) -> Result<Journal, FailureCode> {
        Journal::open(&self.state.join("runs.sqlite"))
    }

    fn shutdown(&self) -> Result<(), FailureCode> {
        let owner = self.ownership.as_ref().ok_or(FailureCode::Internal)?;
        let mut accepting = owner.accepting.lock().map_err(|_| FailureCode::Internal)?;
        *accepting = false;
        self.journal()?.request_shutdown()
    }
}

fn claim_state(state: &Path) -> Result<fs::File, FailureCode> {
    let lock = fs::OpenOptions::new()
        .read(true)
        .write(true)
        .create(true)
        .truncate(false)
        .mode(0o600)
        .open(state.join("controller.lock"))
        .map_err(|_| FailureCode::Internal)?;
    match lock.try_lock() {
        Ok(()) => Ok(lock),
        Err(fs::TryLockError::WouldBlock) => Err(FailureCode::Busy),
        Err(_) => Err(FailureCode::Internal),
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
            let (port, tail) = match tail {
                [flag, port, remaining @ ..] if flag == "--rabbitmq" => {
                    let port = port
                        .to_str()
                        .and_then(|value| value.parse::<u16>().ok())
                        .filter(|port| *port >= 1024)
                        .ok_or(FailureCode::InvalidInput)?;
                    (Some(port), remaining)
                }
                _ => (None, tail),
            };
            (
                Some(Lab::configured(worker.into(), socket.into(), port)?),
                tail,
            )
        }
        _ => (None, rest),
    };
    let launches = matches!(mode.to_str(), Some("stdio" | "run" | "replay"));
    let coordinator = Coordinator::open(Path::new(state), workspace, lab, launches)?;
    if mode == "stdio" && rest.is_empty() {
        let service = coordinator.clone();
        let handler = ToolServer::new(
            "ackcident",
            TOOLS,
            move |name: &str, args: JsonObject, cancelled: &dyn Fn() -> bool| {
                service.dispatch(name, args, cancelled)
            },
        )?;
        let exit = serve_stdio(handler, "ackcident").await;
        coordinator.shutdown()?;
        return Ok(exit);
    }

    let value = match (mode.to_str(), rest) {
        (Some("list"), []) => {
            coordinator.dispatch("ackcident_list_scenarios", JsonObject::new(), &|| false)?
        }
        (Some("run"), [args]) => {
            coordinator.dispatch("ackcident_run", parse_json(args)?, &|| false)?
        }
        (Some("replay"), [args]) => {
            coordinator.dispatch("ackcident_replay", parse_json(args)?, &|| false)?
        }
        (Some("cancel"), [args]) => {
            coordinator.dispatch("ackcident_cancel", parse_json(args)?, &|| false)?
        }
        (Some("status"), [args]) => {
            coordinator.dispatch("ackcident_status", parse_json(args)?, &|| false)?
        }
        (Some("metrics"), []) => serde_json::to_value(coordinator.journal()?.metrics(workspace)?)
            .map_err(|_| FailureCode::Internal)?,
        _ => return Err(FailureCode::InvalidInput),
    };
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
