require Logger
Logger.configure(level: :none)
Process.flag(:trap_exit, true)

case Alchemy.StdioProbe.Stdio.run() do
  :ok ->
    System.stop(0)

  {:error, reason} ->
    IO.puts(:stderr, "probe_#{reason}")
    System.stop(1)
end
