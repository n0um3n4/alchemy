# This driver receives only the synthetic corpus from scripts/check_history_compat.py.
validate =
  case System.argv() do
    ["payload"] -> &Alchemy.History.validate/1
    ["envelope"] -> &Alchemy.History.validate_envelope/1
  end

IO.stream(:stdio, :line)
|> Enum.each(fn line ->
  result = line |> String.trim_trailing("\n") |> validate.()
  IO.puts(if result == :ok, do: "accept", else: "reject")
end)
