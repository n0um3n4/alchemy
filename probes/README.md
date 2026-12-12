# M1.1 stdio probes

The default test-only subprocesses expose `alchemy_probe`. It accepts an object with one ASCII synthetic ID of 1–64 characters and returns that ID and the fixed revision `probe_v1`. The default mode keeps only session state in memory.

## Run the checks

Set up the repository dependencies before compiling the probes. [Setup](../README.md#run-the-offline-example)

```sh
cd probes/elixir
mix deps.get
cd ../..
make test-probe
```

GitHub Actions fetches the locked Mix dependencies and runs `make test-probe` on the clean runner. [CI workflow](../.github/workflows/ci.yml)

The subprocess harness exercises discovery, legacy initialization, tool listing, split input, a valid call, rejection of an extra field, recovery after malformed JSON, and EOF. The advertised output schema combines the pinned success schema and the shared error schema. The independent rmcp client checks listing, success and a rejected call against both servers in each lifecycle. The pinned SDKs are rmcp 3.13.0 and Anubis 2.2.0. [Probe contract](../contracts/v1/probe-tool.json) · [Rust SDK](https://docs.rs/rmcp/3.13.0/rmcp/) · [Anubis server API](https://anubis-mcp.hexdocs.pm/Anubis.Server.html)

Both servers offer `2025-11-25` when the legacy client requests an unsupported revision. The harness then closes the connection as a client that supports only its original offer. The modern profile exercises rejection of an unsupported revision carried in request metadata. [Legacy version negotiation](https://modelcontextprotocol.io/specification/2025-11-25/basic/lifecycle#version-negotiation) · [Modern compatibility](https://modelcontextprotocol.io/specification/2026-07-28/basic/versioning)

For a known tool with invalid arguments or an elapsed deadline, the probes return `isError: true` with a code, retry advice and a host-generated correlation ID. Both clients read the matching JSON diagnostic from stderr and check that a marked rejected argument stays out of the response and diagnostic. Unknown tools return JSON-RPC protocol errors. [Shared error schema](../contracts/v1/tool-results.json#L505) · [MCP 2025-11-25 errors](https://modelcontextprotocol.io/specification/2025-11-25/server/tools#error-handling) · [MCP 2026-07-28 errors](https://modelcontextprotocol.io/specification/2026-07-28/server/tools#error-handling)

Both probes reserve `test_deadline` to simulate work that waits until a fixed 250 ms server deadline. The wire harness verifies the deadline result, silence for a cancelled request, and a successful call afterward on each runtime and revision. [Stdio cancellation semantics](https://go.sdk.modelcontextprotocol.io/protocol/#cancellation)

Both probes reject duplicate JSON object keys before SDK validation and close the transport on frames above 1 MiB. The Rust filter discards malformed JSON, including duplicate-key frames. The Elixir reader reports a JSON-RPC parse error and continues with the next frame. Invoke the Elixir probe as `elixir --erl -noinput -S mix run --no-compile stdio.exs` from `probes/elixir` so the runtime does not consume stdin before the probe starts. [Elixir JSON decoding](https://elixir.hexdocs.pm/1.18.0/JSON.html) · [OTP asynchronous calls](https://www.erlang.org/docs/27/apps/stdlib/gen_server.html)

Both probes discard a final unframed fragment of up to 1 MiB and exit cleanly on EOF. The harness sends a complete synthetic call without its newline after a valid session and checks for a quiet exit. It also checks oversized input with and without a trailing newline. [MCP 2025-11-25 stdio](https://modelcontextprotocol.io/specification/2025-11-25/basic/transports#stdio) · [MCP 2026-07-28 stdio](https://modelcontextprotocol.io/specification/2026-07-28/basic/transports/stdio) · [OTP line-mode port](https://www.erlang.org/docs/27/apps/erts/erlang.html#open_port/2)

Run `make probe-transcripts` to save the Python client's verified exchanges to `dist/probe-transcripts.json`. The report includes contract and example digests, input chunks, output lines, stderr diagnostics, EOF and exit codes. Large chunks and discarded replies are recorded by byte count and SHA-256 digest. The reservation cases also record the committed effect and request counts. The capture uses the test-only synthetic inputs from the harness.

M1.1 remains open for shared transport review. The [first sprint](../docs/engineering/first-sprint.md) requires M0 completion before merging M1 implementation.

## M1.3 product contract fixtures

Launch either test probe with `--tool-fixtures ROW` to advertise the 21 draft tool names and their input and output schemas. The zero-based row selects a checked-in synthetic result for each tool. A tool with fewer results uses its first example in that process. Calls match the named synthetic argument examples and return the selected content in memory. [Argument examples](../contracts/v1/tool-input-examples.json) · [Result examples](../contracts/v1/tool-result-examples.json)

`make test-probe` runs every row against both SDKs on both MCP revisions. It checks discovery, all 28 argument examples and all 43 successful result examples. Each tool also receives one request carrying a marked extra argument. The test checks the response and matching redacted stderr diagnostic. [Tool compatibility](../docs/engineering/tool-compatibility.md)

## M1.4 reservation replay

The Rust launcher option `--reservation-ledger PATH` selects the local synthetic reservation profile. `make test-probe` runs it with a temporary SQLite file, discards the first reply and reconnects with both MCP revisions. The retry returns the original effect ID and changed input returns a redacted conflict. [Request recovery evidence](../docs/engineering/request-recovery.md)
