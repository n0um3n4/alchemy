defmodule Alchemy.History do
  @moduledoc "Independently validates synthetic reservation histories for M1.3."

  alias Alchemy.Artifact

  @max_tick 9_007_199_254_740_991

  @spec validate(binary()) :: :ok | {:error, :invalid_history}
  def validate(input) do
    case Artifact.decode(input) do
      {:ok, payload} -> validate_payload(payload)
      {:error, :invalid_artifact} -> {:error, :invalid_history}
    end
  end

  @spec validate_envelope(binary()) :: :ok | {:error, :invalid_history}
  def validate_envelope(input) do
    with {:ok,
          %{
            "schema_version" => 1,
            "kind" => "history",
            "producer" => "ackcident",
            "artifact_id" => artifact,
            "run_id" => run,
            "payload" => payload
          } = envelope}
         when map_size(envelope) == 6 <- Artifact.decode(input),
         true <- Artifact.valid_id?(artifact) and Artifact.valid_id?(run) do
      validate_payload(payload)
    else
      _ -> {:error, :invalid_history}
    end
  end

  defp validate_payload(
         %{"model" => "reservation_once_v1", "complete" => complete, "operations" => ops} =
           history
       )
       when map_size(history) == 3 and is_boolean(complete) and is_list(ops) and
              length(ops) in 1..2048 do
    if Enum.all?(ops, &valid_operation?/1) and valid_sequence?(ops),
      do: :ok,
      else: {:error, :invalid_history}
  end

  defp validate_payload(_), do: {:error, :invalid_history}

  defp valid_operation?(
         %{
           "op_id" => id,
           "client_id" => client,
           "key" => key,
           "action" => "reserve",
           "start_tick" => first,
           "end_tick" => last,
           "outcome" => outcome,
           "result" => result
         } = operation
       )
       when map_size(operation) == 8 and is_integer(first) and is_integer(last) and
              first >= 0 and first < last and last <= @max_tick do
    Enum.all?([id, client, key], &Artifact.valid_id?/1) and
      {outcome, result} in [{"unknown", nil}, {"aborted", 0}, {"committed", 0}, {"committed", 1}]
  end

  defp valid_operation?(_), do: false

  defp valid_sequence?(ops) do
    ops
    |> Enum.sort_by(& &1["start_tick"])
    |> Enum.reduce_while({MapSet.new(), MapSet.new(), %{}}, fn op, {ids, ticks, client_ends} ->
      %{"op_id" => id, "client_id" => client, "start_tick" => first, "end_tick" => last} = op

      if MapSet.member?(ids, id) or MapSet.member?(ticks, first) or
           MapSet.member?(ticks, last) or Map.get(client_ends, client, -1) >= first do
        {:halt, false}
      else
        {:cont,
         {MapSet.put(ids, id), ticks |> MapSet.put(first) |> MapSet.put(last),
          Map.put(client_ends, client, last)}}
      end
    end) != false
  end
end
