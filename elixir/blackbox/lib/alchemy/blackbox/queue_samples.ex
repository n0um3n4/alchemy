defmodule Alchemy.Blackbox.QueueSamples do
  @moduledoc false
  alias Alchemy.Artifact

  @revision "queue_samples_v1"
  @intervals 5
  @max_count 1_000_000_000
  @fields ~w(queue minute seq depth attempts retries)

  def seal(bytes) do
    with {:ok, %{"schema_version" => 1, "samples" => samples}} <- Artifact.decode(bytes),
         true <- is_list(samples) and length(samples) in 1..128,
         true <- Enum.all?(samples, &valid_sample?/1),
         true <- length(Enum.uniq_by(samples, & &1["seq"])) == length(samples),
         true <- length(Enum.uniq_by(samples, &{&1["queue"], &1["minute"]})) == length(samples) do
      {:ok,
       %{
         "normalizer" => @revision,
         "source_sha256" => :crypto.hash(:sha256, bytes) |> Base.encode16(case: :lower),
         "samples" => Enum.map(Enum.sort_by(samples, & &1["seq"]), &Map.take(&1, @fields))
       }}
    else
      _ -> {:error, :invalid_input}
    end
  end

  def compare(source, source_id, queue, finish)
      when is_integer(finish) and finish >= @intervals and finish <= @max_count do
    if Artifact.valid_id?(queue) do
      first = finish - @intervals

      samples =
        source["samples"]
        |> Enum.filter(&(&1["queue"] == queue and &1["minute"] in first..finish))
        |> Enum.sort_by(& &1["minute"])

      result = %{
        "rule_revision" => @revision,
        "source_sha256" => source["source_sha256"],
        "queue" => queue,
        "first_minute" => first,
        "last_minute" => finish,
        "evidence" => Enum.map(samples, &%{"source_id" => source_id, "seq" => &1["seq"]})
      }

      case Enum.to_list(first..finish) -- Enum.map(samples, & &1["minute"]) do
        [] ->
          {:ok, classify(samples, result)}

        missing ->
          {:ok, Map.put(gap(result, "missing_samples"), "missing_minutes", missing)}
      end
    else
      {:error, :invalid_input}
    end
  end

  def compare(_, _, _, _), do: {:error, :invalid_input}

  defp classify(samples, result) do
    pairs = Enum.zip(samples, tl(samples))

    deltas =
      Enum.map(pairs, fn {prior, next} ->
        {next["depth"] - prior["depth"], next["attempts"] - prior["attempts"],
         next["retries"] - prior["retries"]}
      end)

    depth = Enum.sum(Enum.map(deltas, &elem(&1, 0)))
    result = Map.put(result, "depth_change", depth)

    cond do
      Enum.any?(deltas, fn {_, attempts, retries} -> attempts < 0 or retries < 0 end) ->
        gap(result, "counter_reset")

      Enum.any?(deltas, fn {_, attempts, retries} -> retries > attempts end) ->
        gap(result, "inconsistent_counters")

      true ->
        examined(result, deltas)
    end
  end

  defp examined(result, deltas) do
    attempts = Enum.sum(Enum.map(deltas, &elem(&1, 1)))
    retries = Enum.sum(Enum.map(deltas, &elem(&1, 2)))
    depth_rising = result["depth_change"] >= 50 and Enum.all?(deltas, &(elem(&1, 0) > 0))
    retry_burst = attempts >= 100 and retries * 5 > attempts
    evidence = result["evidence"]

    findings =
      [{depth_rising, "rising_backlog"}, {retry_burst, "retry_burst"}]
      |> Enum.flat_map(fn {confirmed, rule} ->
        if confirmed, do: [%{"rule" => rule, "evidence" => evidence}], else: []
      end)

    Map.merge(result, %{
      "status" => "observed",
      "attempts" => attempts,
      "retries" => retries,
      "retry_rate_basis_points" => if(attempts > 0, do: div(retries * 10_000, attempts)),
      "findings" => findings
    })
  end

  defp gap(result, reason),
    do: Map.merge(result, %{"status" => "gap", "reason" => reason, "findings" => []})

  defp valid_sample?(%{
         "queue" => queue,
         "minute" => minute,
         "seq" => seq,
         "depth" => depth,
         "attempts" => attempts,
         "retries" => retries
       }) do
    Artifact.valid_id?(queue) and count?(minute) and count?(seq) and seq > 0 and
      count?(depth) and count?(attempts) and count?(retries) and retries <= attempts
  end

  defp valid_sample?(_), do: false
  defp count?(value), do: is_integer(value) and value in 0..@max_count
end
