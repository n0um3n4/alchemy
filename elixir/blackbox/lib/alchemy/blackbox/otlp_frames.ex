defmodule Alchemy.Blackbox.OtlpFrames do
  @moduledoc false

  alias Alchemy.{Artifact, Blackbox.Otlp}

  @chunk_bytes 64 * 1024
  @max_bytes 512 * 1024 * 1024
  @max_records 250_000
  @markers ["[", "]", "{", "}", ~s("), <<92>>]

  def reduce(path, services, acknowledge) when is_function(acknowledge, 2) do
    with {:ok, %File.Stat{type: :regular, size: size}} when size in 1..@max_bytes <-
           File.lstat(path),
         {:ok, result} <-
           File.open(path, [:read, :binary], fn file ->
             read(file, <<>>, :crypto.hash_init(:sha256), 0, 0, services, acknowledge)
           end) do
      result
    else
      _ -> {:error, :invalid_input}
    end
  end

  defp read(file, rest, digest, bytes, count, services, acknowledge) do
    case IO.binread(file, @chunk_bytes) do
      :eof ->
        tail = if rest == <<>>, do: [], else: [rest]

        with {:ok, rows} when rows > 0 <- records(tail, count, services, acknowledge) do
          {:ok,
           %{
             bytes: bytes,
             rows: rows,
             sha256: Base.encode16(:crypto.hash_final(digest), case: :lower)
           }}
        else
          _ -> {:error, :invalid_input}
        end

      chunk when is_binary(chunk) and bytes + byte_size(chunk) <= @max_bytes ->
        [tail | complete] = Enum.reverse(:binary.split(rest <> chunk, "\n", [:global]))

        with true <- byte_size(tail) <= @chunk_bytes,
             {:ok, rows} <- records(Enum.reverse(complete), count, services, acknowledge) do
          read(
            file,
            tail,
            :crypto.hash_update(digest, chunk),
            bytes + byte_size(chunk),
            rows,
            services,
            acknowledge
          )
        else
          false -> {:error, :invalid_input}
          error -> error
        end

      _ ->
        {:error, :invalid_input}
    end
  end

  defp records(frames, count, services, acknowledge) do
    Enum.reduce_while(frames, {:ok, count}, fn bytes, {:ok, ordinal} ->
      with true <- ordinal < @max_records and byte_size(bytes) in 1..@chunk_bytes,
           true <- bounded_depth?(bytes),
           {:ok, %{"service_alias" => service, "otlp" => document} = frame}
           when map_size(frame) == 2 and is_map(document) <- Artifact.decode(bytes),
           true <- MapSet.member?(services, service),
           {:ok, normalized} <- Otlp.single_record(document),
           :ok <- acknowledge.(ordinal + 1, Map.put(normalized, "service_alias", service)) do
        {:cont, {:ok, ordinal + 1}}
      else
        {:error, :deadline} = error -> {:halt, error}
        {:error, :internal} = error -> {:halt, error}
        _ -> {:halt, {:error, :invalid_input}}
      end
    end)
  end

  defp bounded_depth?(bytes) do
    depth =
      bytes
      |> :binary.matches(@markers)
      |> Enum.reduce_while({0, false, -1}, fn {position, 1}, {depth, quoted, skip} = state ->
        if position == skip do
          {:cont, state}
        else
          case {:binary.at(bytes, position), quoted} do
            {?\", _} ->
              {:cont, {depth, not quoted, skip}}

            {92, true} ->
              {:cont, {depth, true, position + 1}}

            {_, true} ->
              {:cont, state}

            {marker, false} when marker in [?[, ?{] and depth < 32 ->
              {:cont, {depth + 1, false, skip}}

            {marker, false} when marker in [?], ?}] and depth > 0 ->
              {:cont, {depth - 1, false, skip}}

            _ ->
              {:halt, :invalid}
          end
        end
      end)

    match?({0, false, _}, depth)
  end
end
