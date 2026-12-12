use std::{
    collections::{BTreeMap, BTreeSet},
    fs::File,
    io::Read,
    path::Path,
};

use alchemy_contracts::tool_failure::FailureCode;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

use crate::parser::valid_module;

const MAX_BYTES: u64 = 2 * 1024 * 1024;
const MAX_COMMITS: usize = 512;
const MAX_TOUCHES: usize = 50;
const MIN_JOINT: u32 = 3;

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct History {
    schema_version: u32,
    shallow: bool,
    commits: Vec<Commit>,
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
struct Commit {
    revision: String,
    parents: Vec<String>,
    changes: Vec<Change>,
}

#[derive(Deserialize, Serialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Change {
    Touch { module: String },
    Rename { from: String, to: String },
}

impl Change {
    fn modules(&self) -> impl Iterator<Item = &str> {
        match self {
            Self::Touch { module } => [Some(module.as_str()), None],
            Self::Rename { from, to } => [Some(from.as_str()), Some(to.as_str())],
        }
        .into_iter()
        .flatten()
    }
}

#[derive(Serialize)]
struct Pair<'a> {
    module: &'a str,
    touches: u32,
    joint_touches: u32,
    union_touches: u32,
}

impl History {
    pub fn read(path: &Path) -> Result<Self, FailureCode> {
        let mut bytes = Vec::new();
        if !path
            .metadata()
            .is_ok_and(|metadata| metadata.is_file() && metadata.len() <= MAX_BYTES)
        {
            return Err(FailureCode::InvalidInput);
        }
        File::open(path)
            .and_then(|file| file.take(MAX_BYTES + 1).read_to_end(&mut bytes))
            .map_err(|_| FailureCode::InvalidInput)?;
        if bytes.len() as u64 > MAX_BYTES {
            return Err(FailureCode::InvalidInput);
        }
        let history: Self =
            serde_json::from_slice(&bytes).map_err(|_| FailureCode::InvalidInput)?;
        history.check()?;
        Ok(history)
    }

    fn check(&self) -> Result<(), FailureCode> {
        if self.schema_version != 1 {
            return Err(FailureCode::UnsupportedSchema);
        }
        if self.commits.is_empty() || self.commits.len() > MAX_COMMITS {
            return Err(FailureCode::InvalidInput);
        }
        let mut distinct = BTreeSet::new();
        let mut previous: Option<&str> = None;
        for commit in &self.commits {
            if !alchemy_mcp::valid_id(&commit.revision)
                || !distinct.insert(commit.revision.as_str())
                || commit.parents.len() > 16
                || commit.changes.len() > 256
                || commit
                    .parents
                    .iter()
                    .any(|parent| !alchemy_mcp::valid_id(parent) || parent == &commit.revision)
                || commit.parents.iter().collect::<BTreeSet<_>>().len() != commit.parents.len()
                || !commit
                    .changes
                    .iter()
                    .flat_map(Change::modules)
                    .all(valid_module)
            {
                return Err(FailureCode::InvalidInput);
            }
            if let Some(previous) = previous {
                if commit.parents.first().map(String::as_str) != Some(previous) {
                    return Err(FailureCode::InvalidInput);
                }
            } else if self.shallow && commit.parents.is_empty() {
                return Err(FailureCode::InvalidInput);
            }
            previous = Some(&commit.revision);
        }
        Ok(())
    }

    pub fn analyze(&self, query: &str, cancelled: &dyn Fn() -> bool) -> Result<Value, FailureCode> {
        if !valid_module(query) {
            return Err(FailureCode::InvalidInput);
        }
        self.check()?;
        let first_revision = &self
            .commits
            .first()
            .ok_or(FailureCode::InvalidInput)?
            .revision;
        let last_revision = &self
            .commits
            .last()
            .ok_or(FailureCode::InvalidInput)?
            .revision;
        let mut eligible = 0;
        let mut merges = 0;
        let mut bulk = 0;
        let mut totals = BTreeMap::<&str, (u32, u32)>::new();
        for commit in &self.commits {
            if cancelled() {
                return Err(FailureCode::Cancelled);
            }
            if commit.parents.len() > 1 {
                merges += 1;
                continue;
            }
            let modules: BTreeSet<_> = commit.changes.iter().flat_map(Change::modules).collect();
            if modules.len() > MAX_TOUCHES {
                bulk += 1;
                continue;
            }
            eligible += 1;
            let joint = u32::from(modules.contains(query));
            for module in modules {
                let (touches, co_changes) = totals.entry(module).or_default();
                *touches += 1;
                *co_changes += joint;
            }
        }

        let touches = totals.get(query).map_or(0, |&(touches, _)| touches);
        let mut ranking: Vec<_> = totals
            .into_iter()
            .filter(|&(module, (_, joint))| module != query && joint >= MIN_JOINT)
            .map(|(module, (other_touches, joint))| Pair {
                module,
                touches: other_touches,
                joint_touches: joint,
                union_touches: touches + other_touches - joint,
            })
            .collect();
        ranking.sort_unstable_by(|left, right| {
            (right.joint_touches * left.union_touches)
                .cmp(&(left.joint_touches * right.union_touches))
                .then_with(|| left.module.cmp(right.module))
        });
        let total_ranked = ranking.len();
        let mut bytes = 0;
        let mut included = 0;
        for pair in ranking.iter().take(100) {
            bytes += serde_json::to_vec(pair)
                .map_err(|_| FailureCode::Internal)?
                .len()
                + 1;
            if bytes > 15 * 1024 {
                break;
            }
            included += 1;
        }
        ranking.truncate(included);
        Ok(json!({
            "module": query,
            "window": {"first_revision": first_revision, "last_revision": last_revision, "eligible_commits": eligible},
            "exclusions": [{"reason": "merge", "count": merges}, {"reason": "bulk_change", "count": bulk}],
            "shallow": self.shallow, "touches": touches, "ranking": ranking,
            "truncated": ranking.len() != total_ranked,
        }))
    }
}
