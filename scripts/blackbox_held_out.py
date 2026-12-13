"""Generate labeled synthetic Blackbox release cases from declared scenarios."""

import argparse
import json
from pathlib import Path
from random import Random

from test_blackbox_deployment import cohort


SEED = 42980351
REVISION = "blackbox_held_out_v1"
CLASSES = (("positive", 100), ("negative", 100), ("ambiguous", 50))


def trace_case(source, label, number, rng):
    key = f"inventory_{rng.randrange(100, 10_000)}"
    first = ("committed", key, 1)
    next_attempt = ("redelivered", key, 2)
    if label == "positive":
        events = [first, ("worker_crashed", key, 1), next_attempt, ("committed", key, 2)]
    elif label == "negative":
        control = [("deduplicated", key, 2), ("committed", key, 1), ("committed", key + "_other", 2)]
        events = [first, ("worker_crashed", key, 1), next_attempt, control[number % len(control)]]
    else:
        events = [first, ("worker_crashed", key, 1), next_attempt]
    rows = [{"seq": index + int(label == "ambiguous" and index == 3), "event": event,
             "operation_id": order, "attempt": attempt}
            for index, (event, order, attempt) in enumerate(events, 1)]
    return {"schema_version": 1, "kind": "failure_trace", "artifact_id": source,
            "run_id": "run_" + source, "producer": "ackcident", "payload": {"events": rows}}


def deployment_case(source, label, number, rng):
    minute = rng.randrange(30, 500)
    counts = [100 * rng.randrange(1, 6), 100 * rng.randrange(1, 6)]
    before_rate = rng.randrange(1, 35)
    delta = rng.randrange(5, 22) if label == "positive" else rng.randrange(-before_rate, 5)
    rows = [
        cohort(1, minute - 10, "reserve", counts[0], counts[0] * before_rate // 100),
        cohort(2, minute - 10, "list", counts[1], counts[1] // 10),
        cohort(4, minute, "reserve", counts[0], counts[0] * (before_rate + delta) // 100),
        cohort(5, minute, "list", counts[1], counts[1] // 10),
    ]
    deployed = [{"id": source, "service": "inventory", "minute": minute, "seq": 3}]
    if label == "ambiguous":
        match number % 5:
            case 0:
                rows[2]["covered"] = False
            case 1:
                rows[3]["sampling_ppm"] = 500_000
            case 2:
                rows[3]["requests"] *= 2
            case 3:
                rows[0]["requests"] = 99
                rows[0]["errors"] = 99 * before_rate // 100
            case 4:
                deployed.append({"id": source + "_second", "service": "inventory", "minute": minute + 2, "seq": 6})
    rng.shuffle(rows)
    return {"schema_version": 1, "deployments": deployed, "cohorts": rows}


def queue_case(source, rule, label, number, rng):
    minute = rng.randrange(20, 500)
    base = rng.randrange(5, 300)
    if rule == "rising_backlog" and label == "positive":
        step = rng.randrange(10, 40)
        depths = [base + n * step for n in range(6)]
    elif rule == "rising_backlog":
        depths = [base + n * 9 for n in range(6)] if number % 2 else [base + n for n in (0, 20, 40, 39, 60, 80)]
    else:
        depths = [base + n * rng.randrange(0, 7) for n in range(6)]
    increment = 5 * rng.randrange(4, 16)
    if rule == "retry_burst" and label == "positive":
        retries_per_minute = rng.randrange(increment // 5 + 1, increment)
    else:
        retries_per_minute = rng.randrange(0, increment // 5 + 1)
    start_attempt = rng.randrange(300, 700)
    start_retry = rng.randrange(0, 45)
    rows = [{"queue": source, "minute": minute + index, "seq": index + 1, "depth": depth,
             "attempts": start_attempt + index * increment, "retries": start_retry + index * retries_per_minute}
            for index, depth in enumerate(depths)]
    if label == "ambiguous":
        if number % 2:
            rows.pop(2)
        else:
            rows[3]["attempts"] = rows[3]["retries"]
    rng.shuffle(rows)
    return {"schema_version": 1, "samples": rows}, str(minute + 5)


RULES = ("duplicate_commit", "deployment_regression", "rising_backlog", "retry_burst")


def corpus():
    rng = Random(SEED)
    for rule_index, rule in enumerate(RULES):
        for label, count in CLASSES:
            for number in range(count):
                source = f"held_{rule_index}_{label}_{number}"
                if rule_index == 0:
                    fixture = trace_case(source, label, number, rng)
                    options = []
                elif rule_index == 1:
                    fixture = deployment_case(source, label, number, rng)
                    options = [source, "reserve"]
                else:
                    fixture, finish = queue_case(source, rule, label, number, rng)
                    options = [source, finish]
                yield {"rule": rule, "label": label, "source": source, "fixture": fixture, "options": options}


def encode(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(encode({"revision": REVISION, "seed": SEED, "cases": list(corpus())}) + b"\n")
