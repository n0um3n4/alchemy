# Synapse submission storage prototype

SYN-1.1 persists the scoped request, pinned profile revision, root task, and admission event together. A database uniqueness constraint arbitrates competing submissions for the same workspace, actor, and request key. The prototype reports an existing run after an identical retry, including after the client reconnects. The service layer must supply the trusted caller scope and input authorization check.

Apply `priv/submissions.sql` only to a fresh disposable database. The integration runner creates a PostgreSQL cluster with a private Unix socket and no TCP listener, applies the schema, runs the tests, and removes the cluster.

```sh
cd elixir/synapse
mix deps.get
python3 test_postgres.py
```

Run as an unprivileged user with PostgreSQL server tools available through `pg_config`. The coverage includes concurrent identical requests, retry after reconnect, conflicts, missing references, and rollback when the first event cannot be written. [PostgreSQL transaction isolation](https://www.postgresql.org/docs/18/transaction-iso.html) · [Postgrex transactions](https://postgrex.hexdocs.pm/Postgrex.html#transaction/3)

The [Synapse roadmap](../../docs/servers/synapse/ROADMAP.md) still requires the stdio submit and poll transcript and the shared M1 contract. This prototype exposes no worker or model dispatch.
