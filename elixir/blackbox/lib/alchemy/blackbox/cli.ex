defmodule Alchemy.Blackbox.Cli do
  @moduledoc false
  require Logger

  alias Alchemy.Blackbox.{
    Deployment,
    Ordering,
    Otlp,
    OtlpIndex,
    QueueSamples,
    Server,
    Store,
    TraceSnapshot
  }

  def main(args) do
    Logger.configure(level: :none)

    case run(args) do
      :ok ->
        :ok

      {:ok, value} ->
        IO.puts(JSON.encode!(value))

      {:error, code} ->
        IO.puts(:stderr, JSON.encode!(%{"code" => code}))
        System.halt(1)
    end
  end

  defp run(["stdio", directory, workspace]) do
    with {:ok, store} <- Store.open(directory, workspace) do
      Application.put_env(:alchemy_blackbox, :store, store)
      Alchemy.MCP.Stdio.run(Server)
    end
  end

  defp run(["import-trace", directory, workspace, file]) do
    with {:ok, store} <- Store.open(directory, workspace) do
      TraceSnapshot.register(store, file)
    end
  end

  defp run(["import-trace", directory, workspace, file, rule, workers, chunk]) do
    with {:ok, store} <- Store.open(directory, workspace),
         {count, ""} <- Integer.parse(workers),
         {size, ""} <- Integer.parse(chunk) do
      TraceSnapshot.register(store, file, rule, count, size)
    else
      {:error, _} = error -> error
      _ -> {:error, :invalid_input}
    end
  end

  defp run(["trace-manifest", directory, workspace, id]) do
    with {:ok, store} <- Store.open(directory, workspace),
         {:ok, snapshot} <- Store.get(store, id, "trace") do
      {:ok, TraceSnapshot.manifest(snapshot)}
    end
  end

  defp run(["trace-findings", directory, workspace, id]) do
    with {:ok, store} <- Store.open(directory, workspace),
         {:ok, snapshot} <- Store.get(store, id, "trace") do
      {:ok, snapshot["report"]}
    end
  end

  defp run(["import-otlp", directory, workspace, id, file]) do
    with {:ok, store} <- Store.open(directory, workspace),
         {:ok, bytes} <- read(file),
         {:ok, index} <- Otlp.normalize(bytes),
         :ok <- Store.put(store, id, "otlp", index) do
      {:ok, Map.take(index, ["normalizer", "source_sha256", "counts"])}
    end
  end

  defp run(["import-otlp-index", directory, workspace, id, file | aliases]) do
    with {:ok, store} <- Store.open(directory, workspace),
         :ok <- OtlpIndex.import(store, id, file, aliases) do
      OtlpIndex.summary(store, id)
    end
  end

  defp run(["otlp-index-summary", directory, workspace, id]) do
    with {:ok, store} <- Store.open(directory, workspace), do: OtlpIndex.summary(store, id)
  end

  defp run(["otlp-index-page", directory, workspace, id | cursor]) when length(cursor) <= 1 do
    with {:ok, store} <- Store.open(directory, workspace) do
      OtlpIndex.page(store, id, List.first(cursor))
    end
  end

  defp run(["otlp-index-reader", directory, workspace, id]) do
    with {:ok, store} <- Store.open(directory, workspace), do: OtlpIndex.read_pages(store, id)
  end

  defp run(["index", directory, workspace, id]) do
    with {:ok, store} <- Store.open(directory, workspace), do: Store.get(store, id, "otlp")
  end

  defp run(["import-deployment", directory, workspace, id, file]) do
    with {:ok, store} <- Store.open(directory, workspace),
         {:ok, bytes} <- read(file),
         {:ok, evidence} <- Deployment.seal(bytes),
         :ok <- Store.put(store, id, "deployment", evidence) do
      {:ok, Map.take(evidence, ["normalizer", "source_sha256"])}
    end
  end

  defp run(["deployment", directory, workspace, source, rollout, operation]) do
    with {:ok, store} <- Store.open(directory, workspace),
         {:ok, evidence} <- Store.get(store, source, "deployment") do
      Deployment.compare(evidence, source, rollout, operation)
    end
  end

  defp run(["deployment-evidence", directory, workspace, source, seq]) do
    with {:ok, store} <- Store.open(directory, workspace),
         {ordinal, ""} when ordinal > 0 <- Integer.parse(seq),
         {:ok, evidence} <- Store.get(store, source, "deployment"),
         %{} = record <-
           Enum.find(evidence["deployments"] ++ evidence["cohorts"], &(&1["seq"] == ordinal)) do
      {:ok, Map.put(record, "source_id", source)}
    else
      _ -> {:error, :unavailable_reference}
    end
  end

  defp run(["report", directory, workspace, id]) do
    with {:ok, store} <- Store.open(directory, workspace), do: Store.get(store, id, "report")
  end

  defp run(["import-queue", directory, workspace, id, file]) do
    with {:ok, store} <- Store.open(directory, workspace),
         {:ok, bytes} <- read(file),
         {:ok, evidence} <- QueueSamples.seal(bytes),
         :ok <- Store.put(store, id, "queue", evidence) do
      {:ok, Map.take(evidence, ["normalizer", "source_sha256"])}
    end
  end

  defp run(["queue", directory, workspace, source, queue, finish]) do
    with {minute, ""} <- Integer.parse(finish),
         {:ok, store} <- Store.open(directory, workspace),
         {:ok, evidence} <- Store.get(store, source, "queue") do
      QueueSamples.compare(evidence, source, queue, minute)
    else
      {:error, _} = error -> error
      _ -> {:error, :invalid_input}
    end
  end

  defp run(["queue-evidence", directory, workspace, source, seq]) do
    with {:ok, store} <- Store.open(directory, workspace),
         {ordinal, ""} when ordinal > 0 <- Integer.parse(seq),
         {:ok, evidence} <- Store.get(store, source, "queue"),
         %{} = record <- Enum.find(evidence["samples"], &(&1["seq"] == ordinal)) do
      {:ok, Map.put(record, "source_id", source)}
    else
      _ -> {:error, :unavailable_reference}
    end
  end

  defp run(["order", directory, workspace, id, left, right, clock_error | sequence]) do
    with {:ok, store} <- Store.open(directory, workspace),
         {:ok, index} <- Store.get(store, id, "otlp"),
         {bound, ""} when bound >= 0 <- Integer.parse(clock_error),
         {left_ordinal, ""} <- Integer.parse(left),
         {right_ordinal, ""} when left_ordinal != right_ordinal <- Integer.parse(right),
         left when is_map(left) <- Enum.find(index["records"], &(&1["ordinal"] == left_ordinal)),
         right when is_map(right) <-
           Enum.find(index["records"], &(&1["ordinal"] == right_ordinal)),
         left_interval = Ordering.interval(left, bound),
         right_interval = Ordering.interval(right, bound),
         {:ok, edges} <- sequence_edges(sequence, left_interval.id, right_interval.id) do
      {:ok, Ordering.compare(left_interval, right_interval, edges)}
    else
      _ -> {:error, :invalid_input}
    end
  end

  defp run(_), do: {:error, :invalid_input}

  defp sequence_edges([], _, _), do: {:ok, []}
  defp sequence_edges(["left-first"], left, right), do: {:ok, [{left, right}]}
  defp sequence_edges(["right-first"], left, right), do: {:ok, [{right, left}]}
  defp sequence_edges(_, _, _), do: {:error, :invalid_input}

  defp read(path) do
    case File.open(path, [:read, :binary], &IO.binread(&1, 1_048_577)) do
      {:ok, bytes} when is_binary(bytes) and byte_size(bytes) <= 1_048_576 -> {:ok, bytes}
      _ -> {:error, :invalid_input}
    end
  end
end
