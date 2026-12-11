defmodule Alchemy.Trace do
  @moduledoc """
  Offline fixture rule for observed commits in an ordered ACKcident trace.
  Trace evidence is separate from the durable history verdict.
  """

  @events ~w(committed worker_crashed redelivered deduplicated)
  @fields ~w(seq event operation_id attempt)
  @id ~r/\A[A-Za-z0-9_-]{1,64}\z/

  @spec investigate(String.t(), map()) :: {:ok, map()} | {:error, :invalid_trace}
  def investigate(source, %{"events" => events} = payload)
      when is_binary(source) and map_size(payload) == 1 and is_list(events) and
             length(events) in 1..4096 do
    if Regex.match?(@id, source) do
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
       when is_integer(seq) and seq > state.last and event in @events and
              is_binary(key) and is_integer(attempt) and attempt > 0 do
    if Regex.match?(@id, key) and Map.keys(row) -- @fields == [] do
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
