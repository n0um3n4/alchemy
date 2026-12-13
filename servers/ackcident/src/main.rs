use std::{
    ffi::OsStr,
    fs,
    io::{self, Read},
    os::unix::fs::{DirBuilderExt, OpenOptionsExt, PermissionsExt},
    path::{Path, PathBuf},
    process::ExitCode,
    sync::{Arc, Mutex},
    time::{Duration, Instant},
};

use alchemy_artifact_store_probe::{Scope, Store};
use alchemy_contracts::tool_failure::FailureCode;
use alchemy_mcp::{JsonObject, ToolServer, decode_args, serve_stdio, valid_id};
use serde::Deserialize;
use serde_json::{Value, json};

use journal::{Admission, Journal, Run, RunKind, now};
use lab::{Backend, DEADLINE_MS, Diagnostics, Lab, Observation, Scenario};
use recipe::{REVISION, Recipe, Regression, Schedule, Variant};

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
    (
        "ackcident_minimize",
        "Test simpler registered schedules for a complete duplicate reservation.",
    ),
    (
        "ackcident_export_regression",
        "Export a pinned one-effect regression for a complete duplicate reservation.",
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

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ReduceArgs {
    run_id: String,
    request_key: String,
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
            "ackcident_minimize" => self.minimize(decode_args(args)?, cancelled),
            "ackcident_export_regression" => {
                let args: StatusArgs = decode_args(args)?;
                self.export(&args.run_id)
            }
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
                let journal = self.journal()?;
                let run = journal.status(&self.workspace, &args.run_id)?;
                if let Some(reduction) = journal.reduction(&self.workspace, &args.run_id)? {
                    return Ok(
                        json!({"run_id": run.run_id, "state": run.state, "reduction": reduction}),
                    );
                }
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
            RunKind::Experiment,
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
        self.admit(
            &args.request_key,
            digest,
            Some(recipe),
            cancelled,
            RunKind::Experiment,
        )
    }

    fn minimize(
        &self,
        args: ReduceArgs,
        cancelled: &dyn Fn() -> bool,
    ) -> Result<Value, FailureCode> {
        if !valid_id(&args.run_id) || !valid_id(&args.request_key) {
            return Err(FailureCode::InvalidInput);
        }
        let (recipe, effects) = self.confirmed_run(&args.run_id)?;
        if effects < 2 {
            return Err(FailureCode::NeedsReview);
        }
        let lab = self.lab.as_ref().ok_or(FailureCode::UnavailableReference)?;
        recipe.verify(&lab.worker_hash(recipe.schedule.backend)?)?;
        self.admit(
            &args.request_key,
            Schedule::reduction_fingerprint(&args.run_id)?,
            Some(recipe),
            cancelled,
            RunKind::Reduction(&args.run_id),
        )
    }

    fn confirmed_run(&self, id: &str) -> Result<(Recipe, u32), FailureCode> {
        let journal = self.journal()?;
        let run = journal.status(&self.workspace, id)?;
        if run.state != "completed" {
            return Err(FailureCode::NeedsReview);
        }
        let history = run.history_id.ok_or(FailureCode::NeedsReview)?;
        let scope = Scope::new(&self.workspace, "ackcident").map_err(|_| FailureCode::Internal)?;
        let store = Store::open(&self.state.join("artifacts.sqlite"), ARTIFACT_QUOTA)
            .map_err(|_| FailureCode::Internal)?;
        let published = store
            .read_history(&scope, &history, now()?)
            .map_err(|_| FailureCode::UnavailableReference)?;
        alchemy_contracts::check_history_envelope(&published)
            .map_err(|_| FailureCode::NeedsReview)?;
        let evidence: Value =
            serde_json::from_slice(&published).map_err(|_| FailureCode::NeedsReview)?;
        let operations = evidence["payload"]["operations"]
            .as_array()
            .ok_or(FailureCode::NeedsReview)?;
        if evidence["run_id"] != id || evidence["payload"]["complete"] != true {
            return Err(FailureCode::NeedsReview);
        }
        let effects = operations.iter().try_fold(0_u32, |sum, operation| {
            let delta = operation["result"]
                .as_u64()
                .ok_or(FailureCode::NeedsReview)?;
            Ok::<u32, FailureCode>(
                sum + u32::try_from(delta).map_err(|_| FailureCode::NeedsReview)?,
            )
        })?;
        Ok((journal.recipe(&self.workspace, id)?, effects))
    }

    fn export(&self, id: &str) -> Result<Value, FailureCode> {
        if !valid_id(id) {
            return Err(FailureCode::InvalidInput);
        }
        let journal = self.journal()?;
        let reduction = journal.reduction(&self.workspace, id)?;
        if reduction.is_some() && journal.status(&self.workspace, id)?.state != "completed" {
            return Err(FailureCode::NeedsReview);
        }
        let target = reduction
            .as_ref()
            .map_or(id, |entry| entry.best_run_id.as_str());
        let (recipe, effects) = self.confirmed_run(target)?;
        if effects < 2 {
            return Err(FailureCode::NeedsReview);
        }
        serde_json::to_value(recipe.regression()?).map_err(|_| FailureCode::Internal)
    }

    fn admit(
        &self,
        key: &str,
        digest: [u8; 32],
        recipe: Option<Recipe>,
        cancelled: &dyn Fn() -> bool,
        kind: RunKind<'_>,
    ) -> Result<Value, FailureCode> {
        let owner = self
            .ownership
            .as_ref()
            .ok_or(FailureCode::UnavailableReference)?;
        let accepting = owner.accepting.lock().map_err(|_| FailureCode::Internal)?;
        if !*accepting || cancelled() {
            return Err(FailureCode::Cancelled);
        }
        let reduction_source = match kind {
            RunKind::Reduction(source) => Some(source.to_owned()),
            _ => None,
        };
        match self
            .journal()?
            .admit(&self.workspace, key, &digest, recipe.as_ref(), now()?, kind)?
        {
            Admission::Replay(run) => Ok(json!({"run_id": run.run_id, "state": run.state})),
            Admission::Start(id) => {
                let lab = self.lab.clone().ok_or(FailureCode::UnavailableReference)?;
                let recipe = recipe.ok_or(FailureCode::Internal)?;
                let worker = self.clone();
                let run_id = id.clone();
                tokio::task::spawn_blocking(move || {
                    let outcome = match reduction_source {
                        Some(source) => worker.reduce(&lab, &run_id, &recipe, source),
                        None => worker.execute(&lab, &run_id, &recipe),
                    };
                    if outcome.is_err() {
                        eprintln!("ackcident_run_reconciliation_failed");
                    }
                });
                Ok(json!({"run_id": id, "state": "admitted"}))
            }
        }
    }

    fn execute(&self, lab: &Lab, id: &str, recipe: &Recipe) -> Result<(), FailureCode> {
        let journal = Journal::open_worker(&self.state.join("runs.sqlite"))?;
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

    fn reduce(
        &self,
        lab: &Lab,
        id: &str,
        recipe: &Recipe,
        mut best: String,
    ) -> Result<(), FailureCode> {
        let journal = Journal::open_worker(&self.state.join("runs.sqlite"))?;
        journal.transition(&self.workspace, id, "admitted", "running")?;
        let started = Instant::now();
        let mut scenario = recipe.schedule.scenario;
        let mut trials = 0;
        let mut exhausted = false;
        let mut reconciled = true;
        'search: loop {
            for candidate in scenario.simplifications() {
                if journal.cancel_requested(&self.workspace, id)? {
                    break 'search;
                }
                if trials == 8 || started.elapsed() >= Duration::from_secs(210) {
                    exhausted = true;
                    break 'search;
                }
                let schedule = Schedule {
                    scenario: *candidate,
                    ..recipe.schedule
                };
                let poll = self.trial(lab, id, Recipe::pin(schedule, recipe.worker_sha256.clone()));
                let child = match poll {
                    Ok(child) => child,
                    Err(FailureCode::Busy) => {
                        exhausted = true;
                        break 'search;
                    }
                    Err(FailureCode::Cancelled) => break 'search,
                    Err(error) => return Err(error),
                };
                trials += 1;
                let effects = match self.confirmed_run(&child) {
                    Ok((_, effects)) => effects,
                    Err(_) => {
                        reconciled = false;
                        break 'search;
                    }
                };
                if effects >= 2 {
                    best = child;
                    scenario = *candidate;
                    journal.update_reduction(&self.workspace, id, &best, trials, false)?;
                    continue 'search;
                }
                journal.update_reduction(&self.workspace, id, &best, trials, false)?;
            }
            break;
        }
        journal.update_reduction(&self.workspace, id, &best, trials, exhausted)?;
        journal.transition(&self.workspace, id, "running", "reconciling")?;
        journal.finish(
            &self.workspace,
            &Run {
                run_id: id.into(),
                state: if reconciled { "completed" } else { "failed" }.into(),
                attempt_count: 0,
                history_id: None,
                trace_id: None,
            },
            now()?,
            false,
            &Diagnostics::default(),
        )
    }

    fn trial(&self, lab: &Lab, parent: &str, recipe: Recipe) -> Result<String, FailureCode> {
        let key = alchemy_mcp::opaque_id()?;
        let digest = recipe.schedule.fingerprint(None)?;
        let admitted = self.journal()?.admit(
            &self.workspace,
            &key,
            &digest,
            Some(&recipe),
            now()?,
            RunKind::Trial(parent),
        )?;
        let Admission::Start(id) = admitted else {
            return Err(FailureCode::Conflict);
        };
        self.execute(lab, &id, &recipe)?;
        Ok(id)
    }

    async fn verify_regression(&self, file: &Path) -> Result<Value, FailureCode> {
        let mut bytes = Vec::new();
        fs::File::open(file)
            .and_then(|file| file.take(8193).read_to_end(&mut bytes))
            .map_err(|_| FailureCode::UnavailableReference)?;
        if bytes.len() > 8192 {
            return Err(FailureCode::InvalidInput);
        }
        let manifest: Regression =
            serde_json::from_slice(&bytes).map_err(|_| FailureCode::InvalidInput)?;
        let schedule = manifest.schedule()?;
        let lab = self.lab.as_ref().ok_or(FailureCode::UnavailableReference)?;
        let recipe = Recipe::pin(schedule, lab.worker_hash(schedule.backend)?);
        let key = alchemy_mcp::opaque_id()?;
        let request = self.admit(
            &key,
            schedule.fingerprint(None)?,
            Some(recipe),
            &|| false,
            RunKind::Experiment,
        )?;
        let id = request["run_id"].as_str().ok_or(FailureCode::Internal)?;
        let journal = self.journal()?;
        let cutoff = Instant::now() + Duration::from_millis(DEADLINE_MS + 5_000);
        while Instant::now() < cutoff {
            let run = journal.status(&self.workspace, id)?;
            match run.state.as_str() {
                "completed" => {
                    let (_, effects) = self.confirmed_run(id)?;
                    return if effects == 1 {
                        Ok(json!({"run_id": id, "effects": effects}))
                    } else {
                        Err(FailureCode::NeedsReview)
                    };
                }
                "failed" | "cancelled" => return Err(FailureCode::NeedsReview),
                _ => tokio::time::sleep(Duration::from_millis(50)).await,
            }
        }
        journal.request_cancel(&self.workspace, id)?;
        Err(FailureCode::Deadline)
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
    let launches = matches!(
        mode.to_str(),
        Some("stdio" | "run" | "replay" | "minimize" | "verify-regression")
    );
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
        (Some("minimize"), [args]) => {
            coordinator.dispatch("ackcident_minimize", parse_json(args)?, &|| false)?
        }
        (Some("export-regression"), [args]) => {
            coordinator.dispatch("ackcident_export_regression", parse_json(args)?, &|| false)?
        }
        (Some("verify-regression"), [file]) => {
            coordinator.verify_regression(Path::new(file)).await?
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
