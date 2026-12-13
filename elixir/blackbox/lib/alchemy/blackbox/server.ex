defmodule Alchemy.Blackbox.Server do
  @moduledoc false
  use Anubis.Server, name: "blackbox", version: "0.0.1", capabilities: [:tools]

  alias Alchemy.Blackbox.{Store, TraceSnapshot}
  alias Alchemy.MCP.Tools

  @tools %{
    "blackbox_investigate" => "Investigate a registered failure trace.",
    "blackbox_evidence" => "Read one approved trace record by report and sequence.",
    "blackbox_timeline" => "Read an ordered page of evidence from a report.",
    "blackbox_compare" =>
      "Compare evidence, rule revisions and coverage between two owned reports."
  }
  @page 40
  @difference_limit 20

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
         id = report_id(store.workspace, source),
         envelope = %{
           "schema_version" => 1,
           "kind" => "incident_report",
           "artifact_id" => id,
           "run_id" => id,
           "producer" => "blackbox",
           "input_ids" => [source],
           "payload" => observation["report"]
         },
         :ok <- Store.put_once(store, id, "report", envelope, source) do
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
      {:error, :deadline} = deadline -> deadline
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

  defp dispatch(
         store,
         "blackbox_compare",
         %{"left_report_id" => left, "right_report_id" => right} = args
       )
       when map_size(args) == 2 do
    with {:ok, left_findings, left_manifest} <- comparison(store, left),
         {:ok, right_findings, right_manifest} <- comparison(store, right) do
      removed = left_findings -- right_findings
      added = right_findings -- left_findings

      {:ok,
       %{
         "removed" => Enum.take(removed, @difference_limit),
         "added" => Enum.take(added, @difference_limit),
         "left_rule_revision" => left_manifest["rule_revision"],
         "right_rule_revision" => right_manifest["rule_revision"],
         "left_coverage" => left_manifest["coverage"],
         "right_coverage" => right_manifest["coverage"],
         "truncated" => length(removed) > @difference_limit or length(added) > @difference_limit
       }}
    end
  end

  defp dispatch(_, _, _), do: {:error, :invalid_input}

  defp report_id(workspace, source) do
    :crypto.hash(:sha256, "blackbox-report-v1/#{workspace}/#{source}")
    |> Base.encode16(case: :lower)
  end

  defp comparison(store, id) do
    with {:ok, %{"input_ids" => [source], "payload" => %{"findings" => findings}}} <-
           Store.get(store, id, "report"),
         {:ok, snapshot} <- Store.get(store, source, "trace") do
      {:ok, Enum.map(findings, &Map.take(&1, ["rule", "evidence"])),
       TraceSnapshot.manifest(snapshot)}
    else
      {:error, :deadline} = deadline -> deadline
      _ -> {:error, :unavailable_reference}
    end
  end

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
