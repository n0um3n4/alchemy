# Security and operational boundaries

This is a pre-release starter. Use the sample only with the included synthetic fixtures. All live service permissions and production claims require the corresponding roadmap evidence.

## Threat review for implementation

| Boundary | Risk | Control and required negative test |
|---|---|---|
| Client to MCP server | A caller supplies extra authority in a request | Resolve an operator-defined identity, refuse unregistered capabilities and reject extra target fields before accessing resources |
| Imported code or telemetry | A string is mistaken for an instruction or contains sensitive data | Parse inertly, retain approved fields, redact before persistence and test with synthetic sentinels |
| Artifact storage | An ID is replayed after revocation or in another workspace | Authenticate and authorize each access, bind producer and scope, verify digests and enforce retention |
| Fault lab | The lab affects a resource it does not own | Isolate and explicitly register disposable labs, deny target selection and require a verified lease for cleanup |
| Agent tool dispatch | Retry or delegation duplicates an effect | Record request keys, enforce grants at dispatch and reconcile ambiguous outcomes before retry |
| Scheduler and parsers | Exhausted resources or unfinished operations | Enforce deadlines, input bounds, memory limits, concurrency permits and cleanup after cancellation |
| Release | Trusted package differs from tested package | Independent provenance and signature verification, immutable manifests, tested rollback |

## Private reporting

Do not post secrets, personal data, incident payloads or exploit details in a public issue. Use the repository host's private vulnerability reporting facility if enabled. Otherwise contact the repository owner privately with affected versions, expected behavior, an impact summary and a minimal synthetic reproduction. The owner must provision, test and publish a monitored private channel before the beta opens to external users.

A responder pauses affected rollouts, preserves sanitized evidence, assesses impact, revokes exposed grants, coordinates a corrected package and verifies recovery. Publish an advisory with supported versions, remediation and attribution once fixes are available. Record the timeline and assign a regression test owner.
