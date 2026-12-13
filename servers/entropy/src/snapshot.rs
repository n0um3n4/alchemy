use std::{
    collections::{BTreeMap, BTreeSet},
    fs::File,
    io::Read,
    path::Path,
};

use crate::{branching::Function, digest, graph::Edge, parser, store::Kind};
use alchemy_contracts::tool_failure::FailureCode;
use alchemy_mcp::valid_id;
use rustix::fs::{AtFlags, Dir, FileType, Mode, OFlags, fstat, open, openat, statat};
use serde::{Deserialize, Serialize};

const MAX_OBJECTS: usize = 8_192;
const MAX_FILE: usize = 64 * 1024;
const MAX_BYTES: usize = 64 * 1024 * 1024;
const MAX_MODULES: usize = 16_384;
const MAX_REFERENCES: usize = 131_072;
const MAX_FUNCTIONS: usize = 65_536;
const SKIPPED_DIRECTORIES: &[&str] = &[".git", "target", "_build", "deps", "vendor"];
pub const EXTRACTOR_REVISION: &str = "entropy_static_v3";
pub const PRIOR_EXTRACTOR_REVISION: &str = "entropy_static_v2";
pub const DEFAULT_MAPPING: &str = "default_v1";

#[derive(Debug, Serialize, Deserialize, PartialEq, Eq)]
pub struct Source {
    pub signature: String,
    pub module: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub additional_modules: Vec<String>,
}

impl Source {
    pub fn modules(&self) -> impl Iterator<Item = &String> {
        std::iter::once(&self.module).chain(self.additional_modules.iter())
    }
}

#[derive(Debug, Serialize, Deserialize, PartialEq, Eq, PartialOrd, Ord)]
pub struct Unresolved {
    pub source_id: String,
    pub line: usize,
    pub reason: String,
}

#[derive(Debug, Serialize, Deserialize)]
pub struct Snapshot {
    pub index_id: String,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub extractor_revision: Option<String>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub mapping_revision: Option<String>,
    pub sources: BTreeMap<String, Source>,
    pub edges: Vec<Edge>,
    #[serde(default)]
    pub functions: BTreeMap<String, Function>,
    pub unresolved: Vec<Unresolved>,
    pub exclusions: BTreeMap<String, usize>,
    #[serde(default, skip_serializing_if = "BTreeMap::is_empty")]
    parsed_sources: BTreeMap<String, parser::Parsed>,
}

impl Snapshot {
    pub fn coverage(&self) -> &'static str {
        if self.unresolved.is_empty() && self.exclusions.is_empty() {
            "complete"
        } else {
            "partial"
        }
    }

    pub fn clear_cache(&mut self) {
        self.parsed_sources.clear();
    }
}

// Impact queries verify the sealed snapshot and only decode the graph fields.
#[derive(Deserialize)]
pub struct GraphView {
    pub sources: BTreeMap<String, Source>,
    pub edges: Vec<Edge>,
    pub unresolved: Vec<Unresolved>,
    pub exclusions: BTreeMap<String, usize>,
}

pub fn read(
    root: &Path,
    id: &str,
    mapping: &str,
    previous: Option<&Snapshot>,
) -> Result<(Snapshot, usize), FailureCode> {
    if !valid_id(mapping) {
        return Err(FailureCode::InvalidInput);
    }
    let previous = previous.filter(|snapshot| {
        snapshot.extractor_revision.as_deref() == Some(EXTRACTOR_REVISION)
            && snapshot.mapping_revision.as_deref() == Some(mapping)
    });
    let root = open(
        root,
        OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
        Mode::empty(),
    )
    .map_err(|_| FailureCode::UnavailableReference)?;
    let root_entries = Dir::read_from(&root).map_err(|_| FailureCode::InvalidInput)?;
    let mut directories = vec![(String::new(), root, root_entries, 0)];
    let mut objects = 0;
    let mut bytes_read = 0;
    let mut module_count = 0;
    let mut function_count = 0;
    let mut reused = 0;
    let mut snapshot = Snapshot {
        index_id: id.into(),
        extractor_revision: Some(EXTRACTOR_REVISION.into()),
        mapping_revision: Some(mapping.into()),
        sources: BTreeMap::new(),
        edges: Vec::new(),
        functions: BTreeMap::new(),
        unresolved: Vec::new(),
        exclusions: BTreeMap::new(),
        parsed_sources: BTreeMap::new(),
    };
    let mut references = Vec::new();
    while let Some((prefix, directory, entries, depth)) = directories.last_mut() {
        let Some(entry) = entries.next() else {
            directories.pop();
            continue;
        };
        let entry = entry.map_err(|_| FailureCode::InvalidInput)?;
        if matches!(entry.file_name().to_bytes(), b"." | b"..") {
            continue;
        }
        objects += 1;
        if objects > MAX_OBJECTS {
            return Err(FailureCode::InvalidInput);
        }
        let Ok(name) = entry.file_name().to_str() else {
            skip(&mut snapshot, "unrecognized_path");
            continue;
        };
        if !name
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-' | b'.'))
        {
            skip(&mut snapshot, "unrecognized_path");
            continue;
        }
        let relative = format!("{prefix}{name}");
        let metadata = statat(&*directory, entry.file_name(), AtFlags::SYMLINK_NOFOLLOW)
            .map_err(|_| FailureCode::InvalidInput)?;
        match FileType::from_raw_mode(metadata.st_mode) {
            FileType::Symlink => skip(&mut snapshot, "symlink"),
            FileType::Directory if SKIPPED_DIRECTORIES.contains(&name) => {
                skip(&mut snapshot, "excluded")
            }
            FileType::Directory => {
                let child_depth = *depth + 1;
                if child_depth >= 32 {
                    return Err(FailureCode::InvalidInput);
                }
                let child = openat(
                    &*directory,
                    entry.file_name(),
                    OFlags::RDONLY | OFlags::DIRECTORY | OFlags::NOFOLLOW | OFlags::CLOEXEC,
                    Mode::empty(),
                )
                .map_err(|_| FailureCode::InvalidInput)?;
                let children = Dir::read_from(&child).map_err(|_| FailureCode::InvalidInput)?;
                directories.push((format!("{relative}/"), child, children, child_depth));
            }
            FileType::RegularFile => {
                let Some(language) = parser::LanguageKind::select(&relative) else {
                    skip(&mut snapshot, "excluded");
                    continue;
                };
                let file = openat(
                    &*directory,
                    entry.file_name(),
                    OFlags::RDONLY | OFlags::NOFOLLOW | OFlags::CLOEXEC | OFlags::NONBLOCK,
                    Mode::empty(),
                )
                .map_err(|_| FailureCode::InvalidInput)?;
                let opened = fstat(&file).map_err(|_| FailureCode::InvalidInput)?;
                if FileType::from_raw_mode(opened.st_mode) != FileType::RegularFile {
                    skip(&mut snapshot, "non_regular");
                    continue;
                }
                if opened.st_size > MAX_FILE as i64 {
                    skip(&mut snapshot, "oversize");
                    continue;
                }
                let mut bytes = Vec::new();
                File::from(file)
                    .take(MAX_FILE as u64 + 1)
                    .read_to_end(&mut bytes)
                    .map_err(|_| FailureCode::InvalidInput)?;
                bytes_read += bytes.len();
                if bytes_read > MAX_BYTES {
                    return Err(FailureCode::InvalidInput);
                }
                if bytes.len() > MAX_FILE {
                    skip(&mut snapshot, "oversize");
                    continue;
                }
                let Ok(text) = std::str::from_utf8(&bytes) else {
                    skip(&mut snapshot, "non_utf8");
                    continue;
                };
                let signature = digest(&bytes);
                let cached = previous.and_then(|snapshot| {
                    let prior = snapshot.sources.get(&relative)?;
                    if prior.signature == signature {
                        snapshot.parsed_sources.get(&relative)
                    } else {
                        None
                    }
                });
                let parsed = if let Some(cached) = cached {
                    reused += 1;
                    Some(cached.clone())
                } else {
                    parser::parse(language, &relative, text, &signature)?
                };
                if let Some(parsed) = parsed {
                    module_count += 1 + parsed.additional_modules.len();
                    function_count += parsed.functions.len();
                    if module_count > MAX_MODULES
                        || function_count > MAX_FUNCTIONS
                        || references.len() + parsed.references.len() > MAX_REFERENCES
                    {
                        return Err(FailureCode::InvalidInput);
                    }
                    snapshot.sources.insert(
                        relative.clone(),
                        Source {
                            signature,
                            module: parsed.module.clone(),
                            additional_modules: parsed.additional_modules.clone(),
                        },
                    );
                    snapshot.functions.extend(parsed.functions.clone());
                    references.extend(parsed.references.iter().cloned());
                    snapshot.parsed_sources.insert(relative, parsed);
                } else {
                    skip(&mut snapshot, "syntax");
                }
            }
            _ => skip(&mut snapshot, "non_regular"),
        }
    }
    let mut modules = BTreeSet::new();
    if !snapshot
        .sources
        .values()
        .flat_map(Source::modules)
        .all(|module| modules.insert(module.clone()))
    {
        return Err(FailureCode::InvalidInput);
    }
    for reference in references {
        if let Some(target) = reference.to.filter(|target| modules.contains(target)) {
            snapshot.edges.push(Edge {
                from: reference.from,
                to: target,
                kind: reference.kind,
                source_id: reference.source_id,
                start_line: reference.line,
                end_line: reference.end_line,
            });
        } else {
            snapshot.unresolved.push(Unresolved {
                source_id: reference.source_id,
                line: reference.line,
                reason: reference.reason,
            });
        }
    }
    snapshot.edges.sort();
    snapshot.unresolved.sort();
    if serde_json::to_vec(&snapshot)
        .map_err(|_| FailureCode::Internal)?
        .len()
        > Kind::Snapshot.max_bytes()
    {
        snapshot.clear_cache();
    }
    Ok((snapshot, reused))
}

fn skip(snapshot: &mut Snapshot, reason: &str) {
    *snapshot.exclusions.entry(reason.into()).or_default() += 1;
}
