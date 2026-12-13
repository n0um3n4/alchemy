use std::{collections::BTreeSet, io, path::Path, process::ExitCode};

use alchemy_contracts::{
    MAX_ENTROPY_ARTIFACT_ENTRIES, MAX_ENVELOPE_BYTES, tool_failure::FailureCode,
};
use alchemy_mcp::{JsonObject, ToolServer, decode_args, opaque_id, serve_stdio};
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

mod branching;
mod coupling;
mod drift;
mod graph;
mod parser;
mod snapshot;
mod store;

#[cfg(test)]
mod fuzz_workload;

use snapshot::{GraphView, Snapshot, Source};
use store::{Kind, Store};

const MAX_CONCURRENT: usize = 4;
const TOOLS: &[(&str, &str)] = &[
    (
        "entropy_index",
        "Read coverage for one registered source snapshot.",
    ),
    (
        "entropy_impact",
        "Analyze a registered immutable source difference.",
    ),
    (
        "entropy_explain",
        "Find a shortest observed path from a module to a changed dependency.",
    ),
    (
        "entropy_drift",
        "Compare observed layer violations and dependency cycles under a registered policy.",
    ),
    (
        "entropy_coupling",
        "Rank co-changes across a registered first-parent history window.",
    ),
];

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct IndexArgs {
    snapshot_id: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ImpactArgs {
    diff_id: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ExplainArgs {
    report_id: String,
    module: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct DriftArgs {
    diff_id: String,
    policy_id: String,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CouplingArgs {
    history_id: String,
    module: String,
}

#[derive(Serialize, Deserialize)]
struct Diff {
    base: String,
    head: String,
    files: BTreeSet<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    scenario_map: Option<ScenarioMap>,
}

#[derive(Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
enum ScenarioMap {
    InventoryScenariosV1,
}

#[derive(Serialize, Deserialize)]
struct Report {
    diff_id: String,
    changed: BTreeSet<String>,
    envelope: Value,
}

fn digest(bytes: &[u8]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut encoded = String::with_capacity(64);
    for byte in Sha256::digest(bytes) {
        encoded.push(char::from(HEX[usize::from(byte >> 4)]));
        encoded.push(char::from(HEX[usize::from(byte & 15)]));
    }
    encoded
}

fn index(store: &Store, id: &str) -> Result<Value, FailureCode> {
    let snapshot: Snapshot = store.get(Kind::Snapshot, id)?;
    Ok(index_summary(&snapshot, id))
}

fn index_summary(snapshot: &Snapshot, id: &str) -> Value {
    let exclusions: Vec<_> = snapshot
        .exclusions
        .iter()
        .map(|(reason, count)| json!({"reason": reason, "count": count}))
        .collect();
    json!({"index_id": id, "coverage": snapshot.coverage(), "exclusions": exclusions})
}

fn register_diff(
    store: &Store,
    id: &str,
    base: &str,
    head: &str,
    scenario_map: Option<ScenarioMap>,
) -> Result<Value, FailureCode> {
    let before: Snapshot = store.get(Kind::Snapshot, base)?;
    let after: Snapshot = store.get(Kind::Snapshot, head)?;
    let files: BTreeSet<_> = before
        .sources
        .keys()
        .chain(after.sources.keys())
        .filter(|path| before.sources.get(*path) != after.sources.get(*path))
        .cloned()
        .collect();
    if files.is_empty() {
        return Err(FailureCode::InvalidInput);
    }
    store.put(
        Kind::Diff,
        id,
        &Diff {
            base: base.into(),
            head: head.into(),
            files,
            scenario_map,
        },
    )?;
    Ok(json!({"diff_id": id}))
}

fn impact(store: &Store, id: &str, cancelled: &dyn Fn() -> bool) -> Result<Value, FailureCode> {
    let diff: Diff = store.get(Kind::Diff, id)?;
    let base: GraphView = store.get(Kind::Snapshot, &diff.base)?;
    if cancelled() {
        return Err(FailureCode::Cancelled);
    }
    let head: GraphView = store.get(Kind::Snapshot, &diff.head)?;
    let changed: BTreeSet<_> = diff
        .files
        .iter()
        .flat_map(|path| {
            [base.sources.get(path), head.sources.get(path)]
                .into_iter()
                .flatten()
                .flat_map(Source::modules)
        })
        .cloned()
        .collect();
    if changed.len() > MAX_ENTROPY_ARTIFACT_ENTRIES {
        return Err(FailureCode::Busy);
    }
    let mut affected = graph::dependents(&base.edges, &changed, cancelled)?;
    affected.extend(graph::dependents(&head.edges, &changed, cancelled)?);
    if affected.len() > MAX_ENTROPY_ARTIFACT_ENTRIES {
        return Err(FailureCode::Busy);
    }
    let suggested_scenarios: &[&str] = match diff.scenario_map {
        Some(ScenarioMap::InventoryScenariosV1) if affected.contains("Inventory.Worker") => {
            &["worker_crash_after_commit"]
        }
        _ => &[],
    };
    let unresolved = base.unresolved.len() + head.unresolved.len();
    let coverage = if unresolved == 0 && base.exclusions.is_empty() && head.exclusions.is_empty() {
        "complete"
    } else {
        "partial"
    };
    let report_id = opaque_id()?;
    let envelope = json!({
        "schema_version": 1, "kind": "impact_report", "artifact_id": report_id, "run_id": report_id,
        "producer": "entropy", "input_ids": [id], "payload": {
            "changed": changed, "affected": affected, "suggested_scenarios": suggested_scenarios,
            "coverage": coverage, "unresolved_edges": unresolved,
        },
    });
    let serialized = serde_json::to_vec(&envelope).map_err(|_| FailureCode::Internal)?;
    if serialized.len() > MAX_ENVELOPE_BYTES {
        return Err(FailureCode::Busy);
    }
    alchemy_contracts::check_impact_report_envelope(&serialized)
        .map_err(|_| FailureCode::Internal)?;
    if cancelled() {
        return Err(FailureCode::Cancelled);
    }
    store.put(
        Kind::Report,
        &report_id,
        &Report {
            changed,
            diff_id: id.into(),
            envelope,
        },
    )?;
    Ok(
        json!({"report_id": report_id, "coverage": coverage, "unresolved_edges": unresolved,
              "suggested_scenarios": suggested_scenarios, "truncated": false}),
    )
}

fn explain(store: &Store, id: &str, module: &str) -> Result<Value, FailureCode> {
    let module = module.replace("::", ".");
    if !parser::valid_module(&module) {
        return Err(FailureCode::InvalidInput);
    }
    let report: Report = store.get(Kind::Report, id)?;
    let diff: Diff = store.get(Kind::Diff, &report.diff_id)?;
    let base: GraphView = store.get(Kind::Snapshot, &diff.base)?;
    let head: GraphView = store.get(Kind::Snapshot, &diff.head)?;
    let path = [&base.edges, &head.edges]
        .into_iter()
        .filter_map(|edges| graph::shortest_path(edges, &module, &report.changed))
        .min_by(|left, right| left.len().cmp(&right.len()).then_with(|| left.cmp(right)));
    Ok(path.map_or_else(
        || json!({"status": "no_known_path"}),
        |path| json!({"status": "path_found", "path": path}),
    ))
}

fn dispatch(
    store: &Store,
    tool: &str,
    args: JsonObject,
    cancelled: &dyn Fn() -> bool,
) -> Result<Value, FailureCode> {
    match tool {
        "entropy_index" => index(store, &decode_args::<IndexArgs>(args)?.snapshot_id),
        "entropy_impact" => impact(store, &decode_args::<ImpactArgs>(args)?.diff_id, cancelled),
        "entropy_explain" => {
            let args: ExplainArgs = decode_args(args)?;
            explain(store, &args.report_id, &args.module)
        }
        "entropy_drift" => {
            let request: DriftArgs = decode_args(args)?;
            let diff: Diff = store.get(Kind::Diff, &request.diff_id)?;
            let base: Snapshot = store.get(Kind::Snapshot, &diff.base)?;
            let head: Snapshot = store.get(Kind::Snapshot, &diff.head)?;
            let report = drift::compare(&base, &head, &request.policy_id, cancelled)?;
            serde_json::to_value(report).map_err(|_| FailureCode::Internal)
        }
        "entropy_coupling" => {
            let request: CouplingArgs = decode_args(args)?;
            let history: coupling::History = store.get(Kind::History, &request.history_id)?;
            history.analyze(&request.module.replace("::", "."), cancelled)
        }
        _ => Err(FailureCode::InvalidInput),
    }
}

async fn run() -> Result<ExitCode, FailureCode> {
    let args: Vec<_> = std::env::args_os().skip(1).collect();
    let [mode, state, workspace, rest @ ..] = args.as_slice() else {
        return Err(FailureCode::InvalidInput);
    };
    let store = Store::open(
        Path::new(state),
        workspace.to_str().ok_or(FailureCode::InvalidInput)?,
    )?;
    let value = match (mode.to_str(), rest) {
        (Some("stdio"), []) => {
            let handler = ToolServer::with_concurrency(
                "entropy",
                TOOLS,
                MAX_CONCURRENT,
                move |tool: &str, args: JsonObject, cancelled: &dyn Fn() -> bool| {
                    dispatch(&store, tool, args, cancelled)
                },
            )?;
            return Ok(serve_stdio(handler, "entropy").await);
        }
        (Some("snapshot"), [id, source, mapping @ ..]) if mapping.len() <= 1 => {
            let id = id.to_str().ok_or(FailureCode::InvalidInput)?;
            let mapping = snapshot_mapping(mapping)?;
            let (snapshot, _) = snapshot::read(Path::new(source), id, mapping, None)?;
            store.put(Kind::Snapshot, id, &snapshot)?;
            index_summary(&snapshot, id)
        }
        (Some("update-snapshot"), [id, source, previous, mapping @ ..]) if mapping.len() <= 1 => {
            let id = id.to_str().ok_or(FailureCode::InvalidInput)?;
            let previous = store.get(
                Kind::Snapshot,
                previous.to_str().ok_or(FailureCode::InvalidInput)?,
            )?;
            let mapping = snapshot_mapping(mapping)?;
            let (snapshot, reused) =
                snapshot::read(Path::new(source), id, mapping, Some(&previous))?;
            store.put(Kind::Snapshot, id, &snapshot)?;
            json!({"index_id": id, "reused_files": reused})
        }
        (Some("history"), [id, source]) => {
            let id = id.to_str().ok_or(FailureCode::InvalidInput)?;
            let history = coupling::History::read(Path::new(source))?;
            store.put(Kind::History, id, &history)?;
            json!({"history_id": id})
        }
        (Some("diff"), [id, base, head, mapping @ ..]) => {
            let scenario_map = match mapping {
                [] => None,
                [policy] if policy == "inventory_scenarios_v1" => {
                    Some(ScenarioMap::InventoryScenariosV1)
                }
                _ => return Err(FailureCode::InvalidInput),
            };
            register_diff(
                &store,
                id.to_str().ok_or(FailureCode::InvalidInput)?,
                base.to_str().ok_or(FailureCode::InvalidInput)?,
                head.to_str().ok_or(FailureCode::InvalidInput)?,
                scenario_map,
            )?
        }
        (Some("inspect" | "cycles"), [id]) => {
            let mut snapshot: Snapshot = store.get(
                Kind::Snapshot,
                id.to_str().ok_or(FailureCode::InvalidInput)?,
            )?;
            if mode == "cycles" {
                let nodes = snapshot
                    .sources
                    .values()
                    .flat_map(Source::modules)
                    .cloned()
                    .collect();
                json!({"cycles": graph::cycles(&nodes, &snapshot.edges)})
            } else {
                snapshot.clear_cache();
                json!(snapshot)
            }
        }
        (Some("report"), [id]) => {
            let report: Report =
                store.get(Kind::Report, id.to_str().ok_or(FailureCode::InvalidInput)?)?;
            report.envelope
        }
        _ => return Err(FailureCode::InvalidInput),
    };
    serde_json::to_writer(io::stdout().lock(), &value).map_err(|_| FailureCode::Internal)?;
    println!();
    Ok(ExitCode::SUCCESS)
}

fn snapshot_mapping(args: &[std::ffi::OsString]) -> Result<&str, FailureCode> {
    match args.first() {
        Some(mapping) => mapping.to_str().ok_or(FailureCode::InvalidInput),
        None => Ok(snapshot::DEFAULT_MAPPING),
    }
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
