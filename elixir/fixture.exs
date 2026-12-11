# Read a single bounded synthetic fixture from stdin. No host paths or network.
with input when is_binary(input) <- IO.binread(:stdio, 1_048_577),
     {:ok, report} <- Alchemy.Trace.investigate_envelope(input) do
  IO.binwrite(JSON.encode!(report))
else
  _ ->
    IO.puts(:stderr, "invalid_trace")
    System.halt(1)
end
