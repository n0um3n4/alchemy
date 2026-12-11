require Logger
Logger.configure(level: :none)
Process.flag(:trap_exit, true)

owner = self()

:ok =
  :telemetry.attach(
    "alchemy-probe-eof",
    [:anubis_mcp, :transport, :disconnect],
    fn
      _, _, %{transport: :stdio, reason: :eof}, pid -> send(pid, :stdio_eof)
      _, _, _, _ -> :ok
    end,
    owner
  )

{:ok, supervisor} =
  Supervisor.start_link([{Alchemy.StdioProbe.Server, transport: :stdio}], strategy: :one_for_one)

receive do
  :stdio_eof ->
    System.stop(0)

  {:EXIT, ^supervisor, _reason} ->
    IO.puts(:stderr, "probe_transport_failed")
    System.stop(1)
end
