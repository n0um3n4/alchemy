# Blackbox candidate

Use Linux x86-64 with Erlang/OTP 27.3.4.21, Elixir 1.18.4 and the SQLite command-line program on `PATH`. Set `state` to a new private directory outside the unpacked package. Run from the unpacked package root.

```sh
mkdir -m 700 "$state"
./bin/blackbox import-trace "$state" lab examples/duplication/art_source.json
./bin/blackbox stdio "$state" lab
```

Call `blackbox_investigate` with the imported `source_id`. Expect one duplicate commit finding. Use its report ID with `blackbox_timeline` to read the source records.

For a rule rollback, stop the candidate, restart the pinned prior executable against its validated private index and verify the saved report digests. Remove the unpacked package separately from the index.
