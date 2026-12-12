alias Alchemy.Blackbox.{Store, TraceSnapshot}

[directory, workspace, file, boundary] = System.argv()
{:ok, store} = Store.open(directory, workspace)

checkpoint = fn phase ->
  if Atom.to_string(phase) == boundary do
    IO.puts(boundary)
    receive do: (:continue -> :ok)
  end

  :ok
end

{:ok, _} = TraceSnapshot.register(store, file, "duplicate_commit_v1", 2, 64, checkpoint)
