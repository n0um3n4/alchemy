defmodule Alchemy.Blackbox.Otlp do
  @moduledoc false
  alias Alchemy.Artifact

  @trace ~r/\A[0-9a-fA-F]{32}\z/
  @span ~r/\A[0-9a-fA-F]{16}\z/
  @unsigned_max 18_446_744_073_709_551_615

  def normalize(bytes) do
    with {:ok, document} when is_map(document) <- Artifact.decode(bytes),
         {:ok, logs} <- descend([document], ["resourceLogs", "scopeLogs", "logRecords"]),
         {:ok, spans} <- descend([document], ["resourceSpans", "scopeSpans", "spans"]),
         true <- (length(logs) + length(spans)) in 1..128 do
      tagged = Enum.map(logs, &{:log, &1}) ++ Enum.map(spans, &{:span, &1})

      {_, rows, accepted, rejected, duplicate} =
        tagged
        |> Enum.with_index(1)
        |> Enum.reduce({MapSet.new(), [], 0, 0, 0}, &take/2)

      {:ok,
       %{
         "normalizer" => "otlp_v1",
         "source_sha256" => :crypto.hash(:sha256, bytes) |> Base.encode16(case: :lower),
         "records" => Enum.reverse(rows),
         "counts" => %{
           "accepted" => accepted,
           "rejected" => rejected,
           "deduplicated" => duplicate
         }
       }}
    else
      _ -> {:error, :invalid_input}
    end
  end

  def single_record(document) do
    with {:ok, logs} <- descend([document], ["resourceLogs", "scopeLogs", "logRecords"]),
         {:ok, spans} <- descend([document], ["resourceSpans", "scopeSpans", "spans"]),
         [{kind, record}] <- Enum.map(logs, &{:log, &1}) ++ Enum.map(spans, &{:span, &1}),
         {:ok, value} <- sanitize(kind, record) do
      {:ok, value}
    else
      _ -> {:error, :invalid_input}
    end
  end

  defp descend(rows, []), do: {:ok, rows}

  defp descend(rows, [field | rest]) do
    case Enum.reduce_while(rows, [], fn
           row, acc when is_map(row) ->
             case Map.get(row, field, []) do
               children when is_list(children) -> {:cont, [children | acc]}
               _ -> {:halt, :error}
             end

           _, _ ->
             {:halt, :error}
         end) do
      :error -> {:error, :invalid_input}
      children -> descend(children |> Enum.reverse() |> Enum.concat(), rest)
    end
  end

  defp take({{kind, row}, ordinal}, {seen, rows, accepted, rejected, duplicate}) do
    case sanitize(kind, row) do
      {:ok, value} ->
        if MapSet.member?(seen, value) do
          {seen, rows, accepted, rejected, duplicate + 1}
        else
          {MapSet.put(seen, value), [Map.put(value, "ordinal", ordinal) | rows], accepted + 1,
           rejected, duplicate}
        end

      :invalid ->
        {seen, rows, accepted, rejected + 1, duplicate}
    end
  end

  defp sanitize(:log, row) when is_map(row) do
    with {:ok, event} <- time(row["timeUnixNano"]),
         {:ok, observed} <- time(row["observedTimeUnixNano"]),
         true <- is_integer(event) or is_integer(observed),
         {:ok, trace} <- id(row["traceId"], @trace),
         {:ok, span} <- id(row["spanId"], @span),
         true <- is_nil(span) or is_binary(trace),
         severity = Map.get(row, "severityNumber", 0),
         true <- is_integer(severity) and severity in 0..24 do
      {:ok,
       %{
         "kind" => "log",
         "trace_id" => trace,
         "span_id" => span,
         "event_ns" => decimal(event),
         "observed_ns" => decimal(observed),
         "severity" => severity
       }}
    else
      _ -> :invalid
    end
  end

  defp sanitize(:span, row) when is_map(row) do
    with {:ok, trace} when is_binary(trace) <- id(row["traceId"], @trace),
         {:ok, span} when is_binary(span) <- id(row["spanId"], @span),
         {:ok, parent} <- id(row["parentSpanId"], @span),
         true <- parent != span,
         {:ok, start} when is_integer(start) <- time(row["startTimeUnixNano"]),
         {:ok, finish} when is_integer(finish) and finish >= start <- time(row["endTimeUnixNano"]) do
      {:ok,
       %{
         "kind" => "span",
         "trace_id" => trace,
         "span_id" => span,
         "parent_span_id" => parent,
         "event_ns" => decimal(start),
         "end_ns" => decimal(finish)
       }}
    else
      _ -> :invalid
    end
  end

  defp sanitize(_, _), do: :invalid

  defp decimal(nil), do: nil
  defp decimal(number), do: Integer.to_string(number)

  defp id(nil, _pattern), do: {:ok, nil}

  defp id(value, pattern) when is_binary(value) do
    if Regex.match?(pattern, value) and String.trim(value, "0") != "",
      do: {:ok, String.downcase(value)},
      else: :invalid
  end

  defp id(_, _), do: :invalid

  defp time(nil), do: {:ok, nil}

  defp time(value) when is_binary(value) and byte_size(value) in 1..20 do
    if Regex.match?(~r/\A[0-9]+\z/, value) do
      case Integer.parse(value) do
        {0, ""} -> {:ok, nil}
        {time, ""} when time <= @unsigned_max -> {:ok, time}
        _ -> :invalid
      end
    else
      :invalid
    end
  end

  defp time(_), do: :invalid
end
