# Synapse candidate

Use Linux x86-64, Erlang/OTP 27.3.4.21, Elixir 1.18.4 and a disposable PostgreSQL cluster with a private Unix socket at port 5432. Set `socket` to that directory. Run from the unpacked package root as the lab owner.

```sh
psql -X -v ON_ERROR_STOP=1 -h "$socket" -d postgres -f priv/submissions.sql
./bin/synapse stdio "$socket" lab actor inventory_baseline
```

Call `synapse_submit` with `profile: inventory_summary`, `input_id: inventory_baseline` and `request_key: install_smoke`. Poll `synapse_status` until the run succeeds. This profile uses deterministic model doubles. Model weights are installed and verified separately for the optional inference profile.

Drain the running processes before switching versions. Preserve the external PostgreSQL database when removing the package or restoring a compatible prior build.
