# Rollout and support rehearsal

**Draft for M6.1 and M6.4.** Stay in disposable labs until M5 closes and a release owner has authority to pause both pools. This exercise uses synthetic digests and a virtual clock. It sends no messages and changes no services.

## Reproduce the drill

Run `make test-canary` from the repository root. Inspect `dist/canary-drill.json` for each decision, observation counts, first detection times, expected candidate and recovery identities, and escalation roles. `make test-plan` also exercises the boundary cases. Keep this file separate from the signed evidence for a real rollout.

The [policy evaluator](../../scripts/canary.py) accepts redacted observations ordered by elapsed seconds. Set the expected candidate and recovery inventory digests independently of the observations. Within each pool, timestamps must increase. The isolated pool starts at second zero. After a healthy isolated check, the second pool can start only with an explicit grant. Its start sets the beginning of the shared 24-hour window. Observe both pools at least every 300 seconds through the end of the window. Supply the evaluation clock separately to detect a missing tail.

| Decision | Condition | Response |
|---|---|---|
| Stop | Correctness regression, ownership or pool violation, secret exposure, evidence or digest mismatch, unexplained destructive effect, successful stale write or resource leak | Disable admission, preserve redacted evidence, revoke affected grants, isolate resources and page the owner. |
| Pause | Two failed smoke checks in a pool without a successful check between them, a product limit breach, 600 seconds without complete telemetry, or Synapse queue age above five seconds continuously for 120 seconds | Freeze promotion. Diagnose the cause and record the response before another attempt. |
| Incomplete | Missing coverage, an unknown smoke outcome, an unhealthy final check or a short observation window | Keep collecting evidence or repeat the window after a gap. |
| Observed | Full coverage with healthy final checks and no unresolved decision | Submit the observations for review. Promotion requires the external process. |

Use the monitoring system's continuous queue measurement. Five-minute samples alone cannot prove the two-minute condition. A healthy check in one pool cannot clear another pool's failure count. Stops take precedence over pauses. Both persist through subsequent successes in the same attempt.

The correctness drill injects a second reservation into an idempotent case. The in-memory incident lead and recovery owner receive the expected digests, pool, elapsed time and reason. A missing owner fails the route. Ownership and disclosure incidents also go to private security intake. Before a real handoff, repeat the exercise with the staffed channels and record acknowledgements and elapsed times separately.

## Operator handoff

Record these assignments outside Git before staging. Keep only redacted references with the reviewed reports. Every assignment below is pending.

| Role | Responsibility and proof to collect |
|---|---|
| Release owner | Identify both pools, tested build set, preserved recovery point, pause authority and approved grants. Demonstrate the halt procedure. |
| Support rotation | Publish the staffed channel, coverage hours, primary and backup responder, and escalation path. Confirm that a synthetic request reaches the rotation. |
| Incident lead | Own the decision log, notify affected operators, coordinate isolation and reconcile every accepted operation before restoring traffic. |
| Security intake | Test the monitored private channel in the [disclosure policy](../../SECURITY.md). Record the assigned responder and an acknowledgement without incident payloads. |
| Recovery owners | Name the responder for each of the five products. Match the operator, timeline and build to the [recovery drills](../engineering/m5-evidence.md#recovery-and-rollback). |

Follow the [rollback procedure](production.md#operating-and-responding). A prior ACKcident withdrawal test covers that controller only. Without a compatible suite recovery point, leave the affected services isolated. Preserve the original artifacts and communicate the recovery plan.

## Patch and maintenance calendar

- **On promotion** Record the UTC promotion date, exact digests, support contacts and actual calendar dates for the following reviews. Verify smoke results from fresh downloads.
- **Immediately on a severe incident** Halt the affected rollout, notify the incident lead and preserve the evidence chain. Assign a triage owner within one business day.
- **Weekly** Review dependency alerts, open incidents and pending patches. For a fix, add a regression, freeze new candidate bytes, rerun affected qualification and verify signatures before deployment. Record compatibility impact, migration, rollback and the supported versions in the advisory.
- **30 days after promotion** Review incident trends, correctness regressions, support coverage and capacity with product owners. Assign each action an owner and due date.
- **For at least 90 days after promotion** Maintain the active and previous stable minor where one exists. Retain old readers and test upgrades in both directions. Any security exception needs a published risk assessment and migration path under the [release policy](../rfc/003-release.md).
- **Quarterly** Rehearse recovery and escalation with the assigned operators. Recheck the rollback combination before retiring old readers.
