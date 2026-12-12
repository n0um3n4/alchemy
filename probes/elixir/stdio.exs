require Logger
Logger.configure(level: :none)
Process.flag(:trap_exit, true)

server =
  case System.argv() do
    [] -> {:ok, Alchemy.StdioProbe.Server}
    ["--tool-fixtures", row] -> Alchemy.StdioProbe.FixtureServer.configure(row)
    _ -> {:error, :start_failed}
  end

with {:ok, module} <- server, :ok <- Alchemy.StdioProbe.Stdio.run(module) do
  System.stop(0)
else
  {:error, reason} ->
    IO.puts(:stderr, "probe_#{reason}")
    System.stop(1)
end
