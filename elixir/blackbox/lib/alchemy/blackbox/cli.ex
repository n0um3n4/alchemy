defmodule Alchemy.Blackbox.Cli do
  @moduledoc false
  require Logger
  alias Alchemy.{Artifact, Trace}
  alias Alchemy.Blackbox.{Deployment, Ordering, Otlp, Server, Store}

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
    with {:ok, store} <- Store.open(directory, workspace),
         {:ok, bytes} <- read(file),
         {:ok, report} <- Trace.investigate_envelope(bytes),
         {:ok, id, trace} <-
           Artifact.decode_original_envelope(bytes, "failure_trace", "ackcident"),
         :ok <- Store.put(store, id, "trace", %{"trace" => trace, "report" => report}) do
      {:ok, %{"source_id" => id}}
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
