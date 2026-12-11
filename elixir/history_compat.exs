# This driver receives only the synthetic corpus from scripts/check_history_compat.py.
IO.stream(:stdio, :line)
|> Enum.each(fn line ->
  result = line |> String.trim_trailing("\n") |> Alchemy.History.validate()
  IO.puts(if result == :ok, do: "accept", else: "reject")
end)
