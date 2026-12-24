"""Rehearse the canary and escalation runbook on a virtual clock without contacting anyone."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path

from .canary import Observation, assess


CANDIDATE = sha256(b"synthetic candidate manifest").hexdigest()
RECOVERY = sha256(b"synthetic recovery inventory").hexdigest()


def response(report):
    if report["status"] != "stop":
        return []
    roles = ["incident_lead", "recovery_owner"]
    if any(item["reason"] in {"secret_exposure", "ownership_breach"} for item in report["findings"]):
        roles.append("security_intake")
    return roles


def exercise_escalation(result, inboxes):
    """Put a minimal synthetic incident in the designated local inboxes."""
    roles = response(result)
    if not roles or any(role not in inboxes for role in roles):
        raise ValueError("Missing stop or unassigned role")
    incident = {key: result[key] for key in ("candidate", "recovery", "findings")}
    for role in roles:
        inboxes[role].append(incident)
    recipients = sorted(role for role, messages in inboxes.items() if messages == [incident])
    if recipients != sorted(roles):
        raise ValueError("Incorrect synthetic incident routing")
    return {"recipients": recipients, "external_delivery": False, "incident": incident,
            "operator_actions": ["disable_admission", "preserve_evidence", "revoke_grant",
                                 "isolate_resources", "page_owner"]}


def replay():
    first = Observation("isolated", 0, CANDIDATE, RECOVERY, "pass", True)
    second = replace(first, pool="second", at=1)
    cases = {}

    def exercise(name, tail, expected, reason=None, *, until=None, enabled=True):
        samples = [first, second, *tail]
        result = assess(samples, candidate=CANDIDATE, recovery=RECOVERY,
                        as_of=samples[-1].at if until is None else until, second_enabled=enabled)
        if (result["status"] != expected or result["recovery"] != RECOVERY
                or reason and not any(item["reason"] == reason for item in result["findings"])):
            raise ValueError(f"Unexpected canary decision for {name}")
        cases[name] = {**result, "route": response(result)}

    full_day = [replace(pool, at=t) for t in range(301, 86402, 300) for pool in (first, second)]
    exercise("continuous", [replace(first, at=2), *full_day], "observed")
    exercise("missed_check", [], "incomplete", "missed_smoke", until=301)
    exercise("disabled_pool", [], "stop", "ownership_breach", enabled=False)
    exercise("missing_telemetry", [replace(first, at=300, telemetry=False), replace(second, at=301)],
             "pause", "missing_telemetry", until=600)
    exercise("failed_smokes", [replace(second, at=10, smoke="fail"), replace(first, at=15),
                               replace(second, at=20, smoke="fail"), replace(second, at=25)],
             "pause", "failed_smokes")
    exercise("queue_age", [replace(second, at=121, queue_high_seconds=120)], "pause", "queue_age")
    exercise("product_threshold", [replace(first, at=10, alerts=("product_threshold",))],
             "pause", "product_threshold")
    exercise("evidence_mismatch", [replace(first, at=10, candidate="0" * 64)], "stop", "evidence_mismatch")
    exercise("changed_baseline", [replace(second, at=20, recovery="0" * 64)], "stop", "evidence_mismatch")
    for reason in ("secret_exposure", "ownership_breach", "destructive_effect", "leaked_resource", "stale_write"):
        exercise(reason, [replace(second, at=10, alerts=(reason,)), replace(second, at=15)], "stop", reason)

    # Inject one extra reservation into the idempotent synthetic case.
    counts = {"expected": 1, "observed": 2}
    alerts = ("correctness_regression",) if counts["expected"] != counts["observed"] else ()
    exercise("correctness_regression", [replace(first, at=10, alerts=alerts)], "stop", "correctness_regression")
    inboxes = {"incident_lead": [], "recovery_owner": [], "security_intake": []}
    escalation = exercise_escalation(cases["correctness_regression"], inboxes)
    return {"simulation": True, "clock": "virtual_seconds", "cases": cases,
            "reservation_control": counts, "escalation": escalation}


if __name__ == "__main__":
    report = replay()
    output = Path("dist/canary-drill.json")
    output.parent.mkdir(exist_ok=True)
    output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf8")
    print(f"{len(report['cases'])} simulated cases passed. Local drill report written to {output}")
