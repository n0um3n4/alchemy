"""Offline evaluation of redacted, elapsed-time canary samples. No deployment authority."""
from dataclasses import dataclass
import re


DAY = 24 * 60 * 60
CADENCE = 5 * 60
TELEMETRY_LIMIT = 10 * 60
STOP = {"correctness_regression", "ownership_breach", "secret_exposure", "evidence_mismatch",
        "destructive_effect", "stale_write", "leaked_resource"}
PAUSE = {"failed_smokes", "missing_telemetry", "product_threshold", "queue_age"}


@dataclass(frozen=True)
class Observation:
    pool: str
    at: int
    candidate: str
    recovery: str
    smoke: str
    telemetry: bool
    alerts: tuple[str, ...] = ()
    # Duration measured continuously by the Synapse observer above five seconds.
    queue_high_seconds: int = 0


@dataclass
class Pool:
    first: int | None = None
    last: int | None = None
    last_complete: int | None = None
    failures: int = 0
    healthy: bool = False
    count: int = 0


def assess(samples, *, candidate, recovery, as_of, second_enabled=False):
    """Replay a single ordered window. The second pool is disabled unless explicitly enabled."""
    if (type(as_of) is not int or as_of < 0 or type(second_enabled) is not bool
            or not all(isinstance(pin, str) and re.fullmatch("[a-f0-9]{64}", pin)
                       for pin in (candidate, recovery))):
        raise ValueError("Invalid canary plan")
    pools = {"isolated": Pool(), "second": Pool()}
    findings = {}

    def record(pool, reason, at):
        findings.setdefault((pool, reason), {"pool": pool, "reason": reason, "at": at})

    def check_clock(name, state, now):
        if state.last is None:
            if name == "isolated" and now >= TELEMETRY_LIMIT:
                record(name, "missing_telemetry", TELEMETRY_LIMIT)
            return
        if now - state.last > CADENCE:
            record(name, "missed_smoke", state.last + CADENCE + 1)
        since = state.first if state.last_complete is None else state.last_complete
        if now - since >= TELEMETRY_LIMIT:
            record(name, "missing_telemetry", since + TELEMETRY_LIMIT)

    previous = 0
    for sample in samples:
        name, now = sample.pool, sample.at
        if (not isinstance(name, str) or type(now) is not int or not previous <= now <= as_of
                or sample.smoke not in ("pass", "fail", "unknown") or type(sample.telemetry) is not bool
                or type(sample.queue_high_seconds) is not int or sample.queue_high_seconds < 0
                or not isinstance(sample.alerts, tuple) or not all(isinstance(a, str) for a in sample.alerts)
                or not set(sample.alerts) <= STOP | {"product_threshold"}):
            raise ValueError("Invalid observation or elapsed time")
        previous = now
        if name not in pools:
            record("unregistered", "ownership_breach", now)
            continue
        state = pools[name]
        if state.last is not None and now <= state.last:
            raise ValueError("Expected increasing timestamps within each pool")
        for pool, observed in pools.items():
            check_clock(pool, observed, now)
        if state.first is None:
            state.first = now
            first = pools["isolated"]
            if name == "isolated" and now != 0:
                record(name, "missing_start", 0)
            if name == "second" and (not second_enabled or first.first is None or now <= first.first
                                     or not first.healthy or findings):
                record(name, "ownership_breach", now)
        if (sample.candidate, sample.recovery) != (candidate, recovery):
            record(name, "evidence_mismatch", now)
        for alert in sample.alerts:
            record(name, alert, now)
        if sample.queue_high_seconds >= 120:
            record(name, "queue_age", now)
        if sample.smoke == "unknown":
            record(name, "unobserved_smoke", now)
        elif sample.smoke == "fail":
            state.failures += 1
            if state.failures >= 2:
                record(name, "failed_smokes", now)
        else:
            state.failures = 0
        if sample.telemetry:
            state.last_complete = now
        state.healthy = sample.telemetry and sample.smoke == "pass"
        state.last = now
        state.count += 1

    for name, state in pools.items():
        check_clock(name, state, as_of)
    start = pools["second"].first
    reasons = {reason for _, reason in findings}
    status = "incomplete"
    if reasons & STOP:
        status = "stop"
    elif reasons & PAUSE:
        status = "pause"
    elif not reasons and start is not None and all(
            pool.healthy and pool.last >= start + DAY for pool in pools.values()):
        status = "observed"
    return {"status": status, "candidate": candidate, "recovery": recovery, "as_of": as_of,
            "second_started_at": start, "observations": {k: v.count for k, v in pools.items()},
            "findings": sorted(findings.values(), key=lambda item: item["at"])}
