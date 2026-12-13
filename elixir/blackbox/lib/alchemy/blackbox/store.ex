defmodule Alchemy.Blackbox.Store do
  @moduledoc false
  import Bitwise
  alias Alchemy.Artifact

  @ttl 24 * 60 * 60
  @bytes 32 * 1024
  @capacity 64
  @lock_ms 750

  def open(directory, workspace) do
    with true <- Artifact.valid_id?(workspace),
         {:ok, %File.Stat{type: :directory, mode: mode}} when (mode &&& 0o077) == 0 <-
           File.lstat(directory),
         sqlite when is_binary(sqlite) <- System.find_executable("sqlite3"),
         store = %{
           path: Path.expand("blackbox.sqlite", directory),
           sqlite: sqlite,
           workspace: workspace
         },
         {:ok, _} <-
           query(store, """
           CREATE TABLE IF NOT EXISTS records (
             workspace TEXT NOT NULL, id TEXT NOT NULL, kind TEXT NOT NULL,
             source_id TEXT, digest TEXT NOT NULL, bytes BLOB NOT NULL,
             expires INTEGER NOT NULL, PRIMARY KEY (workspace, id)
           ) STRICT
           """) do
      {:ok, store}
    else
      {:error, :deadline} = deadline -> deadline
      _ -> {:error, :unavailable_reference}
    end
  end

  def put(store, id, kind, value, source \\ nil) do
    bytes = JSON.encode!(value)

    if byte_size(bytes) <= @bytes and Artifact.valid_id?(id) do
      insert(store, id, kind, bytes, source)
    else
      {:error, :invalid_input}
    end
  end

  def put_once(store, id, kind, value, source \\ nil) do
    case put(store, id, kind, value, source) do
      {:error, :conflict} ->
        if get(store, id, kind) == {:ok, value}, do: :ok, else: {:error, :conflict}

      result ->
        result
    end
  end

  def get(store, id, kind) do
    with true <- Artifact.valid_id?(id),
         {:ok, [%{"body" => hex, "digest" => digest}]} <-
           query(store, """
           SELECT hex(bytes) AS body, digest
           FROM records AS current
           WHERE workspace = #{text(store.workspace)} AND id = #{text(id)} AND kind = #{text(kind)}
           AND expires > #{System.system_time(:second)}
           AND (source_id IS NULL OR EXISTS (
             SELECT 1 FROM records AS source
             WHERE source.workspace = current.workspace AND source.id = current.source_id
             AND source.expires > #{System.system_time(:second)}
           ))
           """),
         {:ok, bytes} <- Base.decode16(hex),
         ^digest <- digest(bytes),
         {:ok, value} <- Artifact.decode(bytes) do
      {:ok, value}
    else
      {:error, :deadline} = deadline -> deadline
      _ -> {:error, :unavailable_reference}
    end
  end

  defp insert(store, id, kind, bytes, source) do
    now = System.system_time(:second)
    workspace = text(store.workspace)

    sql = """
    INSERT INTO records (workspace, id, kind, source_id, digest, bytes, expires)
    SELECT #{workspace}, #{text(id)}, #{text(kind)}, #{text(source)}, #{text(digest(bytes))},
           X'#{Base.encode16(bytes)}', #{now + @ttl}
    WHERE (SELECT count(*) FROM records WHERE workspace = #{workspace}) < #{@capacity}
       AND (#{text(source)} IS NULL OR EXISTS (
         SELECT 1 FROM records WHERE workspace = #{workspace} AND id = #{text(source)}
         AND expires > #{now}
       ))
    ON CONFLICT (workspace, id) DO NOTHING
    RETURNING id
    """

    case query(store, sql) do
      {:ok, [%{"id" => ^id}]} -> :ok
      {:ok, []} -> {:error, :conflict}
      {:error, :deadline} = deadline -> deadline
      _ -> {:error, :internal}
    end
  end

  defp digest(bytes), do: :crypto.hash(:sha256, bytes) |> Base.encode16()
  defp text(nil), do: "NULL"
  defp text(value), do: "CAST(X'#{Base.encode16(value)}' AS TEXT)"

  defp query(store, statement) do
    case System.cmd(
           store.sqlite,
           [
             "-batch",
             "-bail",
             "-safe",
             "-json",
             "-init",
             "/dev/null",
             "-cmd",
             ".timeout #{@lock_ms}",
             store.path,
             statement
           ],
           stderr_to_stdout: true
         ) do
      {"", 0} ->
        {:ok, []}

      {rows, 0} ->
        JSON.decode(rows)

      {error, _} ->
        if String.contains?(error, "database is locked (5)"),
          do: {:error, :deadline},
          else: {:error, :storage}
    end
  end
end
