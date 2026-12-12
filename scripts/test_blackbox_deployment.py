"""Check Blackbox's deployment rule against labeled, synthetic cohorts."""

from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_blackbox import MARKERS, run


def cohort(seq, start, operation, requests, errors, **changes):
    return {
        "seq": seq, "service": "inventory", "operation": operation,
        "from_minute": start, "to_minute": start + 10, "requests": requests,
        "errors": errors, "sampling_ppm": 1_000_000, "covered": True, **changes,
    }


def fixture():
    return {
        "schema_version": 1,
        "deployments": [{"id": "rel_2", "service": "inventory", "minute": 50, "seq": 3,
                         "notes": MARKERS[3]}],
        "cohorts": [
            cohort(1, 40, "reserve", 100, 2, raw_attribute=MARKERS[0]),
            cohort(2, 40, "list", 200, 4),
            cohort(5, 50, "list", 200, 4),
            cohort(4, 50, "reserve", 100, 7),
        ],
    }


def cases():
    def mutation(name, label, reason, changes):
        case = deepcopy(fixture())
        changes(case)
        return name, label, reason, case

    return [
        ("regression", "correlated", "error_rate_increased", fixture()),
        mutation("below", "no_finding", "below_threshold", lambda case: case["cohorts"][3].update(errors=6)),
        mutation("unrelated", "abstained", "unrelated_deployment",
                 lambda case: case["deployments"][0].update(service="shipping")),
        mutation("shift", "abstained", "traffic_shift",
                 lambda case: case["cohorts"][2].update(requests=450)),
        mutation("light", "abstained", "low_volume",
                 lambda case: case["cohorts"][0].update(requests=99)),
        mutation("missing", "abstained", "missing_coverage",
                 lambda case: case["cohorts"][3].update(covered=False)),
        mutation("sampled", "abstained", "incomparable_sampling",
                 lambda case: case["cohorts"][3].update(sampling_ppm=500_000)),
        mutation("overlap", "abstained", "overlapping_deployment",
                 lambda case: case["deployments"].append(
                     {"id": "rel_3", "service": "inventory", "minute": 55, "seq": 6},
                 )),
    ]


def exercise(cwd, state):
    results = []
    fixture_path = cwd / "case.json"
    for name, status, reason, case in cases():
        encoded = json.dumps(case, sort_keys=True).encode()
        fixture_path.write_bytes(encoded)
        manifest = run(cwd, "import-deployment", state, "lab", name, fixture_path)
        assert manifest == {"normalizer": "deployment_v1", "source_sha256": sha256(encoded).hexdigest()}
        report = run(cwd, "deployment", state, "lab", name, "rel_2", "reserve")
        assert (report["status"], report["reason"]) == (status, reason), report
        assert report["rule_revision"] == manifest["normalizer"]
        assert report["source_sha256"] == manifest["source_sha256"]
        if status == "abstained":
            assert "error_rate_change_basis_points" not in report
        if name == "regression":
            assert report["before"] == {"requests": 100, "errors": 2}
            assert report["after"] == {"requests": 100, "errors": 7}
            assert report["error_rate_change_basis_points"] == 500
            assert [item["seq"] for item in report["evidence"]] == [1, 2, 3, 4, 5]
        if name == "below":
            assert report["error_rate_change_basis_points"] == 400
        if name == "light":
            assert report["before"] == {"requests": 99, "errors": 2}
        for reference in report["evidence"]:
            assert reference["source_id"] == name
            record = run(cwd, "deployment-evidence", state, "lab", name, str(reference["seq"]))
            assert record["seq"] == reference["seq"]
            assert record["source_id"] == name
        results.append(report)

    invalid = fixture()
    invalid["cohorts"][1]["seq"] = invalid["cohorts"][0]["seq"]
    fixture_path.write_text(json.dumps(invalid), encoding="utf8")
    run(cwd, "import-deployment", state, "lab", "invalid", fixture_path, error="invalid_input")
    run(cwd, "deployment", state, "lab", "invalid", "rel_2", "reserve", error="unavailable_reference")
    run(cwd, "deployment", state, "foreign", "regression", "rel_2", "reserve", error="unavailable_reference")
    run(cwd, "deployment-evidence", state, "foreign", "regression", "3", error="unavailable_reference")
    for marker in MARKERS:
        assert marker.encode() not in (state / "blackbox.sqlite").read_bytes()
    return results


def main():
    with TemporaryDirectory(prefix="alchemy-blackbox-deployment-") as temporary:
        cwd = Path(temporary).resolve()
        state = cwd / "state"
        state.mkdir(mode=0o700)
        reports = exercise(cwd, state)
    path = Path("dist/bbx-2-deployment.json")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"reports": reports}, indent=2) + "\n", encoding="utf8")
    print("Blackbox deployment: threshold, traffic mix, coverage, and exact source references passed")


if __name__ == "__main__":
    main()
