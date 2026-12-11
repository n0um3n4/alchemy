# ADR ACK-001 · Replay named boundaries and inspect the durable ledger

**Status** · Proposed. Decide at M1 after the fixture and recovery review. [RFC](RFC.md) · [Acceptance plan](ROADMAP.md)

## Context

A worker can finish its transaction and die before the queue receives an acknowledgement. Observing two deliveries tells us little about how many reservations survived. Timing-based crash tests also drift with scheduler pressure.

## Decision

Use a Rust controller, explicit worker barriers and an independently queried effect ledger. Pin the schedule revision, seed, fixture digest and worker build. A replay may intentionally switch worker variant while preserving the other inputs. If prerequisites differ, fail with a compatibility error before allocating a slot. Deliberately keep the queue acknowledgement outside the effect transaction so the example exposes the failure window.

## Alternatives and tradeoffs

| Choice | Benefit | Cost behind the decision |
| --- | --- | --- |
| Seeded delays | Easy to retrofit | Scheduling drift changes which side of commit crashes |
| Pure simulation | Fast exhaustive exploration of small models | Requires an independent model of persistence and worker recovery |
| Explicit barriers | Test real commits with reproducible intervention points | Requires instrumentation and can alter timing |

The lab cannot prove behavior outside those boundaries or protect external side effects using a local unique key alone. Keep the uninstrumented baseline as a control. Revisit this decision if a second reviewed adapter cannot expose equivalent barriers or differential tests reveal that instrumentation changes the observed business result.
