"""Exercise the two frozen client revisions against independent server installs."""

import argparse
import asyncio
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path
import shlex
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
PAIRS = (
    ("candidate", "candidate"),
    ("candidate", "beta"),
    ("beta", "candidate"),
)


def commit(path):
    return subprocess.check_output(["git", "-C", path, "rev-parse", "HEAD"], text=True).strip()


async def inner(client_root, server_root, version, product, output):
    sys.path.insert(0, str(Path(client_root) / "scripts"))
    # Load the selected release's actual client and its own pinned contract files.
    import test_m2_install as client

    client.ROOT = Path(server_root)
    client.MODERN = version
    result = await client.verify(product)
    Path(output).write_text(json.dumps(result) + "\n", encoding="utf8")


def pair(tmp, namespace, client, server, version, product, roots):
    output = tmp / f"{client}-{server}-{version}-{product}.json"
    command = [*namespace, sys.executable, __file__, "--inner", str(roots[client]),
               str(roots[server]), version, product, str(output)]
    process = subprocess.run(command, capture_output=True, timeout=45)
    assert process.returncode == 0 and not process.stderr, (
        client, server, version, product, process.stderr.decode(errors="replace")[-4096:],
    )
    result = json.loads(output.read_bytes())
    assert result["product"] == product and result["protocol_version"] == version and result["exit_code"] == 0
    return {"client": client, "server": server, **result}


def main(baseline, namespace):
    from test_m2_install import PRODUCTS
    from check_stdio import LEGACY, MODERN

    roots = {"candidate": ROOT, "beta": baseline.resolve()}
    identities = {name: commit(path) for name, path in roots.items()}
    assert len(set(identities.values())) == 2
    contracts = {
        name: {file: sha256((path / "contracts/v1" / file).read_bytes()).hexdigest()
               for file in ("duplication.schema.json", "tool-inputs.json", "tool-results.json")}
        for name, path in roots.items()
    }
    with TemporaryDirectory(prefix="alchemy-mixed-releases-") as directory, ThreadPoolExecutor(2) as threads:
        tmp = Path(directory)
        pending = [
            threads.submit(pair, tmp, namespace, client, server, version, product, roots)
            for client, server in PAIRS
            for version in (MODERN, LEGACY)
            for product in PRODUCTS
        ]
        results = [job.result() for job in pending]
    for product in PRODUCTS:
        for version in (MODERN, LEGACY):
            images = {item["client"]: item["installed_sha256"] for item in results
                      if item["server"] == "candidate" and item["product"] == product
                      and item["protocol_version"] == version}
            assert images["candidate"] == images["beta"], (product, version)
    path = Path("dist/m4-compatibility.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"sources": identities, "contracts": contracts, "pairs": results},
                               indent=2) + "\n", encoding="utf8")
    print(f"M4: {len(results)} client, server, and protocol combinations passed")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--inner"]:
        asyncio.run(inner(*sys.argv[2:]))
        raise SystemExit(0)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--beta-root", required=True, type=Path)
    parser.add_argument("--namespace", required=True)
    args = parser.parse_args()
    main(args.beta_root, shlex.split(args.namespace))
