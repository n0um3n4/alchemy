"""Render a single reading copy of the roadmap with links between chapters."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]
PARTS = [
    ("Suite roadmap", "ROADMAP.md"),
    ("First sprint", "docs/engineering/first-sprint.md"),
    *[(f"{p} milestones",f"docs/servers/{p.lower()}/ROADMAP.md")
      for p in ["ACKcident","Paradox","Blackbox","Entropy","Synapse"]],
    ("Integration rehearsal", "docs/operations/integration.md"),
    ("Production qualification", "docs/operations/production.md"),
    ("Rust engineering", "docs/engineering/rust.md"),
    ("Elixir and OTP engineering", "docs/engineering/elixir.md"),
    ("Protocol RFC", "docs/rfc/001-mcp.md"),
    ("Evidence RFC", "docs/rfc/002-evidence.md"),
    ("Release RFC", "docs/rfc/003-release.md"),
    ("Process boundaries ADR", "docs/adr/001-boundaries.md"),
    ("Authority ADR", "docs/adr/002-authority.md"),
    ("Verdicts ADR", "docs/adr/003-verdicts.md"),
    *[(f"{p} {doc}",f"docs/servers/{p.lower()}/{doc}.md")
      for p in ["ACKcident","Paradox","Blackbox","Entropy","Synapse"] for doc in ["RFC","ADR"]],
    ("Security", "SECURITY.md"),
    ("Contribution workflow", "CONTRIBUTING.md"),
    ("Agent guidance", "AGENTS.md"),
    ("Offline exercise", "examples/duplication/README.md"),
    ("Decision index", "docs/INDEX.md"),
    ("Proposal template", "docs/templates/RFC.md"),
    ("Decision template", "docs/templates/ADR.md"),
    ("Build targets", "Makefile"),
    ("The Unlicense", "LICENSE"),
]


def export():
    sections = [(f"{n:02} {title}", ROOT / src) for n, (title, src) in enumerate(PARTS, 1)]
    anchors = {path: "#" + title.lower().replace(" ", "-") for title, path in sections}
    booklet = ["# Alchemy", "**Engineering roadmap and design handbook**  \n"
               "Five MCP servers  ·  Rust and Elixir/OTP  ·  Target 1.0.0  ·  The Unlicense",
               "This is a reading copy of the development plan. The accompanying starter repository "
               "contains the executable examples, JSON schemas, backlog and build environment. "
               "The servers and production results are planned work. Sections 01–09 give the delivery "
               "sequence and release tests. Subsequent sections cover engineering and design decisions.",
               "## Contents",
               "\n".join(f"- [{t}]({anchors[p]})" for t, p in sections)]
    for title, path in sections:
        body = path.read_text(encoding="utf8").strip()
        if path.suffix == ".md":
            def fix(match):
                label, ref = match.groups()
                if ref.startswith(("https://","http://","#")):
                    return match.group(0)
                dest = (path.parent / ref.split("#")[0]).resolve()
                if dest in anchors:
                    return f"[{label}]({anchors[dest]})"
                return f"{label} (`{dest.relative_to(ROOT)}`)"
            body = re.sub(r"\[([^\]\n]+)\]\(([^)\s]+)\)", fix, body)
            body = re.sub(r"^(#{1,5}) ", r"##\1 ", body, flags=re.M)
        else:
            lang = "makefile" if path.name == "Makefile" else "text"
            body = f"```{lang}\n{body}\n```"
        booklet.extend(["---", f"## {title}", body, "[Back to contents](#contents)"])
    output = ROOT / "dist" / "Alchemy-Roadmap.md"
    output.parent.mkdir(exist_ok=True)
    output.write_text("\n\n".join(booklet) + "\n", encoding="utf8")
    print(f"Exported {len(sections)} chapters to dist/{output.name}")


if __name__ == "__main__":
    export()
