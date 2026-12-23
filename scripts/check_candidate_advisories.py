"""Record public advisories for the dependency versions in verified candidate archives."""

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import tarfile
from time import sleep
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from package_candidates import MANIFEST, checksum, encoded, require, verify


OSV = "https://api.osv.dev/v1/querybatch"
PURL = re.compile(r"pkg:(cargo|hex)/[A-Za-z0-9_.-]+@[A-Za-z0-9.+_-]+")
BATCH = 100
MAX_PAGES = 16
MAX_RESPONSE = 2 * 1024 * 1024


def packages_by_component(directory, manifest):
    packages = {}
    for product, package in manifest["packages"].items():
        with tarfile.open(directory / package["file"], "r:gz") as archive:
            with archive.extractfile("bom.cdx.json") as file:
                inventory = json.load(file)
        for component in inventory["components"]:
            purl = component["purl"]
            require(PURL.fullmatch(purl), "candidate inventory contains an unsupported package identifier")
            packages.setdefault(purl, {})[product] = package["sha256"]
    return packages


def query(batch):
    request = Request(OSV, data=encoded({"queries": batch}),
                      headers={"Content-Type": "application/json"})
    for attempt in range(3):
        try:
            with urlopen(request, timeout=20) as response:
                body = response.read(MAX_RESPONSE + 1)
            break
        except HTTPError as failure:
            if failure.code not in {429, 500, 502, 503, 504} or attempt == 2:
                raise
        except (URLError, TimeoutError):
            if attempt == 2:
                raise
        sleep(2 ** attempt)
    require(len(body) <= MAX_RESPONSE, "OSV response exceeds the scan limit")
    matches = json.loads(body)["results"]
    require(len(matches) == len(batch), "OSV returned an incomplete batch")
    return matches


def scan(versions, found):
    for start in range(0, len(versions), BATCH):
        pending = [{"package": {"purl": purl}} for purl in versions[start:start + BATCH]]
        for _ in range(MAX_PAGES):
            if not pending:
                break
            next_page = []
            for request, result in zip(pending, query(pending), strict=True):
                purl = request["package"]["purl"]
                if result.get("vulns"):
                    found.setdefault(purl, []).extend(
                        {"id": row["id"], "modified": row["modified"]} for row in result["vulns"]
                    )
                if token := result.get("next_page_token"):
                    next_page.append({**request, "page_token": token})
            pending = next_page
        require(not pending, "public advisory scan exceeded its page limit")


def main(directory, output):
    manifest = verify(directory)
    packages = packages_by_component(directory, manifest)
    versions = sorted(packages)
    report = {
        "source_commit": manifest["source_commit"], "manifest_sha256": checksum(directory / MANIFEST),
        "checked_at_utc": datetime.now(timezone.utc).isoformat(), "database": OSV,
        "component_count": len(versions), "queried_purls": versions, "public_advisories": {},
        "scan_completed": False,
    }
    try:
        scan(versions, report["public_advisories"])
        report["scan_completed"] = True
    finally:
        report["matched_packages"] = {purl: packages[purl] for purl in report["public_advisories"]}
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_bytes(encoded(report))
    print(f"Checked {len(versions)} published package versions with OSV, "
          f"{len(report['matched_packages'])} matched")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--output", type=Path, default=Path("dist/candidate-advisories.json"))
    args = parser.parse_args()
    main(args.directory, args.output)
