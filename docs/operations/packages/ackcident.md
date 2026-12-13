# ACKcident candidate

Use Linux x86-64, Erlang/OTP 27.3.4.21, Elixir 1.18.4 and a disposable PostgreSQL cluster with a private Unix socket at port 5432. Set `socket` to that directory and `state` to a new private directory outside the unpacked package. Run from the unpacked package root as the lab owner.

```sh
mkdir -m 700 "$state"
psql -X -v ON_ERROR_STOP=1 -h "$socket" -d postgres -f priv/lab.sql
./bin/ackcident stdio "$state" lab --lab "$PWD/libexec/ackcident_lab" "$socket"
```

Connect an MCP stdio client. Call `ackcident_list_scenarios`, then submit `ackcident_run` with `scenario: no_fault`, `variant: naive`, `seed: 1` and `request_key: install_smoke`. Poll `ackcident_status` with the returned run ID. Expect one completed attempt. Configure RabbitMQ only in a disposable loopback lab with the registered broker profile.

Stop the controller and keep the journal and lab evidence together. To roll back across journal revisions, restore the compatible saved journal with the prior controller and worker. Remove the unpacked package after its processes stop. Keep the external state.
