# M1.4 request recovery probe

The Rust and Elixir diagnostic helpers emit the three fields in the proposed error contract. The caller supplies 16 host-issued correlation bytes. The helpers write one JSON line to a host-selected output with a fixed code, retry advice and correlation ID. Both runtimes verify all nine code and advice pairs against the same synthetic examples. [Error contract](../../contracts/v1/tool-results.json) · [Suite RFC](../rfc/001-mcp.md)

The Rust probe implements one synthetic reservation. A request key is scoped to the host's workspace, actor, fixed reservation operation and profile revision. Within one SQLite write transaction the probe records the effect, the key and a SHA-256 digest of the normalized order ID and unit count. An identical retry returns the original effect ID. Changed input under the same binding returns `conflict`. [SQLite transaction control](https://www.sqlite.org/lang_transaction.html)

The probe completes the effect on admission, so its replay window runs for seven days from that commit. It declines retries outside that window and retains the original key. A host-configured cap bounds retained effects for the entire probe database. Existing replays work at capacity and new admissions return `busy`. The host supplies the database path, scope and clock.

Run `cargo test --locked -p alchemy-request-ledger-probe` to discard a committed reply, reopen the database and assert one effect after replay and conflict. The suite also checks concurrent retries, different scopes, expiry and a forced transaction rollback between the effect and key writes. Run `make test-elixir` for the Elixir diagnostic checks. [Recovery cases](../../probes/request-ledger/tests/recovery.rs)

The Rust and Elixir stdio probes exercise the same error bodies for invalid tool arguments and deadlines on both MCP versions. Each client checks the matching stderr diagnostic and the absence of the rejected value. The Rust ledger API exercises durable request replay. The reservation wire adapter and owner review remain open. [Stdio probes](../../probes/README.md)
