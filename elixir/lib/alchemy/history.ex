defmodule Alchemy.History do
  @moduledoc "Independently validates synthetic reservation histories for M1.3."

  @max_tick 9_007_199_254_740_991
  @id ~r/\A[A-Za-z0-9_-]{1,64}\z/

  @spec validate(binary()) :: :ok | {:error, :invalid_history}
  def validate(input) do
    with {:ok, payload} <- decode(input), do: validate_payload(payload)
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
         when map_size(envelope) == 6 <- decode(input),
         true <- valid_id?(artifact) and valid_id?(run) do
      validate_payload(payload)
    else
      _ -> {:error, :invalid_history}
    end
  end

  defp decode(input) when is_binary(input) and byte_size(input) <= 1_048_576 do
    case JSON.decode(input, nil,
           object_start: fn _ -> %{} end,
           object_push: fn key, value, object ->
             if Map.has_key?(object, key), do: throw(:invalid_history)
             Map.put(object, key, value)
           end,
           object_finish: fn object, outer -> {object, outer} end
         ) do
      {value, _, ""} -> {:ok, value}
      _ -> {:error, :invalid_history}
    end
  rescue
    ArgumentError -> {:error, :invalid_history}
  catch
    :throw, :invalid_history -> {:error, :invalid_history}
  end

  defp decode(_), do: {:error, :invalid_history}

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
    Enum.all?([id, client, key], &valid_id?/1) and
      {outcome, result} in [{"unknown", nil}, {"aborted", 0}, {"committed", 0}, {"committed", 1}]
  end

  defp valid_operation?(_), do: false

  defp valid_id?(id), do: is_binary(id) and Regex.match?(@id, id)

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
