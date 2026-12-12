defmodule Alchemy.Artifact do
  @moduledoc false

  @max_bytes 1_048_576
  @id ~r/\A[A-Za-z0-9_-]{1,64}\z/

  def decode(input) when is_binary(input) and byte_size(input) <= @max_bytes do
    case JSON.decode(input, nil,
           object_start: fn _ -> %{} end,
           object_push: fn key, value, object ->
             if Map.has_key?(object, key), do: throw(:invalid_artifact)
             Map.put(object, key, value)
           end,
           object_finish: fn object, outer -> {object, outer} end
         ) do
      {value, _, ""} -> {:ok, value}
      _ -> {:error, :invalid_artifact}
    end
  rescue
    ArgumentError -> {:error, :invalid_artifact}
  catch
    :throw, :invalid_artifact -> {:error, :invalid_artifact}
  end

  def decode(_), do: {:error, :invalid_artifact}

  def decode_original_envelope(input, kind, producer) do
    with {:ok,
          %{
            "schema_version" => 1,
            "kind" => ^kind,
            "producer" => ^producer,
            "artifact_id" => artifact,
            "run_id" => run,
            "payload" => payload
          } = envelope}
         when map_size(envelope) == 6 <- decode(input),
         true <- valid_id?(artifact) and valid_id?(run) do
      {:ok, artifact, payload}
    else
      _ -> {:error, :invalid_artifact}
    end
  end

  def decode_input_envelope(input, kind, producer, input_count) do
    with {:ok,
          %{
            "schema_version" => 1,
            "kind" => ^kind,
            "producer" => ^producer,
            "artifact_id" => artifact,
            "run_id" => run,
            "input_ids" => input_ids,
            "payload" => payload
          } = envelope}
         when map_size(envelope) == 7 and is_list(input_ids) and length(input_ids) == input_count <-
           decode(input),
         true <-
           artifact not in input_ids and Enum.all?([artifact, run | input_ids], &valid_id?/1) do
      {:ok, input_ids, payload}
    else
      _ -> {:error, :invalid_artifact}
    end
  end

  def valid_id?(id), do: is_binary(id) and Regex.match?(@id, id)
end
