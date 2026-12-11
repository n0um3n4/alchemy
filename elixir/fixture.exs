# Read a single bounded synthetic fixture from stdin. No host paths or network.
with input when is_binary(input) and byte_size(input) <= 1_048_576 <-
       IO.binread(:stdio, 1_048_577),
     {:ok, %{"artifact_id" => id, "kind" => "failure_trace", "payload" => payload}} <-
       JSON.decode(input),
     {:ok, report} <- Alchemy.Trace.investigate(id, payload) do
  IO.binwrite(JSON.encode!(report))
else
  _ ->
    IO.puts(:stderr, "invalid_trace")
    System.halt(1)
end
