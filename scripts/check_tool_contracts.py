"""Check proposed tool arguments against the product RFCs and synthetic examples."""

import json
from pathlib import Path
import re

from jsonschema import Draft202012Validator
from referencing import Registry

ROOT = Path(__file__).resolve().parents[1]
INVALID_VALUES = {
    "#/$defs/id": ("", "../fixture", "opaque\n", "a" * 65, 1),
    "#/$defs/cursor": ("", "page\n2", "a" * 513, None),
    "#/$defs/module": ("", "Inventory/Worker", "Inventory.Worker\n", "A" * 129, 1),
    "#/$defs/sequence": (0, -1, 1.5, True, 2**53),
    "#/$defs/seed": (-1, 0.5, True, 2**32),
    "#/$defs/variant": ("other", False),
}


def documented_calls(root):
    names, calls = set(), []
    for path in sorted((root / "docs/servers").glob("*/RFC.md")):
        prefix = path.parent.name + "_"
        body = path.read_text(encoding="utf8")
        names.update(re.findall(rf"^\| `({prefix}[a-z0-9_]+)` \|", body, re.M))
        for block in re.findall(r"^```json\n(.*?)^```$", body, re.M | re.S):
            example = json.loads(block)
            name = example.get("name") if isinstance(example, dict) else None
            if isinstance(name, str) and name.startswith(prefix):
                names.add(name)
                calls.append((name, example.get("arguments"), path))

    path = root / "docs/operations/integration.md"
    for name, args in re.findall(r"`([a-z][a-z0-9_]*)\((\{[^`\n]*\})\)`", path.read_text(encoding="utf8")):
        calls.append((name, json.loads(args), path))
    return names, calls


def expect(validator, arguments, accepted, label):
    if validator.is_valid(arguments) != accepted:
        outcome = "accept" if accepted else "reject"
        raise ValueError(f"{label}: expected schema to {outcome} arguments")


def invalid_arguments(schema, example):
    yield "extra property", {**example, "unexpected": True}
    yield "positional arguments", [example]
    yield "null arguments", None
    for field in schema.get("required", ()):
        yield f"missing {field}", {key: value for key, value in example.items() if key != field}
    for field, definition in schema.get("properties", {}).items():
        for index, value in enumerate(INVALID_VALUES.get(definition.get("$ref"), ())):
            yield f"invalid {field} {index + 1}", {**example, field: value}


def check_product_inputs(root):
    directory = root / "contracts/v1"
    catalog = json.loads((directory / "tool-inputs.json").read_text(encoding="utf8"))
    examples = json.loads((directory / "tool-input-examples.json").read_text(encoding="utf8"))
    if catalog["schema_version"] != 1:
        raise ValueError("Expected the v1 tool input catalog")

    names, calls = documented_calls(root)
    schemas = catalog["tools"]
    missing, extra = sorted(names - schemas.keys()), sorted(schemas.keys() - names)
    if missing or extra:
        raise ValueError(f"Tool names differ from the product RFCs (missing {missing}, extra {extra})")
    if examples.keys() != schemas.keys():
        raise ValueError("Tool examples and input schemas cover different names")

    validators = {}
    valid_count = invalid_count = 0
    for name, schema in schemas.items():
        if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
            raise ValueError(f"{name}: expected a closed argument object")
        required = set(schema.get("required", ()))
        properties = set(schema.get("properties", {}))
        if not required <= properties:
            raise ValueError(f"{name}: required arguments lack property schemas")
        materialized = {**schema, "$defs": catalog["$defs"]}
        Draft202012Validator.check_schema(materialized)
        validator = Draft202012Validator(materialized, registry=Registry())
        validators[name] = validator
        if not examples[name]:
            raise ValueError(f"{name}: missing a synthetic example")
        for index, arguments in enumerate(examples[name], 1):
            expect(validator, arguments, True, f"{name} example {index}")
            valid_count += 1
        example_fields = [set(arguments) for arguments in examples[name]]
        if required not in example_fields or properties not in example_fields:
            raise ValueError(f"{name}: examples must cover required-only and all arguments")
        for label, arguments in invalid_arguments(schema, examples[name][0]):
            expect(validator, arguments, False, f"{name} {label}")
            invalid_count += 1

    for name, arguments, path in calls:
        if name not in validators:
            raise ValueError(f"{path.relative_to(root)}: unknown tool {name}")
        expect(validators[name], arguments, True, f"{path.relative_to(root)} {name}")
    return len(schemas), valid_count + len(calls), invalid_count


def check_probe_schema(root):
    probe = json.loads((root / "contracts/v1/probe-tool.json").read_text(encoding="utf8"))
    for field in ("inputSchema", "outputSchema"):
        Draft202012Validator.check_schema(probe[field])


if __name__ == "__main__":
    tools, accepted, rejected = check_product_inputs(ROOT)
    check_probe_schema(ROOT)
    print(f"Checked {tools} proposed tool inputs against {accepted} accepted and {rejected} rejected cases.")
