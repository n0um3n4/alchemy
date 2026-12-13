use std::collections::{BTreeMap, BTreeSet};

use alchemy_contracts::tool_failure::FailureCode;
use serde::Serialize;

use crate::{
    graph::{Edge, cycle_witness, strongly_connected},
    snapshot::{EXTRACTOR_REVISION, PRIOR_EXTRACTOR_REVISION, Snapshot, Source},
};

const EVIDENCE_BYTES: usize = 15 * 1024;
const ITEM_LIMIT: usize = 100;
const POLICY: &str = "inventory_layers_v1";

#[derive(Serialize)]
struct Violation<'a> {
    rule_id: &'static str,
    #[serde(flatten)]
    edge: &'a Edge,
}

#[derive(Serialize)]
struct Cycle {
    edges: Vec<Edge>,
}

#[derive(Serialize)]
struct BranchDelta<'a> {
    function_id: &'a str,
    base: u32,
    head: u32,
}

#[derive(Serialize)]
pub struct Drift<'a> {
    added_violations: Vec<Violation<'a>>,
    removed_violations: Vec<Violation<'a>>,
    added_cycles: Vec<Cycle>,
    removed_cycles: Vec<Cycle>,
    branch_deltas: Vec<BranchDelta<'a>>,
    truncated: bool,
}

pub fn compare<'a>(
    base: &'a Snapshot,
    head: &'a Snapshot,
    policy: &str,
    cancelled: &dyn Fn() -> bool,
) -> Result<Drift<'a>, FailureCode> {
    if policy != POLICY {
        return Err(FailureCode::UnavailableReference);
    }
    let version = base.extractor_revision.as_deref();
    if version != head.extractor_revision.as_deref()
        || !matches!(version, Some(EXTRACTOR_REVISION | PRIOR_EXTRACTOR_REVISION))
    {
        return Err(FailureCode::UnsupportedSchema);
    }
    if cancelled() {
        return Err(FailureCode::Cancelled);
    }
    let base_violations = violations(&base.edges);
    let head_violations = violations(&head.edges);
    let base_cycles = components(base);
    let head_cycles = components(head);
    let mut bytes_left = EVIDENCE_BYTES;
    let mut truncated = false;
    Ok(Drift {
        added_violations: limit(
            difference(&head_violations, &base_violations),
            &mut bytes_left,
            &mut truncated,
        )?,
        removed_violations: limit(
            difference(&base_violations, &head_violations),
            &mut bytes_left,
            &mut truncated,
        )?,
        added_cycles: limit(
            changed_cycles(&head_cycles, &base_cycles, &head.edges, cancelled)?,
            &mut bytes_left,
            &mut truncated,
        )?,
        removed_cycles: limit(
            changed_cycles(&base_cycles, &head_cycles, &base.edges, cancelled)?,
            &mut bytes_left,
            &mut truncated,
        )?,
        branch_deltas: limit(branch_deltas(base, head), &mut bytes_left, &mut truncated)?,
        truncated,
    })
}

fn branch_deltas<'a>(base: &'a Snapshot, head: &'a Snapshot) -> Vec<BranchDelta<'a>> {
    base.functions
        .iter()
        .filter_map(|(id, before)| {
            let after = head.functions.get(id)?;
            let base = before.branches?;
            let head = after.branches?;
            (base != head).then_some(BranchDelta {
                function_id: id,
                base,
                head,
            })
        })
        .collect()
}

fn in_layer(module: &str, layer: &str) -> bool {
    module == layer
        || module
            .strip_prefix(layer)
            .is_some_and(|suffix| suffix.starts_with('.'))
}

fn violations(edges: &[Edge]) -> BTreeMap<(&str, &str), &Edge> {
    let mut result = BTreeMap::new();
    for edge in edges {
        if in_layer(&edge.from, "Inventory.Domain") && in_layer(&edge.to, "Inventory.Storage") {
            result
                .entry((edge.from.as_str(), edge.to.as_str()))
                .or_insert(edge);
        }
    }
    result
}

fn difference<'a>(
    present: &BTreeMap<(&str, &str), &'a Edge>,
    other: &BTreeMap<(&str, &str), &Edge>,
) -> Vec<Violation<'a>> {
    present
        .iter()
        .filter(|(key, _)| !other.contains_key(*key))
        .map(|(_, edge)| Violation {
            rule_id: "domain_cannot_depend_on_storage",
            edge,
        })
        .collect()
}

fn components(revision: &Snapshot) -> BTreeSet<BTreeSet<String>> {
    let nodes = revision
        .sources
        .values()
        .flat_map(Source::modules)
        .cloned()
        .collect();
    let self_edges: BTreeSet<_> = revision
        .edges
        .iter()
        .filter(|edge| edge.from == edge.to)
        .map(|edge| edge.from.as_str())
        .collect();
    strongly_connected(&nodes, &revision.edges)
        .into_iter()
        .filter(|members| {
            members.len() > 1
                || members
                    .first()
                    .is_some_and(|node| self_edges.contains(node.as_str()))
        })
        .collect()
}

fn changed_cycles(
    present: &BTreeSet<BTreeSet<String>>,
    other: &BTreeSet<BTreeSet<String>>,
    edges: &[Edge],
    cancelled: &dyn Fn() -> bool,
) -> Result<Vec<Cycle>, FailureCode> {
    let previous_members: BTreeSet<&str> = other.iter().flatten().map(String::as_str).collect();
    let mut result = Vec::new();
    for members in present.difference(other) {
        if cancelled() {
            return Err(FailureCode::Cancelled);
        }
        let root = members
            .iter()
            .find(|node| !previous_members.contains(node.as_str()))
            .or_else(|| members.first())
            .ok_or(FailureCode::Internal)?;
        let edges = cycle_witness(members, edges, root).ok_or(FailureCode::Internal)?;
        result.push(Cycle { edges });
    }
    Ok(result)
}

fn limit<T: Serialize>(
    items: Vec<T>,
    bytes_left: &mut usize,
    truncated: &mut bool,
) -> Result<Vec<T>, FailureCode> {
    let mut result = Vec::new();
    for item in items {
        let size = serde_json::to_vec(&item)
            .map_err(|_| FailureCode::Internal)?
            .len()
            + 1;
        if size > *bytes_left || result.len() == ITEM_LIMIT {
            *truncated = true;
            break;
        }
        *bytes_left -= size;
        result.push(item);
    }
    Ok(result)
}
