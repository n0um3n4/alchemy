use std::collections::BTreeMap;

use alchemy_contracts::tool_failure::FailureCode;
use serde::{Deserialize, Serialize};
use tree_sitter::{Node, Parser};

use crate::branching::{self, Function};

#[derive(Clone, Copy)]
pub enum LanguageKind {
    Rust,
    Elixir,
}

impl LanguageKind {
    pub fn select(path: &str) -> Option<Self> {
        if path.ends_with(".ex") {
            Some(Self::Elixir)
        } else if path.starts_with("src/") && path.ends_with(".rs") {
            Some(Self::Rust)
        } else {
            None
        }
    }
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Reference {
    pub from: String,
    pub to: Option<String>,
    pub kind: String,
    pub source_id: String,
    pub line: usize,
    pub end_line: usize,
    pub reason: String,
}

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Parsed {
    pub module: String,
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub additional_modules: Vec<String>,
    pub references: Vec<Reference>,
    pub functions: BTreeMap<String, Function>,
}

pub fn parse(
    kind: LanguageKind,
    path: &str,
    text: &str,
    source: &str,
) -> Result<Option<Parsed>, FailureCode> {
    let mut parser = Parser::new();
    let language = match kind {
        LanguageKind::Rust => tree_sitter_rust::LANGUAGE,
        LanguageKind::Elixir => tree_sitter_elixir::LANGUAGE,
    };
    parser
        .set_language(&language.into())
        .map_err(|_| FailureCode::Internal)?;
    let tree = parser.parse(text, None).ok_or(FailureCode::Internal)?;
    let root = tree.root_node();
    if root.has_error() {
        return Ok(None);
    }
    let modules = match kind {
        LanguageKind::Rust => Some(vec![(rust_module(path), root)]),
        LanguageKind::Elixir => elixir_modules(root, text),
    };
    let Some(modules) = modules else {
        return Ok(None);
    };
    let [(first, _), rest @ ..] = modules.as_slice() else {
        return Ok(None);
    };
    if modules.iter().any(|(name, _)| !valid_module(name)) {
        return Ok(None);
    }
    let mut parsed = Parsed {
        module: first.clone(),
        additional_modules: rest.iter().map(|(name, _)| name.clone()).collect(),
        references: Vec::new(),
        functions: BTreeMap::new(),
    };
    for (module, body) in modules {
        parsed
            .references
            .extend(references(kind, &module, body, text, source));
        parsed
            .functions
            .extend(branching::functions(kind, &module, body, text));
    }
    Ok(Some(parsed))
}

fn elixir_modules<'tree>(root: Node<'tree>, text: &str) -> Option<Vec<(String, Node<'tree>)>> {
    let mut cursor = root.walk();
    root.named_children(&mut cursor)
        .filter(|node| call_name(*node, text) == Some("defmodule"))
        .map(|definition| {
            let (name, _) = alias_name(definition, text)?;
            Some((name.to_owned(), child(definition, "do_block")?))
        })
        .collect()
}

fn references(
    kind: LanguageKind,
    module: &str,
    body: Node<'_>,
    text: &str,
    source: &str,
) -> Vec<Reference> {
    let mut found = Vec::new();
    match kind {
        LanguageKind::Rust => {
            walk(body, |node| {
                if node.kind() == "macro_invocation" {
                    found.push(reference(
                        module,
                        source,
                        node,
                        None,
                        "rust_path",
                        "macro_expansion",
                    ));
                    return false;
                }
                if node.kind() == "attribute_item"
                    && bytes(node, text).is_some_and(|value| value.starts_with("#[cfg"))
                {
                    found.push(reference(
                        module,
                        source,
                        node,
                        None,
                        "rust_path",
                        "conditional_branch",
                    ));
                }
                if node.kind() == "mod_item" && node.child_by_field_name("body").is_some() {
                    found.push(reference(
                        module,
                        source,
                        node,
                        None,
                        "rust_path",
                        "nested_module",
                    ));
                    return false;
                }
                let (field, tag, call) = match node.kind() {
                    "use_declaration" => ("argument", "rust_import", false),
                    "call_expression" => ("function", "rust_path", true),
                    _ => return true,
                };
                let target = node
                    .child_by_field_name(field)
                    .and_then(|child| bytes(child, text));
                if !call || target.is_some_and(|value| value.contains("::")) {
                    let to = target.and_then(|value| rust_target(value, call));
                    found.push(reference(
                        module,
                        source,
                        node,
                        to,
                        tag,
                        "unresolved_rust_path",
                    ));
                }
                true
            });
        }
        LanguageKind::Elixir => {
            let mut aliases = BTreeMap::new();
            let mut aliases_ambiguous = false;
            walk(body, |node| {
                if call_name(node, text) == Some("alias")
                    && (node.parent() != Some(body)
                        || !alias_name(node, text).is_some_and(|(_, simple)| simple))
                {
                    aliases_ambiguous = true;
                }
                true
            });
            walk(body, |node| {
                match call_name(node, text) {
                    Some("defmodule") => {
                        found.push(reference(
                            module,
                            source,
                            node,
                            None,
                            "elixir_call",
                            "nested_module",
                        ));
                        return false;
                    }
                    Some("alias") => {
                        let to = alias_name(node, text)
                            .filter(|(_, simple)| *simple)
                            .and_then(|(name, _)| {
                                if aliases_ambiguous {
                                    return None;
                                }
                                let target = elixir_target(name, &aliases)?;
                                let short = name.rsplit('.').next().unwrap_or(name);
                                aliases.insert(short, target.clone());
                                Some(target)
                            });
                        found.push(reference(
                            module,
                            source,
                            node,
                            to,
                            "elixir_alias",
                            "unresolved_elixir_alias",
                        ));
                    }
                    Some("apply") => found.push(reference(
                        module,
                        source,
                        node,
                        None,
                        "elixir_call",
                        "dynamic_call",
                    )),
                    Some("quote" | "defmacro" | "defmacrop") => {
                        found.push(reference(
                            module,
                            source,
                            node,
                            None,
                            "elixir_call",
                            "macro_expansion",
                        ));
                        return false;
                    }
                    _ if node.kind() == "call" => {
                        if let Some(target) = node
                            .child_by_field_name("target")
                            .filter(|target| target.kind() == "dot")
                        {
                            let to = target
                                .child_by_field_name("left")
                                .filter(|left| left.kind() == "alias")
                                .and_then(|left| bytes(left, text))
                                .filter(|_| !aliases_ambiguous)
                                .and_then(|name| elixir_target(name, &aliases));
                            found.push(reference(
                                module,
                                source,
                                node,
                                to,
                                "elixir_call",
                                "unresolved_elixir_call",
                            ));
                        }
                    }
                    _ => (),
                }
                true
            });
        }
    }
    found
}

pub(crate) fn walk<'tree>(root: Node<'tree>, mut visit: impl FnMut(Node<'tree>) -> bool) {
    let mut stack = vec![root];
    while let Some(node) = stack.pop() {
        if visit(node) {
            let start = stack.len();
            let mut cursor = node.walk();
            stack.extend(node.named_children(&mut cursor));
            stack[start..].reverse();
        }
    }
}

pub(crate) fn child<'tree>(node: Node<'tree>, kind: &str) -> Option<Node<'tree>> {
    let mut cursor = node.walk();
    node.named_children(&mut cursor)
        .find(|child| child.kind() == kind)
}

pub(crate) fn bytes<'text>(node: Node<'_>, text: &'text str) -> Option<&'text str> {
    node.utf8_text(text.as_bytes()).ok()
}

pub(crate) fn call_name<'text>(node: Node<'_>, text: &'text str) -> Option<&'text str> {
    let target = node
        .child_by_field_name("target")
        .filter(|target| target.kind() == "identifier")?;
    bytes(target, text)
}

fn alias_name<'text>(node: Node<'_>, text: &'text str) -> Option<(&'text str, bool)> {
    let args = child(node, "arguments")?;
    let first = args.named_child(0).filter(|arg| arg.kind() == "alias")?;
    let module = bytes(first, text)?;
    valid_module(module).then_some((module, args.named_child_count() == 1))
}

fn rust_module(path: &str) -> String {
    let module = path
        .trim_start_matches("src/")
        .trim_end_matches(".rs")
        .trim_end_matches("/mod");
    if matches!(module, "lib" | "main") {
        "crate".into()
    } else {
        format!("crate.{}", module.replace('/', "."))
    }
}

fn rust_target(path: &str, call: bool) -> Option<String> {
    if !path.starts_with("crate::") {
        return None;
    }
    let name = if call {
        path.rsplit_once("::")?.0
    } else {
        path
    };
    let module = name.replace("::", ".");
    valid_module(&module).then_some(module)
}

fn elixir_target(name: &str, aliases: &BTreeMap<&str, String>) -> Option<String> {
    let target = if let Some(absolute) = name.strip_prefix("Elixir.") {
        absolute.into()
    } else if let Some((first, rest)) = name.split_once('.') {
        aliases
            .get(first)
            .map_or_else(|| name.to_owned(), |prefix| format!("{prefix}.{rest}"))
    } else {
        aliases.get(name).cloned().unwrap_or_else(|| name.into())
    };
    valid_module(&target).then_some(target)
}

pub fn valid_module(name: &str) -> bool {
    (1..=128).contains(&name.len())
        && name.split('.').all(|part| {
            part.as_bytes()
                .first()
                .is_some_and(|byte| byte.is_ascii_alphabetic() || *byte == b'_')
                && part
                    .bytes()
                    .all(|byte| byte.is_ascii_alphanumeric() || byte == b'_')
        })
}

fn reference(
    from: &str,
    source: &str,
    node: Node<'_>,
    to: Option<String>,
    kind: &str,
    reason: &str,
) -> Reference {
    Reference {
        from: from.into(),
        to,
        kind: kind.into(),
        source_id: source.into(),
        line: node.start_position().row + 1,
        end_line: node.end_position().row + 1,
        reason: reason.into(),
    }
}
