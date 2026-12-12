use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};
use tree_sitter::Node;

use crate::{
    digest,
    parser::{LanguageKind, bytes, call_name, child, valid_module, walk},
};

#[derive(Clone, Debug, Deserialize, Serialize)]
pub struct Function {
    pub name: String,
    pub branches: Option<u32>,
}

pub fn functions(
    kind: LanguageKind,
    module: &str,
    root: Node<'_>,
    text: &str,
) -> BTreeMap<String, Function> {
    let mut counts = BTreeMap::<String, Function>::new();
    walk(root, |node| {
        if boundary(kind, node, text) {
            return false;
        }
        let definition = match kind {
            LanguageKind::Rust if node.kind() == "function_item" => rust_name(module, node, text),
            LanguageKind::Elixir if elixir_definition(node, text) => {
                elixir_name(module, node, text)
            }
            _ => None,
        };
        if let Some(name) = definition {
            let language = match kind {
                LanguageKind::Rust => "rust",
                LanguageKind::Elixir => "elixir",
            };
            let key = digest(format!("{language}/{name}").as_bytes());
            counts
                .entry(key)
                .and_modify(|entry| entry.branches = None)
                .or_insert_with(|| Function {
                    name,
                    branches: Some(count(kind, node, text)),
                });
        }
        true
    });
    counts
}

fn boundary(kind: LanguageKind, node: Node<'_>, text: &str) -> bool {
    match kind {
        LanguageKind::Rust => matches!(
            node.kind(),
            "macro_invocation" | "macro_definition" | "closure_expression" | "mod_item"
        ),
        LanguageKind::Elixir => {
            node.kind() == "anonymous_function" || call_name(node, text) == Some("defmodule")
        }
    }
}

fn rust_name(module: &str, definition: Node<'_>, text: &str) -> Option<String> {
    let name = rust_function_key(definition, text)?;
    let mut path = vec![name];
    let mut parent = definition.parent();
    while let Some(node) = parent {
        match node.kind() {
            "function_item" => path.push(rust_function_key(node, text)?),
            "impl_item" => {
                let implementation = qualified_type(node.child_by_field_name("type")?, text)?;
                let target = match node.child_by_field_name("trait") {
                    Some(trait_name) => format!(
                        "impl_{implementation}_as_{}",
                        qualified_type(trait_name, text)?
                    ),
                    None => format!("impl_{implementation}"),
                };
                path.push(target);
            }
            "trait_item" => path.push(format!(
                "trait_{}",
                qualified_type(node.child_by_field_name("name")?, text)?
            )),
            _ => (),
        }
        parent = node.parent();
    }
    path.reverse();
    Some(format!("{module}::{}", path.join("::")))
}

fn qualified_type(node: Node<'_>, text: &str) -> Option<String> {
    let value = bytes(node, text)?.replace("::", ".");
    valid_module(&value).then_some(value)
}

fn rust_function_key(definition: Node<'_>, text: &str) -> Option<String> {
    let name = bytes(definition.child_by_field_name("name")?, text)?;
    let name = name.strip_prefix("r#").unwrap_or(name);
    if !valid_module(name) || name.contains('.') {
        return None;
    }
    let arguments = definition.child_by_field_name("parameters")?;
    let mut cursor = arguments.walk();
    let arity = arguments
        .named_children(&mut cursor)
        .filter(|argument| {
            matches!(
                argument.kind(),
                "parameter" | "self_parameter" | "variadic_parameter"
            )
        })
        .count();
    Some(format!("{name}/{arity}"))
}

fn elixir_definition(node: Node<'_>, text: &str) -> bool {
    matches!(call_name(node, text), Some("def" | "defp"))
}

fn elixir_name(module: &str, definition: Node<'_>, text: &str) -> Option<String> {
    let mut signature = child(definition, "arguments")?.named_child(0)?;
    if operator(signature, text) == Some("when") {
        signature = signature.child_by_field_name("left")?;
    }
    let (name, arity) = match signature.kind() {
        "identifier" => (bytes(signature, text)?, 0),
        "call" => (
            call_name(signature, text)?,
            child(signature, "arguments")?.named_child_count(),
        ),
        _ => return None,
    };
    let plain = name.trim_end_matches(['?', '!']);
    if !valid_module(plain) || plain.contains('.') {
        return None;
    }
    Some(format!("{module}.{name}/{arity}"))
}

fn operator<'a>(node: Node<'_>, text: &'a str) -> Option<&'a str> {
    bytes(node.child_by_field_name("operator")?, text)
}

fn count(kind: LanguageKind, definition: Node<'_>, text: &str) -> u32 {
    let mut branches = 1;
    walk(definition, |node| {
        let nested = match kind {
            LanguageKind::Rust => node.kind() == "function_item",
            LanguageKind::Elixir => elixir_definition(node, text),
        };
        if node != definition && (nested || boundary(kind, node, text)) {
            return false;
        }
        let decision = match kind {
            LanguageKind::Rust => {
                matches!(
                    node.kind(),
                    "if_expression" | "while_expression" | "for_expression" | "match_arm"
                ) || node.kind() == "match_pattern"
                    && node.child_by_field_name("condition").is_some()
                    || node.kind() == "binary_expression"
                        && matches!(operator(node, text), Some("&&" | "||"))
            }
            LanguageKind::Elixir => {
                node.kind() == "stab_clause"
                    || matches!(
                        call_name(node, text),
                        Some("if" | "unless" | "for" | "with")
                    )
                    || node.kind() == "binary_operator"
                        && matches!(
                            operator(node, text),
                            Some("when" | "and" | "or" | "&&" | "||")
                        )
            }
        };
        branches += u32::from(decision);
        true
    });
    branches
}
