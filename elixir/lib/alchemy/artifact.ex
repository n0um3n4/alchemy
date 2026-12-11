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

  def valid_id?(id), do: is_binary(id) and Regex.match?(@id, id)
end
