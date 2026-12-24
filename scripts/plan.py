"""Index Markdown stories, verify references and inspect release evidence."""
import argparse
import csv
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from graphlib import TopologicalSorter
import hashlib
import json
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
PRODUCTS = {"ACK": "ackcident", "PAR": "paradox", "BBX": "blackbox",
            "ENT": "entropy", "SYN": "synapse"}
CODES = {"1": "M2", "2": "M3", "3": "M5"}
MILESTONE = re.compile(r"^## (M[0-6]|[A-Z]{3}-[123]) (.+)$")
ITEM = re.compile(r"^- \[([ xX])\] \*\*([A-Z0-9-]+\.[1-9][0-9]*)\*\* (As a.+)$")
CHECKS = {"contract", "correctness", "security", "performance", "recovery", "packaging"}
GLOBAL = {"integration", "canary", "compatibility", "support", "approval"}


@dataclass
class Story:
    gate: str
    component: str
    milestone: str
    title: str
    story_id: str
    status: str
    user_story: str
    acceptance: str
    source: str
    prerequisites: str = ""


class ValidationError(ValueError):
    """A diagnostic suitable for the local preflight report."""


def require(ok, message):
    if not ok:
        raise ValidationError(message)


def collect(root=ROOT):
    stories, seen, headings = [], set(), set()
    plans = [("suite", "ROADMAP.md", [f"M{i}" for i in range(7)])]
    for prefix, name in PRODUCTS.items():
        plans.append((name, f"docs/servers/{name}/ROADMAP.md", [f"{prefix}-{i}" for i in range(1, 4)]))
    for name, path, expected in plans:
        lines = (root / path).read_text(encoding="utf8").splitlines()
        stage, title = "", ""
        for i, line in enumerate(lines):
            if m := MILESTONE.fullmatch(line):
                stage, title = m.groups()
                require(stage in expected and stage not in headings, f"Bad stage {stage} in {path}")
                headings.add(stage)
            if not line.startswith("- [") or line[3:5] not in (" ]", "x]", "X]"):
                continue
            m = ITEM.fullmatch(line)
            require(m and stage, f"Bad story {path} line {i+1}")
            mark, sid, story = m.groups()
            require(sid not in seen and sid.split(".")[0] == stage, f"Bad ID {sid}")
            seen.add(sid)
            require(i+1 < len(lines) and lines[i+1].startswith("  - "), f"Missing evidence {sid}")
            evidence = lines[i+1][4:].removeprefix("**Acceptance** · ").strip()
            require(len(evidence) >= 35, f"Short evidence {sid}")
            gate = stage if name == "suite" else CODES[stage[-1]]
            stories.append(Story(gate, name, stage, title, sid, "done" if mark.lower() == "x"
                                 else "open", story, evidence, path))
        require(set(expected) <= {s.milestone for s in stories}, f"Empty stage in {path}")
    graph = json.loads((root / "planning/milestones.json").read_text())
    validate_graph(graph, stories)
    order = list(graph)
    for story in stories:
        story.prerequisites = " ".join(graph[story.milestone]["after"])
    return sorted(stories, key=lambda s: order.index(s.milestone))


def validate_graph(graph, stories):
    stages = {s.milestone for s in stories}
    require(set(graph) == stages, "roadmap and milestone manifest disagree")
    deps = {k: v["after"] for k, v in graph.items()}
    require(all(set(parents) <= stages for parents in deps.values()), "unknown prerequisite")
    list(TopologicalSorter(deps).static_order())
    for stage, entry in graph.items():
        expected = {f"{stage}.{n}" for n in range(1, entry["stories"] + 1)}
        actual = {s.story_id for s in stories if s.milestone == stage}
        require(actual == expected, f"review story count and IDs for {stage}")


def actionable(stories):
    pending = {s.milestone for s in stories if s.status != "done"}
    for story in stories:
        if story.status != "done" and pending.isdisjoint(story.prerequisites.split()):
            yield story


def docs(root=ROOT):
    paths = list(root.glob("*.md")) + list((root / "docs").rglob("*.md"))
    paths += list((root / "examples").rglob("*.md"))
    for path in paths:
        body = path.read_text(encoding="utf8")
        for chunk in re.findall(r"\x60{3}json\n(.*?)\n\x60{3}", body, re.S):
            json.loads(chunk)
        for ref in re.findall(r"\]\(([^)\s]+)\)", body):
            if ref.startswith(("https://", "http://", "#", "mailto:")):
                continue
            target = (path.parent / ref.split("#")[0]).resolve()
            require(target.is_relative_to(root) and target.is_file(), f"{path.name} broken link {ref}")
    return len(paths)


def write_csv(stories, path):
    path.parent.mkdir(exist_ok=True, parents=True)
    with path.open("w", newline="", encoding="utf8") as f:
        w = csv.DictWriter(f, fieldnames=list(asdict(stories[0])), lineterminator="\n")
        w.writeheader()
        w.writerows(asdict(s) for s in stories)


def unique_fields(pairs):
    fields = dict(pairs)
    require(len(fields) == len(pairs), "duplicate evidence field")
    return fields


def verify_evidence(directory, component):
    """Validate reviewed report inventory and hashes. Signing is a separate external control."""
    manifest = directory / f"{component}.json"
    require(not directory.is_symlink() and not manifest.is_symlink() and manifest.is_file(),
            "evidence missing or linked")
    data = json.loads(manifest.read_text(encoding="utf8"), object_pairs_hook=unique_fields)
    require(data["component"] == component, "wrong evidence component")
    require(re.fullmatch(r"[0-9a-f]{64}", data["build_sha256"]), "bad build digest")
    require(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", data["commit"]), "bad source ID")
    require(data["status"] == "approved" and data["owner"].strip() and data["reviewer"].strip()
            and data["owner"].strip().casefold() != data["reviewer"].strip().casefold(),
            "missing independent approval")
    when = datetime.fromisoformat(data["approved_utc"].replace("Z", "+00:00"))
    require(when.tzinfo is not None and when <= datetime.now(timezone.utc), "invalid approval time")
    required = GLOBAL if component == "suite" else CHECKS
    require(isinstance(data["checks"], dict) and set(data["checks"]) == required, "wrong check set")
    if component == "suite":
        require(isinstance(data["packages"], dict) and set(data["packages"]) == set(PRODUCTS.values()),
                "wrong package set")
    for check, entry in data["checks"].items():
        require(entry["result"] == "pass", f"{check} failed")
        path = Path(entry["report"])
        require(not path.is_absolute() and ".." not in path.parts, "invalid report")
        file = directory
        for part in path.parts:
            file /= part
            require(not file.is_symlink(), "invalid report")
        require(file.is_file() and 0 < file.stat().st_size <= 1_048_576, "invalid report")
        require(hashlib.sha256(file.read_bytes()).hexdigest() == entry["sha256"], "report hash mismatch")
    return data


def release(stories, directory):
    pending = [s.story_id for s in stories if s.status != "done"]
    blockers = []
    if pending:
        blockers.append(f"{len(pending)} stories open ({', '.join(pending)})")
    records = {}
    for name in [*PRODUCTS.values(), "suite"]:
        try:
            records[name] = verify_evidence(directory, name)
        except ValidationError as exc:
            blockers.append(f"{name} {exc}")
        except (ValueError, TypeError, KeyError, OSError, AttributeError, RecursionError, OverflowError):
            blockers.append(f"{name} malformed or unreadable evidence")
    if len({record["commit"] for record in records.values()}) > 1:
        blockers.append("different source revisions")
    if suite := records.get("suite"):
        for name, digest in suite["packages"].items():
            if name in records and records[name]["build_sha256"] != digest:
                blockers.append(f"{name} wrong package digest")
    require(not blockers, "\nBLOCKED  ".join(blockers))
    print("Evidence inventory matches. External signature and release review still required.")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("command", choices=["check", "status", "backlog", "release", "next", "fresh"])
    args = ap.parse_args()
    stories = collect()
    if args.command == "check":
        print(f"Checked {len(stories)} stories, {len(set(s.milestone for s in stories))} milestones,"
              f" {docs()} documents and their local links.")
    elif args.command == "next":
        for s in actionable(stories):
            print(f"{s.story_id:10} {s.user_story}")
    elif args.command == "fresh":
        import tempfile
        with tempfile.TemporaryDirectory() as directory:
            tmp = Path(directory) / "export.csv"
            write_csv(stories, tmp)
            require(tmp.read_bytes() == (ROOT / "planning/backlog.csv").read_bytes(), "Run make backlog")
    elif args.command == "backlog":
        write_csv(stories, ROOT / "planning/backlog.csv")
        print(f"Wrote {len(stories)} stories to planning/backlog.csv")
    elif args.command == "status":
        for gate in sorted(set(s.gate for s in stories)):
            group = [s for s in stories if s.gate == gate]
            done = sum(s.status == "done" for s in group)
            print(f'{gate}   {done:2d}/{len(group):2d} done  {done/len(group):6.1%}   '
                  f'{next(s.title for s in group if s.component == "suite")}')
        done = sum(s.status == "done" for s in stories)
        print(f"All  {done}/{len(stories)} done  {done/len(stories):6.1%}   Roadmap stories")
    else:
        release(stories, ROOT / "planning/evidence")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, ValueError, TypeError, OSError, AttributeError) as exc:
        print(f"BLOCKED  {exc}", file=sys.stderr)
        sys.exit(1)
