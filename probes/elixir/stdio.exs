require Logger
Logger.configure(level: :none)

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
  :stdio_eof -> Supervisor.stop(supervisor)
end
