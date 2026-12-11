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

M1.1 remains open. Its remaining acceptance work includes cancellation and server deadlines, duplicate-key handling, and enforcing the suite's frame limit for the Elixir transport. The Mix probe's dependencies are scoped to its own project while the SDK and code distribution decision is reviewed. The [first sprint](../docs/engineering/first-sprint.md) requires M0 completion before merging M1 implementation.
