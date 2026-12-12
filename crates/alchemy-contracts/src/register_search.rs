use std::mem::size_of;
use std::time::{Duration, Instant};

use crate::register_history::{Action, Outcome, RegisterHistory, parse_register};
use crate::{JsonObject, Verdict};

const MAX_OPERATIONS: usize = 24;
const FIXED_SCRATCH: usize = 8192;

#[derive(Clone, Copy)]
pub struct RegisterLimits {
    pub expanded_states: u32,
    pub scratch_bytes: usize,
    pub elapsed: Duration,
}

impl Default for RegisterLimits {
    fn default() -> Self {
        Self {
            expanded_states: 100_000,
            scratch_bytes: 64 * 1024 * 1024,
            elapsed: Duration::from_secs(2),
        }
    }
}

#[derive(Default, serde::Serialize)]
pub struct SearchCharges {
    pub expanded_states: u32,
    pub scratch_bytes: usize,
    pub elapsed_ms: u64,
}

pub struct RegisterAnalysis {
    pub verdict: Verdict,
    pub charges: SearchCharges,
}

#[derive(Debug, Eq, PartialEq)]
pub enum RegisterError {
    InvalidHistory,
    Cancelled,
}

pub fn check_register_history_envelope(
    bytes: &[u8],
    limits: RegisterLimits,
    cancelled: &dyn Fn() -> bool,
) -> Result<RegisterAnalysis, RegisterError> {
    let started = Instant::now();
    let (_, history) = parse_register(bytes).map_err(|_| RegisterError::InvalidHistory)?;
    if cancelled() {
        return Err(RegisterError::Cancelled);
    }

    let (verdict, mut charges) = if !history.complete {
        (inconclusive("incomplete_history"), SearchCharges::default())
    } else if history
        .operations
        .iter()
        .any(|JsonObject(op)| matches!(op.outcome, Outcome::Unknown))
    {
        (inconclusive("unknown_outcome"), SearchCharges::default())
    } else {
        analyze(&history, limits, started, cancelled)?
    };
    if cancelled() {
        return Err(RegisterError::Cancelled);
    }
    charges.elapsed_ms = u64::try_from(started.elapsed().as_millis()).unwrap_or(u64::MAX);
    Ok(RegisterAnalysis { verdict, charges })
}

fn inconclusive(reason: &'static str) -> Verdict {
    verdict("inconclusive", reason, Vec::new())
}

fn verdict(decision: &'static str, reason: &'static str, witness_op_ids: Vec<String>) -> Verdict {
    Verdict {
        model: "register_v1",
        verdict: decision,
        reason,
        witness_op_ids,
    }
}

#[derive(Clone, Copy)]
enum Effect {
    Read(i32),
    Write(i32),
}

struct Node<'a> {
    id: &'a str,
    start: u64,
    end: u64,
    effect: Effect,
    predecessors: u32,
}

fn analyze(
    history: &RegisterHistory,
    limits: RegisterLimits,
    started: Instant,
    cancelled: &dyn Fn() -> bool,
) -> Result<(Verdict, SearchCharges), RegisterError> {
    let mut nodes = Vec::with_capacity(history.operations.len());
    for JsonObject(operation) in &history.operations {
        if !matches!(operation.outcome, Outcome::Committed) {
            continue;
        }
        let effect = match operation.action {
            Action::Read => Effect::Read(operation.result.ok_or(RegisterError::InvalidHistory)?),
            Action::Write => Effect::Write(operation.value.ok_or(RegisterError::InvalidHistory)?),
        };
        nodes.push(Node {
            id: &operation.op_id,
            start: operation.start_tick,
            end: operation.end_tick,
            effect,
            predecessors: 0,
        });
    }
    if nodes.is_empty() {
        return Ok((
            verdict("satisfied", "legal_order", Vec::new()),
            SearchCharges::default(),
        ));
    }
    if limits.expanded_states == 0 || started.elapsed() >= limits.elapsed {
        return Ok((inconclusive("budget_exhausted"), SearchCharges::default()));
    }
    let Some(cache) = Disproved::new(limits, nodes.len()) else {
        return Ok((inconclusive("budget_exhausted"), SearchCharges::default()));
    };
    nodes.sort_unstable_by_key(|node| node.id);
    for index in 0..nodes.len() {
        let start = nodes[index].start;
        nodes[index].predecessors = nodes
            .iter()
            .enumerate()
            .filter(|(_, other)| other.end < start)
            .fold(0, |mask, (other, _)| mask | (1 << other));
    }
    let mut search = Search {
        nodes: &nodes,
        cache,
        path: [0; MAX_OPERATIONS],
        expanded: 0,
        limits,
        started,
        cancelled,
    };
    let remaining = (1_u32 << nodes.len()) - 1;
    let result = match search.visit(remaining, 0, 0) {
        Ok(true) => {
            let order = search.path[..nodes.len()]
                .iter()
                .map(|&index| nodes[index].id.to_owned())
                .collect();
            verdict("satisfied", "legal_order", order)
        }
        Ok(false) => {
            let reproducer = history
                .operations
                .iter()
                .filter(|JsonObject(operation)| matches!(operation.outcome, Outcome::Committed))
                .map(|JsonObject(operation)| operation.op_id.clone())
                .collect();
            verdict("violated", "no_legal_order", reproducer)
        }
        Err(Halt::Budget) => inconclusive("budget_exhausted"),
        Err(Halt::Cancelled) => return Err(RegisterError::Cancelled),
    };
    Ok((
        result,
        SearchCharges {
            expanded_states: search.expanded,
            scratch_bytes: FIXED_SCRATCH + search.cache.entries.capacity() * size_of::<State>(),
            elapsed_ms: 0,
        },
    ))
}

enum Halt {
    Budget,
    Cancelled,
}

struct Search<'a> {
    nodes: &'a [Node<'a>],
    cache: Disproved,
    path: [usize; MAX_OPERATIONS],
    expanded: u32,
    limits: RegisterLimits,
    started: Instant,
    cancelled: &'a dyn Fn() -> bool,
}

impl Search<'_> {
    fn visit(&mut self, remaining: u32, value: i32, depth: usize) -> Result<bool, Halt> {
        if (self.cancelled)() {
            return Err(Halt::Cancelled);
        }
        if self.started.elapsed() >= self.limits.elapsed {
            return Err(Halt::Budget);
        }
        if remaining == 0 {
            return Ok(true);
        }
        let state = State { remaining, value };
        let slot = self.cache.slot(state);
        if self.cache.entries[slot] == state {
            return Ok(false);
        }
        if self.expanded >= self.limits.expanded_states {
            return Err(Halt::Budget);
        }
        self.expanded += 1;

        for (index, node) in self.nodes.iter().enumerate() {
            let next = 1 << index;
            if remaining & next == 0 || remaining & node.predecessors != 0 {
                continue;
            }
            let updated = match node.effect {
                Effect::Read(read) if read == value => value,
                Effect::Read(_) => continue,
                Effect::Write(write) => write,
            };
            self.path[depth] = index;
            if self.visit(remaining & !next, updated, depth + 1)? {
                return Ok(true);
            }
        }
        self.cache.insert(state)?;
        Ok(false)
    }
}

#[derive(Clone, Copy, Default, Eq, PartialEq)]
struct State {
    remaining: u32,
    value: i32,
}

struct Disproved {
    entries: Vec<State>,
    used: usize,
}

impl Disproved {
    fn new(limits: RegisterLimits, operations: usize) -> Option<Self> {
        let space = limits.scratch_bytes.checked_sub(FIXED_SCRATCH)? / size_of::<State>();
        let possible = ((1 << operations) - 1) * (operations + 1);
        let states = possible.min(limits.expanded_states as usize);
        let entries = space.min(states * 2);
        if entries < 2 {
            return None;
        }
        let mut table = Vec::new();
        table.try_reserve_exact(entries).ok()?;
        if table.capacity() > space {
            return None;
        }
        table.resize(entries, State::default());
        Some(Self {
            entries: table,
            used: 0,
        })
    }

    fn slot(&self, state: State) -> usize {
        let mix = state.remaining.wrapping_mul(0x9e3779b1)
            ^ (state.value as u32).wrapping_mul(0x85ebca6b);
        let mut index = (mix ^ (mix >> 16)) as usize % self.entries.len();
        while self.entries[index].remaining != 0 && self.entries[index] != state {
            index = (index + 1) % self.entries.len();
        }
        index
    }

    fn insert(&mut self, state: State) -> Result<(), Halt> {
        if self.used >= self.entries.len() / 2 {
            return Err(Halt::Budget);
        }
        let slot = self.slot(state);
        self.entries[slot] = state;
        self.used += 1;
        Ok(())
    }
}
