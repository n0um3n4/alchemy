# Entropy candidate

Use Linux x86-64. Set `state`, `base` and `head` to new directories outside the unpacked package. Run from the unpacked package root.

```sh
mkdir -m 700 "$state" "$base" "$head"
printf 'defmodule Inventory.Store do\n  def read, do: 1\nend\n' > "$base/store.ex"
printf 'defmodule Inventory.Store do\n  def read, do: 2\nend\n' > "$head/store.ex"
./bin/entropy snapshot "$state" lab base "$base"
./bin/entropy snapshot "$state" lab head "$head"
./bin/entropy diff "$state" lab edit base head
./bin/entropy stdio "$state" lab
```

Call `entropy_impact` with `diff_id: edit`. Read the saved report with `entropy report` using the returned ID and check that `Inventory.Store` appears in the changed modules.

Stop the binary before removing the unpacked package. Retain the registered source inputs and sealed indexes. Roll back with an earlier compatible binary and its original index or reindex from the immutable sources.
