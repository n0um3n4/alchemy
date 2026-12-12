defmodule Alchemy.Synapse.Server do
  @moduledoc false
  use Anubis.Server, name: "synapse", version: "0.0.1", capabilities: [:tools]

  alias Alchemy.MCP.Tools
  alias Alchemy.Synapse.{Ledger, Profile, Runtime, Submissions}

  @tools %{
    "synapse_submit" => "Submit a registered local workflow.",
    "synapse_status" => "Read progress and the final artifact reference for an owned run.",
    "synapse_cancel" => "Cancel an owned run that is still active."
  }

  @impl true
  defdelegate supported_protocol_versions(), to: Tools

  @impl true
  def server_tools(_, _), do: Tools.descriptors(@tools)

  @impl true
  def handle_tool_call(name, args, frame) do
    context = Application.fetch_env!(:alchemy_synapse, :context)
    Tools.reply(normalize(dispatch(context, name, args)), frame)
  end

  defp dispatch(ctx, "synapse_submit", args) do
    with {:ok, _} = result <-
           Submissions.submit(
             ctx.conn,
             ctx.scope,
             args,
             Map.get(ctx, :profiles, Profile.versions()),
             ctx.authorize
           ) do
      Runtime.wake(ctx.runtime)
      result
    end
  end

  defp dispatch(ctx, "synapse_status", %{"run_id" => id} = args)
       when map_size(args) == 1 or (map_size(args) == 2 and is_map_key(args, "cursor")) do
    with {:ok, offset} <- cursor(args, id) do
      Ledger.status(ctx.conn, ctx.scope, id, offset, ctx.authorize)
    end
  end

  defp dispatch(ctx, "synapse_cancel", %{"run_id" => id} = args) when map_size(args) == 1 do
    with {:ok, value} = result <- Ledger.cancel(ctx.conn, ctx.scope, id, ctx.authorize) do
      if value.accepted, do: Runtime.interrupt(ctx.runtime, id)
      result
    end
  end

  defp dispatch(_, _, _), do: {:error, :invalid_input}

  defp cursor(%{"cursor" => value}, id)
       when is_binary(value) and is_binary(id) and byte_size(value) <= 68 do
    with [^id, offset] <- String.split(value, ".", parts: 2),
         {index, ""} when index in 0..15 <- Integer.parse(offset) do
      {:ok, index}
    else
      _ -> {:error, :invalid_input}
    end
  end

  defp cursor(%{"cursor" => _}, _), do: {:error, :invalid_input}
  defp cursor(_, _), do: {:ok, -1}

  defp normalize({:error, :unknown_profile}), do: {:error, :invalid_input}
  defp normalize({:error, :storage_unavailable}), do: {:error, :busy}
  defp normalize(other), do: other
end
