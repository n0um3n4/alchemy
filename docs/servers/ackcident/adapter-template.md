# ACKcident adapter record

Use this record when proposing a code-backed adapter. Admission uses the
installed backend enum and the named schedule registry.

| Field | Detail to record |
|---|---|
| Fixture identity | Workload, schedule revision, worker digest and retained checkpoints |
| Provisioning | Operator-owned lab, connection grant and isolated namespace |
| Delivery | Stable order identity, first-delivery evidence, manual acknowledgement and redelivery probe |
| Transaction | Independent committed, rolled-back and unknown observations |
| Lifetime | Attempt, worker, runtime and evidence limits |
| Cleanup | Ownership proof for each resource, stop behavior and retained evidence |
| Verification | No-fault control, three crash boundaries, both worker variants and repeat count |

The installed OTP control uses a separate queue transaction in the
disposable PostgreSQL schema. The installed RabbitMQ adapter uses a private
loopback listener, exclusive per-run queue and a dedicated channel per
attempt. Neither backend accepts a client-supplied endpoint, executable,
statement or checkpoint. A new adapter needs a code and policy change.
[Worker protocol and expected matrix](RFC.md#worker-and-recorder-protocol)
