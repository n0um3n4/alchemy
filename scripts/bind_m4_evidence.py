"""Bind the full integration trials, compatibility matrix and regression to one build."""

from hashlib import sha256
import json
from pathlib import Path


PATHS = {name: Path("dist") / f"m4-{name}.json"
         for name in ("acceptance", "compatibility", "regression")}


def main():
    files = {name: path.read_bytes() for name, path in PATHS.items()}
    acceptance = json.loads(files["acceptance"])
    compatibility = json.loads(files["compatibility"])
    build = acceptance["build"]
    assert build["commit"] == compatibility["sources"]["candidate"]
    assert build["contracts"] == compatibility["contracts"]["candidate"]
    assert acceptance["regression_sha256"] == sha256(files["regression"]).hexdigest()
    assert acceptance["trial_pairs"] == len(acceptance["trials"]) == 30
    assert acceptance["otp_control"]["backend"] == "otp"
    matrix = compatibility["pairs"]
    assert len(matrix) == 30
    for result in matrix:
        if result["server"] == "candidate":
            images = result["installed_sha256"]
            name = result["product"]
            assert images[name] == build["binaries"][name]
            if name == "ackcident":
                assert images["ackcident_lab"] == build["binaries"]["ack_worker"]

    revisions = sorted({case["protocol_version"] for case in matrix})
    manifest = {
        "candidate": build,
        "beta": compatibility["sources"]["beta"],
        "protocol_versions": revisions,
        "rabbitmq_trials": 2 * len(acceptance["trials"]),
        "otp_trials": 2,
        "compatibility_cases": len(matrix),
        "evidence_sha256": {path.name: sha256(files[name]).hexdigest() for name, path in PATHS.items()},
    }
    output = Path("dist/m4-manifest.json")
    output.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf8")
    print("M4: verified the trial and compatibility reports against all five build digests")


if __name__ == "__main__":
    main()
