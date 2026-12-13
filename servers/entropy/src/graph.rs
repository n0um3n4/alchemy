use std::collections::{BTreeMap, BTreeSet, VecDeque};

use alchemy_contracts::tool_failure::FailureCode;
use serde::{Deserialize, Serialize};

#[derive(Clone, Debug, Deserialize, Eq, Ord, PartialEq, PartialOrd, Serialize)]
pub struct Edge {
    pub from: String,
    pub to: String,
    pub kind: String,
    pub source_id: String,
    pub start_line: usize,
    pub end_line: usize,
}

pub fn dependents(
    edges: &[Edge],
    changed: &BTreeSet<String>,
    cancelled: &dyn Fn() -> bool,
) -> Result<BTreeSet<String>, FailureCode> {
    let mut reverse = BTreeMap::<&str, Vec<&str>>::new();
    for (index, edge) in edges.iter().enumerate() {
        if index.is_multiple_of(1024) && cancelled() {
            return Err(FailureCode::Cancelled);
        }
        reverse.entry(&edge.to).or_default().push(&edge.from);
    }
    let mut queue: VecDeque<&str> = changed.iter().map(String::as_str).collect();
    let mut seen = changed.clone();
    while let Some(node) = queue.pop_front() {
        if cancelled() {
            return Err(FailureCode::Cancelled);
        }
        for &dependent in reverse.get(node).into_iter().flatten() {
            if seen.insert(dependent.into()) {
                queue.push_back(dependent);
            }
        }
    }
    seen.retain(|module| !changed.contains(module));
    Ok(seen)
}

pub fn shortest_path(edges: &[Edge], start: &str, targets: &BTreeSet<String>) -> Option<Vec<Edge>> {
    let mut outgoing = BTreeMap::<&str, Vec<&Edge>>::new();
    for edge in edges {
        outgoing.entry(&edge.from).or_default().push(edge);
    }
    let mut queue = VecDeque::from([start]);
    let mut previous = BTreeMap::<&str, &Edge>::new();
    while let Some(node) = queue.pop_front() {
        for &edge in outgoing.get(node).into_iter().flatten() {
            if edge.to == start || previous.contains_key(edge.to.as_str()) {
                continue;
            }
            previous.insert(&edge.to, edge);
            if targets.contains(&edge.to) {
                let mut path = Vec::new();
                let mut tail = edge.to.as_str();
                while let Some(parent) = previous.get(tail) {
                    path.push((*parent).clone());
                    tail = &parent.from;
                }
                path.reverse();
                return Some(path);
            }
            queue.push_back(&edge.to);
        }
    }
    None
}

pub fn strongly_connected(nodes: &BTreeSet<String>, edges: &[Edge]) -> Vec<BTreeSet<String>> {
    let mut outgoing = BTreeMap::<&str, Vec<&str>>::new();
    let mut incoming = BTreeMap::<&str, Vec<&str>>::new();
    for edge in edges {
        outgoing.entry(&edge.from).or_default().push(&edge.to);
        incoming.entry(&edge.to).or_default().push(&edge.from);
    }
    let mut seen = BTreeSet::new();
    let mut order = Vec::new();
    for node in nodes {
        let mut stack = vec![(node.as_str(), false)];
        while let Some((node, finished)) = stack.pop() {
            if finished {
                order.push(node);
            } else if seen.insert(node) {
                stack.push((node, true));
                stack.extend(
                    outgoing
                        .get(node)
                        .into_iter()
                        .flatten()
                        .map(|next| (*next, false)),
                );
            }
        }
    }
    seen.clear();
    let mut components = Vec::new();
    for node in order.into_iter().rev() {
        if seen.contains(node) {
            continue;
        }
        let mut stack = vec![node];
        let mut component = BTreeSet::new();
        while let Some(node) = stack.pop() {
            if seen.insert(node) {
                component.insert(node.to_owned());
                stack.extend(incoming.get(node).into_iter().flatten().copied());
            }
        }
        components.push(component);
    }
    components.sort();
    components
}

pub fn cycles(nodes: &BTreeSet<String>, edges: &[Edge]) -> Vec<Vec<Edge>> {
    strongly_connected(nodes, edges)
        .into_iter()
        .filter_map(|component| {
            let root = component.first()?;
            cycle_witness(&component, edges, root)
        })
        .collect()
}

pub fn cycle_witness(
    component: &BTreeSet<String>,
    edges: &[Edge],
    root: &str,
) -> Option<Vec<Edge>> {
    let first = edges.iter().find(|edge| {
        edge.from == root
            && component.contains(&edge.to)
            && (component.len() == 1 || edge.to != root)
    })?;
    let mut cycle = vec![first.clone()];
    if first.to != root {
        cycle.extend(shortest_path(
            edges,
            &first.to,
            &BTreeSet::from([root.into()]),
        )?);
    }
    Some(cycle)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn edge(from: &str, to: &str) -> Edge {
        Edge {
            from: from.into(),
            to: to.into(),
            kind: "rust_path".into(),
            source_id: "fixture".into(),
            start_line: 1,
            end_line: 1,
        }
    }

    #[test]
    fn directed_witnesses_cover_diamonds_self_loops_and_joined_cycles() -> Result<(), &'static str>
    {
        let mut edges = vec![
            edge("a", "b"),
            edge("a", "c"),
            edge("b", "d"),
            edge("c", "d"),
            edge("d", "d"),
            edge("b", "a"),
            edge("e", "f"),
            edge("f", "e"),
            edge("e", "b"),
        ];
        edges.sort();
        let nodes = ["a", "b", "c", "d", "e", "f", "isolated"]
            .map(str::to_owned)
            .into();
        let cycles = cycles(&nodes, &edges);
        assert_eq!(cycles.len(), 3);
        for witness in cycles {
            assert!(witness.iter().all(|edge| edges.contains(edge)));
            assert!(witness.windows(2).all(|pair| pair[0].to == pair[1].from));
            assert_eq!(
                witness.first().map(|e| &e.from),
                witness.last().map(|e| &e.to)
            );
        }
        let path = shortest_path(&edges, "a", &["d".to_owned()].into()).ok_or("missing path")?;
        assert_eq!(path, [edge("a", "b"), edge("b", "d")]);
        Ok(())
    }

    #[test]
    fn components_agree_with_independent_mutual_reachability() {
        let names = ["a", "b", "c", "d"];
        let nodes = names.map(str::to_owned).into();
        for seed in 0u32..256 {
            let mask = seed.wrapping_mul(2677);
            let mut routes = [[false; 4]; 4];
            let mut edges = Vec::new();
            for (from, name) in names.iter().enumerate() {
                routes[from][from] = true;
                for (to, target) in names.iter().enumerate() {
                    if mask & (1 << (4 * from + to)) != 0 {
                        routes[from][to] = true;
                        edges.push(edge(name, target));
                    }
                }
            }
            for pivot in 0..4 {
                for from in 0..4 {
                    for to in 0..4 {
                        routes[from][to] |= routes[from][pivot] && routes[pivot][to];
                    }
                }
            }
            let components = strongly_connected(&nodes, &edges);
            for (from, name) in names.iter().enumerate() {
                for (to, target) in names.iter().enumerate() {
                    assert_eq!(
                        components
                            .iter()
                            .any(|set| set.contains(*name) && set.contains(*target)),
                        routes[from][to] && routes[to][from]
                    );
                }
            }
        }
    }
}
