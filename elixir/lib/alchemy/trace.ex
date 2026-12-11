defmodule Alchemy.Trace do
  @moduledoc """
  Offline fixture rule for observed commits in an ordered ACKcident trace.
  Trace evidence is separate from the durable history verdict.
  """

  alias Alchemy.Artifact

  @events ~w(committed worker_crashed redelivered deduplicated)
  @max_integer 9_007_199_254_740_991

  @spec investigate_envelope(binary()) :: {:ok, map()} | {:error, :invalid_trace}
  def investigate_envelope(input) do
    with {:ok,
          %{
            "schema_version" => 1,
            "kind" => "failure_trace",
            "producer" => "ackcident",
            "artifact_id" => source,
            "run_id" => run,
            "payload" => payload
          } = envelope}
         when map_size(envelope) == 6 <- Artifact.decode(input),
         true <- Artifact.valid_id?(run) do
      investigate(source, payload)
    else
      _ -> {:error, :invalid_trace}
    end
  end

  @spec investigate(String.t(), map()) :: {:ok, map()} | {:error, :invalid_trace}
  def investigate(source, %{"events" => events} = payload)
      when map_size(payload) == 1 and is_list(events) and length(events) in 1..4096 do
    if Artifact.valid_id?(source) do
      initial = %{last: 0, first: %{}, reported: MapSet.new(), findings: [], gaps: []}

      case Enum.reduce_while(events, initial, &step(&1, &2, source)) do
        :error ->
          {:error, :invalid_trace}

        result ->
          {:ok,
           %{"findings" => Enum.reverse(result.findings), "gaps" => Enum.reverse(result.gaps)}}
      end
    else
      {:error, :invalid_trace}
    end
  end

  def investigate(_, _), do: {:error, :invalid_trace}

  defp step(
         %{"seq" => seq, "event" => event, "operation_id" => key, "attempt" => attempt} = row,
         state,
         source
       )
       when map_size(row) == 4 and is_integer(seq) and seq > state.last and seq <= @max_integer and
              event in @events and is_integer(attempt) and attempt in 1..@max_integer do
    if Artifact.valid_id?(key) do
      gaps =
        if seq == state.last + 1,
          do: state.gaps,
          else: [%{"from" => state.last + 1, "to" => seq - 1} | state.gaps]

      state = %{state | last: seq, gaps: gaps}

      if event == "committed",
        do: {:cont, observe(state, source, key, seq, attempt)},
        else: {:cont, state}
    else
      {:halt, :error}
    end
  end

  defp step(_, _, _), do: {:halt, :error}

  defp observe(state, source, key, seq, attempt) do
    case Map.fetch(state.first, key) do
      :error ->
        %{state | first: Map.put(state.first, key, {seq, attempt})}

      {:ok, {_, ^attempt}} ->
        state

      {:ok, {previous, _}} ->
        if MapSet.member?(state.reported, key) do
          state
        else
          finding = %{
            "rule" => "duplicate_commit",
            "confidence" => "observed",
            "evidence" => Enum.map([previous, seq], &%{"source_id" => source, "seq" => &1})
          }

          %{
            state
            | findings: [finding | state.findings],
              reported: MapSet.put(state.reported, key)
          }
        end
    end
  end
end
