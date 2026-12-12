defmodule Alchemy.Blackbox.Server do
  @moduledoc false
  use Anubis.Server, name: "blackbox", version: "0.0.1", capabilities: [:tools]

  alias Alchemy.Blackbox.Store
  alias Alchemy.MCP.Tools

  @tools %{
    "blackbox_investigate" => "Investigate a registered failure trace.",
    "blackbox_evidence" => "Read one approved trace record by report and sequence.",
    "blackbox_timeline" => "Read an ordered page of evidence from a report."
  }
  @page 40

  @impl true
  defdelegate supported_protocol_versions(), to: Tools

  @impl true
  def server_tools(_, _), do: Tools.descriptors(@tools)

  @impl true
  def handle_tool_call(name, args, frame) do
    store = Application.fetch_env!(:alchemy_blackbox, :store)
    Tools.reply(dispatch(store, name, args), frame)
  end

  defp dispatch(store, "blackbox_investigate", %{"source_id" => source} = args)
       when map_size(args) == 1 do
    with {:ok, observation} <- Store.get(store, source, "trace"),
         id = :crypto.strong_rand_bytes(16) |> Base.encode16(case: :lower),
         envelope = %{
           "schema_version" => 1,
           "kind" => "incident_report",
           "artifact_id" => id,
           "run_id" => id,
           "producer" => "blackbox",
           "input_ids" => [source],
           "payload" => observation["report"]
         },
         :ok <- Store.put(store, id, "report", envelope, source) do
      {:ok,
       %{
         "report_id" => id,
         "finding_count" => length(observation["report"]["findings"]),
         "gap_count" => length(observation["report"]["gaps"])
       }}
    end
  end

  defp dispatch(
         store,
         "blackbox_evidence",
         %{"report_id" => id, "source_id" => source, "seq" => seq} = args
       )
       when map_size(args) == 3 and is_integer(seq) and seq > 0 do
    with {:ok, ^source, trace} <- source(store, id),
         event when is_map(event) <- Enum.find(trace["events"], &(&1["seq"] == seq)) do
      {:ok, Map.put(event, "source_id", source)}
    else
      _ -> {:error, :unavailable_reference}
    end
  end

  defp dispatch(store, "blackbox_timeline", %{"report_id" => id} = args)
       when map_size(args) == 1 or (map_size(args) == 2 and is_map_key(args, "cursor")) do
    with {:ok, source, trace} <- source(store, id),
         {:ok, after_seq} <- cursor(args, id) do
      remaining = Enum.drop_while(trace["events"], &(&1["seq"] <= after_seq))
      {page, later} = Enum.split(remaining, @page)

      events =
        Enum.map(
          page,
          &Map.merge(&1, %{"source_id" => source, "ordering" => "ordered", "uncertain" => false})
        )

      result = %{"events" => events}

      {:ok,
       if(later == [],
         do: result,
         else: Map.put(result, "next_cursor", "#{id}.#{List.last(page)["seq"]}")
       )}
    end
  end

  defp dispatch(_, _, _), do: {:error, :invalid_input}

  defp source(store, report) do
    with {:ok, %{"input_ids" => [id]}} <- Store.get(store, report, "report"),
         {:ok, %{"trace" => trace}} <- Store.get(store, id, "trace") do
      {:ok, id, trace}
    end
  end

  defp cursor(%{"cursor" => token}, report) when is_binary(token) and byte_size(token) <= 96 do
    with [^report, seq] <- String.split(token, ".", parts: 2),
         {number, ""} when number > 0 <- Integer.parse(seq) do
      {:ok, number}
    else
      _ -> {:error, :unavailable_reference}
    end
  end

  defp cursor(%{"cursor" => _}, _), do: {:error, :invalid_input}
  defp cursor(_, _), do: {:ok, 0}
end
