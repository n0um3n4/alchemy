# M1.1 stdio probes

These test-only subprocesses expose one tool, `alchemy_probe`. It accepts an object with one ASCII synthetic ID of 1–64 characters and returns that ID and the fixed revision `probe_v1`. The probes have no artifact store, adapters, or persistent state.

## Run the checks

```sh
cd probes/elixir
mix deps.get
cd ../..
make test-probe
```

The subprocess harness exercises discovery, legacy initialization, tool listing, split input, a valid call, rejection of an extra field, recovery after malformed JSON, and EOF. It checks rejection of unsupported per-request metadata in the modern profile. The independent rmcp client checks listing and calling in each lifecycle against both servers. The pinned SDKs are rmcp 3.13.0 and Anubis 2.2.0. [Rust SDK](https://docs.rs/rmcp/3.13.0/rmcp/) · [Anubis server API](https://anubis-mcp.hexdocs.pm/Anubis.Server.html)

Both probes reserve `test_deadline` to simulate work that waits until a fixed 250 ms server deadline. The wire harness verifies the deadline result, silence for a cancelled request, and a successful call afterward on each runtime and revision. [Stdio cancellation semantics](https://go.sdk.modelcontextprotocol.io/protocol/#cancellation)

The Elixir probe uses a bounded stdio reader and asynchronous delivery to Anubis sessions. It rejects duplicate JSON object keys before SDK validation and closes stdin processing on frames above 1 MiB. Invoke it as `elixir --erl -noinput -S mix run --no-compile stdio.exs` from `probes/elixir` so the runtime does not consume stdin before the probe starts. [Elixir JSON decoding](https://elixir.hexdocs.pm/1.18.0/JSON.html) · [OTP asynchronous calls](https://www.erlang.org/docs/27/apps/stdlib/gen_server.html)

M1.1 remains open for Rust duplicate-key rejection and shared transport review. The [first sprint](../docs/engineering/first-sprint.md) requires M0 completion before merging M1 implementation.
