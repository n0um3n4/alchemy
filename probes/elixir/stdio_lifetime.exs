alias Alchemy.MCP.Stdio
alias Alchemy.StdioProbe.Server
alias Anubis.Server.Session

Logger.configure(level: :none)
Code.ensure_loaded!(Session)

transport =
  spawn(fn ->
    receive do
      :run -> Stdio.run(Server)
    end
  end)

start_session = {Session, :start_link, 1}
:erlang.trace_pattern(start_session, true, [])
:erlang.trace(transport, true, [:call])
send(transport, :run)

for id <- ["legacy", "modern"] do
  receive do
    {:trace, ^transport, :call, {Session, :start_link, [options]}} ->
      unless options[:session_id] == id and options[:owner] == transport do
        raise "The #{id} session must monitor its stdio connection"
      end
  after
    2_000 -> raise "The #{id} session did not start"
  end
end

:erlang.trace_pattern(start_session, false, [])
Process.exit(transport, :shutdown)
IO.puts("Elixir stdio sessions share the connection lifetime")
