# Paradox candidate

Use Linux x86-64. Set `state` to a new private directory outside the unpacked package. Run from the unpacked package root.

```sh
mkdir -m 700 "$state"
./bin/paradox import "$state" lab examples/duplication/art_history.json
./bin/paradox grant "$state" lab art_history
./bin/paradox stdio "$state" lab
```

Call `paradox_check` with `history_id: art_history` in an MCP stdio client. Expect a violated reservation property. Use its verdict ID with `paradox_explain` to read the two-attempt witness.

Stop the process before removing the package or changing executable revisions. Retain the scoped SQLite database. Restore a prior compatible executable with the same private store when rolling back.
