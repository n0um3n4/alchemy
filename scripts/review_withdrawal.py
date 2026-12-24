"""Cross-check archived ACKcident admission, recovery and rollback observations."""
from hashlib import sha256
import re
from typing import NamedTuple

from demo import checked_json
from review_ack import (BACKENDS, check_audit, check_counts, check_matrix, check_restart,
                        check_run, counts, natural, require)


class Call(NamedTuple):
    number: int
    name: str
    arguments: dict
    result: dict


def message(frame, stream):
    require(frame["stream"] == stream and "text" in frame, "Missing wire message")
    raw = frame["text"].encode("utf8")
    require(len(raw) == frame["bytes"] and sha256(raw).hexdigest() == frame["sha256"],
            "Wire frame size or digest mismatch")
    body = checked_json(raw, "wire message")
    require(body["jsonrpc"] == "2.0" and natural(body["id"]), "Invalid wire envelope")
    return body


def calls(frames):
    require(len(frames) % 2 == 0, "Unpaired wire message")
    result = []
    previous = None
    for request, response in zip(frames[::2], frames[1::2]):
        req = message(request, "stdin")
        number = req["id"]
        require(previous is None or number == previous + 1, "Missing or repeated wire request")
        previous = number
        if req["method"] == "tools/list" and "text" not in response:
            # The wire recorder keeps only length and digest above 4 KiB.
            require(not result and response["stream"] == "stdout" and response["bytes"] > 4096
                    and re.fullmatch("[a-f0-9]{64}", response["sha256"]), "Invalid discovery record")
            continue
        reply = message(response, "stdout")
        require(reply["id"] == number, "Mismatched wire response")
        if req["method"] in ("server/discover", "tools/list") and not result:
            continue
        require(req["method"] == "tools/call" and "error" not in reply, "Unexpected wire operation")
        body = reply["result"]
        content = body["content"]
        require(body["isError"] is False and len(content) == 1 and content[0]["type"] == "text"
                and checked_json(content[0]["text"].encode(), "wire result") == body["structuredContent"],
                "Inconsistent tool result")
        result.append(Call(number, req["params"]["name"], req["params"]["arguments"], body["structuredContent"]))
    return result


def status(row):
    return {key: row[key] for key in ("run_id", "state", "attempt_count", "history_id", "trace_id")}


def arguments(row):
    request = {key: row[key] for key in ("backend", "scenario", "variant", "seed")}
    request["request_key"] = row["request_key"] if "request_key" in row else row["key"]
    return request


def check_artifacts(stored, rows):
    for kind, field in (("histories", "history_id"), ("failure_traces", "trace_id")):
        digests = stored[kind]
        require(set(digests) == {row[field] for row in rows}
                and all(re.fullmatch("[a-f0-9]{64}", digest) for digest in digests.values()),
                "Incomplete preserved artifact inventory")


def check_canary(rows, audit, seen):
    require(len(rows) == 50, "Incomplete canary")
    for backend in BACKENDS:
        # The pinned shuffle appends the first seed-3 case (after ack, naive).
        expected = {(cell, seed) for cell in range(8) for seed in range(3)} | {(6, 3)}
        for row in (item for item in rows if item["backend"] == backend):
            cell = check_run(row, seen)
            seed = row["seed"]
            require((cell, seed) in expected and row["group"] == "canary"
                    and row["key"] == f"canary_{backend}_case_{cell}_{seed}"
                    and natural(row["elapsed_ms"]) and row["elapsed_ms"] <= 30000, "Unexpected canary case")
            expected.remove((cell, seed))
        require(not expected, "Missing canary cases")
    check_audit(audit, len(rows))


def handoff(report, seen):
    rows = report["cases"]
    require(len(rows) >= 51 and len(report["restarts"]) == 1, "Missing rollback checkpoint")
    check_canary(rows[:50], report["canary_audit"], seen)
    check_artifacts(report["preserved_artifacts"], rows[:50])
    recovery, smoke = report["restarts"][0], rows[50]
    check_restart(recovery, 3, seen)
    require(report["withdrawn"] == {key: recovery[key] for key in ("run_id", "backend", "phase", "expected_counts")},
            "Controller stopped at a different checkpoint")
    require(check_run(smoke, seen) == 1 and smoke["backend"] == "otp" and smoke["seed"] == 0
            and smoke["group"] == smoke["request_key"] == "rollback_one_slot", "Unexpected one-slot run")

    before = calls(report["withdrawal_transcript"])
    after = calls(report["rollback_transcript"])
    require(len(before) == 2 and len(after) >= 4, "Incomplete rollback transcript")
    saved = next(row for row in reversed(rows[:50]) if row["backend"] == "rabbitmq")
    saved_status = ("ackcident_status", {"run_id": saved["run_id"]}, status(saved))
    require(before[0][1:] == after[1][1:] == saved_status, "Saved status changed across withdrawal")
    run = recovery["run_id"]
    request = {"scenario": "no_fault", "variant": "naive", "backend": "rabbitmq", "seed": 3,
               "request_key": "restart_3"}
    require(before[1][1:] == ("ackcident_run", request, {"state": "admitted", "run_id": run})
            and after[0][1:] == ("ackcident_status", {"run_id": run}, recovery["status"]),
            "Unmatched recovery transcript")
    require(after[2][1:] == ("ackcident_run", arguments(smoke), {"state": "admitted", "run_id": smoke["run_id"]}),
            "Wrong smoke admission")
    for poll in after[3:]:
        require(poll.name == "ackcident_status" and poll.arguments == {"run_id": smoke["run_id"]}
                and poll.result["run_id"] == smoke["run_id"], "Unrelated smoke status")
    require(all(poll.result["state"] in ("admitted", "running", "reconciling") for poll in after[3:-1]),
            "Smoke status changed after termination")
    require(after[-1].result == status(smoke), "Smoke run did not complete")
    return {"recovery_ms": recovery["recovery_ms"], "saved_pairs": 50, "interrupted": recovery["failure_code"],
            "last_candidate_request": before[-1].number, "last_smoke_request": after[-1].number}


def check_link(report, first, candidate, prior):
    require(report["stage"] == "rollback" and report["pool"] and report["pool"] != first["pool"]
            and report["first_pool"] == first and report["candidate"] == candidate
            and report["previous"] == prior and report["previous_trials_per_cell"] == 125,
            "Wrong package, canary digest or rollback pool")


def check_rollback(report, seen):
    rows = report["cases"][51:]
    require(report["passed"] is True and "failure" not in report and len(rows) == 2000,
            "Incomplete rollback matrix")
    for backend in BACKENDS:
        check_matrix([row for row in rows if row["backend"] == backend], seen, group="previous", backend=backend)
    require(report["matrix_journal_runs"] == {"otp": 1000, "rabbitmq": 1000}
            and natural(report["remaining_broker_queues"]) and report["remaining_broker_queues"] == 0,
            "Rollback journal or broker cleanup mismatch")
    check_audit(report["audit"], len(report["cases"]) + 1)


def excluded_wave(report):
    """Recover the four original inputs from the failed older controller, in admission order."""
    failure = report["failed_wave"]
    require(report["passed"] is False and "failure" in report and failure["backend"] == "otp"
            and failure["stage"] == "previous" and len(failure["observations"]) == 1,
            "Missing excluded controller failure")
    overdue = failure["observations"][0]
    require(overdue["state"] == "overdue" and overdue["journal"] == ["running", None, None]
            and natural(overdue["elapsed_ms"]) and overdue["elapsed_ms"] > 30000,
            "Missing overdue case")
    check_counts(overdue["database_counts"], counts(4))
    wave, admitted, latest = {}, {}, {}
    for call in calls(failure["wire"]):
        run = call.result["run_id"]
        if call.name == "ackcident_run":
            key = call.arguments["request_key"]
            require(key not in wave and run not in latest and call.result["state"] == "admitted",
                    "Repeated or missing admission")
            wave[key] = call.arguments
            admitted[key] = run
        else:
            require(call.name == "ackcident_status" and run in latest and call.arguments == {"run_id": run},
                    "Unexpected poll in failed batch")
        latest[run] = call.result
    require(len(wave) == 4 and [request["seed"] for request in wave.values()] == [15, 98, 42, 48]
            and latest[overdue["run_id"]]["state"] == "running"
            and sum(result["state"] == "completed" for result in latest.values()) == 3,
            "Unexpected failed batch")
    require(overdue["key"] == "previous_otp_case_4_15" and admitted[overdue["key"]] == overdue["run_id"]
            and wave[overdue["key"]] == arguments({**overdue, "backend": failure["backend"]}),
            "Overdue input changed")
    batch = report["cases"][-4:]
    require({row["key"]: row["run_id"] for row in batch} == admitted, "Recorded batch differs from admissions")
    for row in batch:
        if row["run_id"] == overdue["run_id"]:
            require(row["state"] == "overdue" and row["elapsed_ms"] == overdue["elapsed_ms"],
                    "Overdue observation differs from case")
        else:
            require(latest[row["run_id"]] == status(row), "Recorded batch differs from terminal status")
    return wave, overdue["elapsed_ms"]


def check_retry(report, wave, before, after, seen):
    require(report["before"] == before and report["after"] == after and report["passed"] is True
            and "failure" not in report and report["changed_input"] == "conflict", "Invalid package retry")
    rows = report["cases"]
    require(len(rows) == len(wave) and {row["key"]: arguments(row) for row in rows} == wave,
            "Retry inputs differ from failed wave")
    expected = {}
    for row in rows:
        cell = check_run(row, seen)
        require(row["key"] == f"previous_otp_case_{cell}_{row['seed']}" and row["backend"] == "otp",
                "Retry scenario changed")
        expected[row["run_id"]] = counts(cell)
    require(report["retries"] == {row["key"]: status(row) for row in rows}, "Retry changed a run or outcome")
    for field in ("before_counts", "after_counts"):
        require(set(report[field]) == set(expected), "Unexpected retry run set")
        for run, count in expected.items():
            check_counts(report[field][run], count)
    check_artifacts(report["before_artifacts"], rows)
    require(report["before_artifacts"] == report["after_artifacts"], "Retry artifacts changed")
    check_audit(report["before_audit"], len(rows))
    check_audit(report["audit"], len(rows))


def withdrawal(images, first, digest, restored, excluded, downgrade, upgrade):
    candidate, prior, older = (images[key] for key in ("candidate", "previous", "earlier"))
    require(first["stage"] == "canary" and first["pool"] and first["passed"] is True
            and "failure" not in first and first["candidate"] == candidate, "Invalid first-pool canary")
    seen = set()
    check_canary(first["cases"], first["canary_audit"], seen)
    link = {"pool": first["pool"], "report_sha256": digest}
    check_link(restored, link, candidate, prior)
    recovery = handoff(restored, seen)
    check_rollback(restored, seen)
    check_link(excluded, link, candidate, older)
    rejected = handoff(excluded, seen)
    wave, elapsed = excluded_wave(excluded)
    check_retry(downgrade, wave, candidate, prior, seen)
    check_retry(upgrade, wave, prior, candidate, seen)
    return {"first_pool_sha256": digest, "canary_per_pool": len(first["cases"]),
            "same_controller": candidate["controller_sha256"] == prior["controller_sha256"],
            "restored": {**recovery, "matrix": restored["matrix_journal_runs"],
                         "reconciled": restored["audit"]["runs_reconciled"]},
            "excluded": {**rejected, "overdue_ms": elapsed},
            "retried_per_direction": len(wave)}
