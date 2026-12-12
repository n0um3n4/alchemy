defmodule Alchemy.History do
  @moduledoc "Independently validates synthetic reservation and register histories for M1.3."

  alias Alchemy.Artifact

  @max_tick 9_007_199_254_740_991
  @register_values -2_147_483_648..2_147_483_647

  @spec validate(binary()) :: :ok | {:error, :invalid_history}
  def validate(input) do
    case Artifact.decode(input) do
      {:ok, payload} -> validate_payload(payload)
      {:error, :invalid_artifact} -> {:error, :invalid_history}
    end
  end

  @spec validate_envelope(binary()) :: :ok | {:error, :invalid_history}
  def validate_envelope(input) do
    case Artifact.decode_original_envelope(input, "history", "ackcident") do
      {:ok, _artifact, payload} -> validate_payload(payload)
      {:error, :invalid_artifact} -> {:error, :invalid_history}
    end
  end

  @spec validate_register_envelope(binary()) :: :ok | {:error, :invalid_register_history}
  def validate_register_envelope(input) do
    with {:ok, _artifact, payload} <-
           Artifact.decode_original_envelope(input, "history", "ackcident"),
         true <- valid_register_payload?(payload) do
      :ok
    else
      _ -> {:error, :invalid_register_history}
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
         %{"action" => "reserve", "outcome" => outcome, "result" => result} = operation
       )
       when map_size(operation) == 8 do
    valid_interval?(operation) and
      {outcome, result} in [{"unknown", nil}, {"aborted", 0}, {"committed", 0}, {"committed", 1}]
  end

  defp valid_operation?(_), do: false

  defp valid_register_payload?(
         %{
           "model" => "register_v1",
           "complete" => complete,
           "operations" => [%{"key" => key} | _] = operations
         } = payload
       )
       when map_size(payload) == 3 and is_boolean(complete) and length(operations) in 1..24 do
    Enum.all?(operations, &valid_register_operation?(&1, key)) and valid_sequence?(operations)
  end

  defp valid_register_payload?(_), do: false

  defp valid_register_operation?(
         %{
           "key" => key,
           "action" => action,
           "outcome" => outcome,
           "value" => value,
           "result" => result
         } = operation,
         key
       )
       when map_size(operation) == 9 do
    valid_interval?(operation) and valid_register_values?(action, outcome, value, result)
  end

  defp valid_register_operation?(_, _), do: false

  defp valid_register_values?("write", outcome, value, nil)
       when outcome in ["committed", "aborted", "unknown"],
       do: is_integer(value) and value in @register_values

  defp valid_register_values?("read", "committed", nil, result),
    do: is_integer(result) and result in @register_values

  defp valid_register_values?("read", outcome, nil, nil) when outcome in ["aborted", "unknown"],
    do: true

  defp valid_register_values?(_, _, _, _), do: false

  defp valid_interval?(%{
         "op_id" => id,
         "client_id" => client,
         "key" => key,
         "start_tick" => first,
         "end_tick" => last
       })
       when is_integer(first) and is_integer(last) and first >= 0 and first < last and
              last <= @max_tick do
    Enum.all?([id, client, key], &Artifact.valid_id?/1)
  end

  defp valid_interval?(_), do: false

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
