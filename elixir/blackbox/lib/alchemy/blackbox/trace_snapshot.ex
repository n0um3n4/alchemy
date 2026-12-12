defmodule Alchemy.Blackbox.TraceSnapshot do
  @moduledoc false
  alias Alchemy.{Artifact, Trace}

  @normalizer "failure_trace_v1"
  @default "duplicate_commit_v1"
  @latest "duplicate_commit_latest_v2"
  @bytes 1_048_576

  def seal(path, revision \\ @default, workers \\ 1, chunk \\ 4096)

  def seal(path, revision, workers, chunk)
      when revision in [@default, @latest] and workers in 1..4 and chunk in 64..16_384 do
    with {:ok, %{type: :regular}} <- File.stat(path),
         {:ok, {:ok, bytes}} <- File.open(path, [:read, :binary], &read(&1, chunk, @bytes, [])),
         {:ok, source, trace} <-
           Artifact.decode_original_envelope(bytes, "failure_trace", "ackcident"),
         {:ok, validated} <- Trace.investigate(source, trace),
         {:ok, findings} <- findings(source, trace["events"], revision, workers) do
      report = Map.put(validated, "findings", findings)

      {:ok, source,
       %{
         "trace" => trace,
         "report" => report,
         "manifest" => %{
           "source_sha256" => :crypto.hash(:sha256, bytes) |> Base.encode16(case: :lower),
           "record_count" => length(trace["events"]),
           "normalizer_revision" => @normalizer,
           "rule_revision" => revision,
           "coverage" => coverage(report)
         }
       }}
    else
      _ -> {:error, :invalid_input}
    end
  end

  def seal(_, _, _, _), do: {:error, :invalid_input}

  def manifest(%{"manifest" => manifest}), do: manifest

  def manifest(%{"report" => report, "trace" => trace}) do
    %{
      "record_count" => length(trace["events"]),
      "normalizer_revision" => @normalizer,
      "rule_revision" => @default,
      "coverage" => coverage(report)
    }
  end

  defp coverage(%{"gaps" => []}), do: "complete"
  defp coverage(_), do: "partial"

  defp findings(source, events, revision, workers) do
    events
    |> Enum.filter(&(&1["event"] == "committed"))
    |> Enum.group_by(& &1["operation_id"])
    |> Task.async_stream(fn {_, group} -> witness(source, group, revision) end,
      max_concurrency: workers,
      ordered: false,
      timeout: 5_000,
      on_timeout: :kill_task
    )
    |> Enum.reduce_while({:ok, []}, fn
      {:ok, nil}, acc -> {:cont, acc}
      {:ok, item}, {:ok, acc} -> {:cont, {:ok, [item | acc]}}
      {:exit, _}, _ -> {:halt, {:error, :deadline}}
    end)
    |> case do
      {:ok, items} -> {:ok, Enum.sort_by(items, &List.last(&1["evidence"])["seq"])}
      error -> error
    end
  end

  defp witness(source, events, revision) do
    ordered = if revision == @latest, do: Enum.reverse(events), else: events

    case ordered |> Enum.uniq_by(& &1["attempt"]) |> Enum.take(2) do
      [first, second] ->
        %{
          "rule" => "duplicate_commit",
          "confidence" => "observed",
          "evidence" =>
            Enum.map(
              Enum.sort([first["seq"], second["seq"]]),
              &%{"source_id" => source, "seq" => &1}
            )
        }

      _ ->
        nil
    end
  end

  defp read(device, chunk, left, chunks) do
    case IO.binread(device, min(chunk, left + 1)) do
      :eof ->
        {:ok, IO.iodata_to_binary(Enum.reverse(chunks))}

      bytes when is_binary(bytes) and byte_size(bytes) <= left ->
        read(device, chunk, left - byte_size(bytes), [bytes | chunks])

      _ ->
        {:error, :invalid_input}
    end
  end
end
