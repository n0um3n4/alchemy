defmodule Alchemy.Blackbox.OtlpIndex do
  @moduledoc false

  alias Alchemy.{Artifact, Blackbox.OtlpFrames}

  @ttl 24 * 60 * 60
  @page 40
  @deadline 90_000
  @max_services 32
  @options ["-batch", "-bail", "-safe", "-json", "-init", "/dev/null", "-cmd", ".timeout 750"]
  @schema """
  PRAGMA page_size = 4096;
  PRAGMA max_page_count = 524288;
  PRAGMA synchronous = FULL;
  BEGIN IMMEDIATE;
  CREATE TABLE manifest (
    source TEXT PRIMARY KEY, sha256 TEXT NOT NULL, bytes INTEGER NOT NULL,
    observations INTEGER NOT NULL, expires INTEGER NOT NULL
  ) STRICT;
  CREATE TABLE events (
    ordinal INTEGER PRIMARY KEY, service TEXT NOT NULL, digest BLOB NOT NULL,
    body TEXT NOT NULL, UNIQUE (service, digest)
  ) STRICT;
  """

  def import(store, id, file, aliases) do
    with true <- Artifact.valid_id?(id),
         true <-
           length(aliases) in 1..@max_services and Enum.all?(aliases, &Artifact.valid_id?/1),
         services = MapSet.new(aliases),
         true <- MapSet.size(services) == length(aliases),
         final = index_path(store),
         {:error, :enoent} <- File.lstat(final) do
      stage = final <> ".staged." <> Base.encode16(:crypto.strong_rand_bytes(8), case: :lower)
      stage_index(store.sqlite, stage, final, id, file, services)
    else
      {:ok, _} -> {:error, :conflict}
      false -> {:error, :invalid_input}
      _ -> {:error, :internal}
    end
  end

  def summary(store, id) do
    with {:ok, manifest} <- manifest(store, id),
         {:ok, services} <-
           query(
             store,
             "SELECT service AS service_alias, count(*) AS records FROM events GROUP BY service ORDER BY service;"
           ) do
      indexed = Enum.sum(Enum.map(services, & &1["records"]))

      {:ok,
       Map.merge(manifest, %{
         "normalizer" => "otlp_frames_v1",
         "indexed_records" => indexed,
         "deduplicated_records" => manifest["observations"] - indexed,
         "services" => services
       })}
    end
  end

  def page(store, id, cursor) do
    with {:ok, %{"source_sha256" => digest}} <- manifest(store, id),
         {:ok, ordinal} <- position(cursor, digest),
         {:ok, rows} <-
           query(
             store,
             "SELECT ordinal, hex(digest) AS digest, body FROM events WHERE ordinal > #{ordinal} ORDER BY ordinal LIMIT #{@page + 1};"
           ),
         {page, remaining} = Enum.split(rows, @page),
         {:ok, records} <- decode_rows(page) do
      result = %{"source_id" => id, "records" => records}

      if remaining == [],
        do: {:ok, result},
        else: {:ok, Map.put(result, "next_cursor", "#{digest}.#{List.last(records)["ordinal"]}")}
    end
  end

  def read_pages(store, id) do
    port = Port.open({:fd, 0, 1}, [:binary, :eof, {:line, 73}])
    read_cursor(port, store, id)
  end

  defp read_cursor(port, store, id) do
    receive do
      {^port, {:data, {:eol, cursor}}} when byte_size(cursor) <= 72 ->
        cursor = if cursor == "", do: nil, else: cursor

        result =
          case page(store, id, cursor) do
            {:ok, value} -> value
            {:error, code} -> %{"code" => code}
          end

        true = Port.command(port, [JSON.encode!(result), "\n"])
        read_cursor(port, store, id)

      {^port, {:data, _}} ->
        {:error, :invalid_input}

      {^port, :eof} ->
        :ok
    end
  end

  defp stage_index(sqlite, stage, final, id, file, services) do
    case File.open(stage, [:write, :exclusive]) do
      {:ok, descriptor} ->
        File.close(descriptor)

        try do
          with :ok <- File.chmod(stage, 0o600),
               task = Task.async(fn -> build_index(sqlite, stage, id, file, services) end),
               {:ok, {:ok, input}} <-
                 Task.yield(task, @deadline) || Task.shutdown(task, :brutal_kill),
               :ok <- verify_stage(sqlite, stage, id, input),
               :ok <- File.ln(stage, final) do
            :ok
          else
            nil -> {:error, :deadline}
            {:ok, {:error, _} = error} -> error
            {:error, :eexist} -> {:error, :conflict}
            _ -> {:error, :internal}
          end
        after
          File.rm(stage)
          File.rm(stage <> "-journal")
        end

      _ ->
        {:error, :internal}
    end
  end

  defp verify_stage(sqlite, stage, id, input) do
    with {:ok,
          [%{"source" => ^id, "sha256" => digest, "bytes" => bytes, "observations" => count}]} <-
           query_file(sqlite, stage, "SELECT source, sha256, bytes, observations FROM manifest;"),
         true <- {digest, bytes, count} == {input.sha256, input.bytes, input.rows},
         {:ok, [%{"records" => records}]} <-
           query_file(sqlite, stage, "SELECT count(*) AS records FROM events;"),
         true <- records in 1..count do
      :ok
    else
      _ -> {:error, :internal}
    end
  end

  defp build_index(sqlite, stage, id, file, services) do
    port =
      Port.open({:spawn_executable, sqlite}, [
        :binary,
        :exit_status,
        :stderr_to_stdout,
        args: @options ++ [stage]
      ])

    try do
      true = Port.command(port, @schema)

      result =
        OtlpFrames.reduce(file, services, fn ordinal, record ->
          encoded = JSON.encode!(record)
          digest = :crypto.hash(:sha256, encoded) |> Base.encode16()
          service = sql_text(record["service_alias"])
          value = sql_text(encoded)

          true =
            Port.command(port, [
              "INSERT INTO events VALUES (",
              Integer.to_string(ordinal),
              ",",
              service,
              ", X'",
              digest,
              "',",
              value,
              ") ON CONFLICT (service, digest) DO NOTHING;\n"
            ])

          :ok
        end)

      finish_index(port, id, result)
    rescue
      ArgumentError -> {:error, :internal}
    after
      if Port.info(port), do: Port.close(port)
    end
  end

  defp finish_index(port, id, {:ok, input}) do
    expires = System.system_time(:second) + @ttl

    true =
      Port.command(port, """
      INSERT INTO manifest VALUES (#{sql_text(id)}, #{sql_text(input.sha256)}, #{input.bytes}, #{input.rows}, #{expires});
      COMMIT;
      .quit
      """)

    with :ok <- await_writer(port), do: {:ok, input}
  end

  defp finish_index(port, _, {:error, _} = error) do
    true = Port.command(port, "ROLLBACK;\n.quit\n")
    await_writer(port)
    error
  end

  defp await_writer(port) do
    receive do
      {^port, {:data, _}} -> await_writer(port)
      {^port, {:exit_status, 0}} -> :ok
      {^port, {:exit_status, _}} -> {:error, :internal}
    after
      @deadline -> {:error, :deadline}
    end
  end

  defp manifest(store, id) do
    with true <- Artifact.valid_id?(id),
         {:ok, [manifest]} <-
           query(store, """
           SELECT source AS source_id, sha256 AS source_sha256, bytes AS input_bytes, observations
           FROM manifest WHERE source = #{sql_text(id)} AND expires > #{System.system_time(:second)};
           """) do
      {:ok, manifest}
    else
      _ -> {:error, :unavailable_reference}
    end
  end

  defp position(nil, _), do: {:ok, 0}

  defp position(cursor, digest) when is_binary(cursor) and byte_size(cursor) <= 72 do
    with [^digest, value] <- String.split(cursor, ".", parts: 2),
         {ordinal, ""} when ordinal in 1..250_000 <- Integer.parse(value) do
      {:ok, ordinal}
    else
      _ -> {:error, :unavailable_reference}
    end
  end

  defp position(_, _), do: {:error, :unavailable_reference}

  defp decode_rows(rows) do
    Enum.reduce_while(Enum.reverse(rows), {:ok, []}, fn row, {:ok, entries} ->
      body = row["body"]

      with true <- Base.encode16(:crypto.hash(:sha256, body)) == row["digest"],
           {:ok, record} when is_map(record) <- Artifact.decode(body) do
        {:cont, {:ok, [Map.put(record, "ordinal", row["ordinal"]) | entries]}}
      else
        _ -> {:halt, {:error, :unavailable_reference}}
      end
    end)
  end

  defp query(store, statement), do: query_file(store.sqlite, index_path(store), statement)

  defp query_file(sqlite, path, statement) do
    with {:ok, %File.Stat{type: :regular}} <- File.lstat(path) do
      case System.cmd(sqlite, @options ++ ["-readonly", path, statement], stderr_to_stdout: true) do
        {"", 0} -> {:ok, []}
        {rows, 0} -> JSON.decode(rows)
        _ -> {:error, :unavailable_reference}
      end
    else
      _ -> {:error, :unavailable_reference}
    end
  end

  defp index_path(store),
    do: Path.join(Path.dirname(store.path), "otlp_#{store.workspace}.sqlite")

  defp sql_text(value), do: "CAST(X'#{Base.encode16(value)}' AS TEXT)"
end
