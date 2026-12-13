defmodule Alchemy.MCP.Stdio do
  @moduledoc false

  alias Alchemy.MCP.Tools
  alias Anubis.MCP.{Error, Message}
  alias Anubis.Server.Response
  alias Anubis.Server.Session

  require Message

  @max_frame 1024 * 1024
  @max_pending 16
  @version_key "io.modelcontextprotocol/protocolVersion"
  @context %{type: :stdio}
  @task_supervisor Alchemy.MCP.TaskSupervisor

  def run(server_module) do
    {:ok, _} = Task.Supervisor.start_link(name: @task_supervisor)
    # Stateless requests carry their own version. Keep the legacy handshake
    # confined to the session that only receives legacy calls.
    {:ok, legacy} = start_session(server_module, "legacy", false)
    {:ok, modern} = start_session(server_module, "modern", true)
    port = Port.open({:fd, 0, 1}, [:binary, :eof, {:line, @max_frame + 1}])

    loop(port, %{legacy: legacy, modern: modern}, :gen_server.reqids_new(), %{})
  end

  defp start_session(server_module, id, initialized) do
    Session.start_link(
      session_id: id,
      server_module: server_module,
      task_supervisor: @task_supervisor,
      owner: self(),
      pre_initialized: initialized,
      transport: [layer: Anubis.Server.Transport.STDIO, name: __MODULE__]
    )
  end

  defp loop(port, sessions, requests, pending) do
    receive do
      {^port, {:data, {:eol, line}}} when byte_size(line) <= @max_frame ->
        {requests, pending} = dispatch(port, sessions, requests, pending, decode(line))
        loop(port, sessions, requests, pending)

      {^port, {:data, {:noeol, partial}}} when byte_size(partial) <= @max_frame ->
        # The line port delivers the final unframed bytes before its EOF message.
        loop(port, sessions, requests, pending)

      {^port, {:data, _}} ->
        {:error, :invalid_frame}

      {^port, :eof} ->
        :ok

      {:EXIT, _, _} ->
        {:error, :transport_failed}

      message ->
        case :gen_server.check_response(message, requests, true) do
          {{:reply, reply}, id, remaining} ->
            {{_session, cancelled}, pending} = Map.pop!(pending, id)
            unless cancelled, do: send_reply(port, id, reply)
            loop(port, sessions, remaining, pending)

          {{:error, _}, _id, _remaining} ->
            {:error, :transport_failed}

          _ ->
            loop(port, sessions, requests, pending)
        end
    end
  end

  defp decode(line) do
    case JSON.decode(line, nil,
           object_start: fn _ -> %{} end,
           object_push: fn key, value, object ->
             if Map.has_key?(object, key), do: throw(:duplicate_key)
             Map.put(object, key, value)
           end,
           object_finish: fn object, previous -> {object, previous} end
         ) do
      {message, _, ""} when is_map(message) -> Message.validate_message(message)
      {_value, _, ""} -> {:error, :invalid_request}
      _ -> {:error, :parse_error}
    end
  catch
    :throw, :duplicate_key -> {:error, :parse_error}
  end

  defp dispatch(port, _, requests, pending, {:error, reason}) do
    send_error(port, nil, reason)
    {requests, pending}
  end

  defp dispatch(port, sessions, requests, pending, {:ok, message})
       when Message.is_request(message) do
    id = message["id"]

    cond do
      Map.has_key?(pending, id) ->
        send_error(port, nil, :invalid_request)
        {requests, pending}

      map_size(pending) >= @max_pending ->
        refuse_admission(port, message)
        {requests, pending}

      true ->
        session = pick_session(message, sessions)
        # Send the SDK's public session message without blocking the reader.
        # A subsequent cancellation cast reaches the session after this call.
        next = :gen_server.send_request(session, {:mcp_request, message, @context}, id, requests)
        {next, Map.put(pending, id, {session, false})}
    end
  end

  defp dispatch(_, _, requests, pending, {:ok, %{"method" => "notifications/cancelled"} = msg}) do
    id = get_in(msg, ["params", "requestId"])

    case pending do
      %{^id => {session, false}} ->
        GenServer.cast(session, {:mcp_notification, msg, @context})
        {requests, Map.put(pending, id, {session, true})}

      _ ->
        {requests, pending}
    end
  end

  defp dispatch(_, sessions, requests, pending, {:ok, message}) do
    if Message.is_notification(message) do
      GenServer.cast(sessions.legacy, {:mcp_notification, message, @context})
    end

    {requests, pending}
  end

  defp pick_session(%{"params" => %{"_meta" => %{@version_key => version}}}, sessions)
       when version != "2025-11-25",
       do: sessions.modern

  defp pick_session(_, sessions), do: sessions.legacy

  defp send_reply(_port, _id, {:ok, nil}), do: :ok
  defp send_reply(port, _id, {:ok, response}), do: Port.command(port, [response, "\n"])
  defp send_reply(port, id, {:error, _}), do: send_error(port, id, :internal_error)

  defp refuse_admission(port, %{
         "id" => id,
         "method" => "tools/call",
         "params" => %{"name" => name}
       })
       when is_binary(name) do
    result = :busy |> Tools.failure() |> Response.to_protocol()
    {:ok, response} = Message.encode_response(%{"result" => result}, id)
    Port.command(port, response)
  end

  defp refuse_admission(port, %{"id" => id}), do: send_error(port, id, :internal_error)

  defp send_error(port, id, reason) do
    response = reason |> Error.protocol() |> Error.build_json_rpc(id) |> JSON.encode!()
    Port.command(port, [response, "\n"])
  end
end
