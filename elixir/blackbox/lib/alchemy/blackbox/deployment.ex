defmodule Alchemy.Blackbox.Deployment do
  @moduledoc false
  alias Alchemy.Artifact

  @revision "deployment_v1"
  @window 10
  @max_count 1_000_000_000
  @max_minute 1_000_000_000
  @deployment_fields ~w(id service minute seq)
  @cohort_fields ~w(service operation from_minute to_minute requests errors sampling_ppm covered seq)

  def seal(bytes) do
    with {:ok, %{"schema_version" => 1, "deployments" => deployments, "cohorts" => cohorts}} <-
           Artifact.decode(bytes),
         true <- is_list(deployments) and length(deployments) in 1..32,
         true <- is_list(cohorts) and length(cohorts) in 1..128,
         true <- Enum.all?(deployments, &valid_deployment?/1),
         true <- Enum.all?(cohorts, &valid_cohort?/1),
         true <- unique?(deployments, & &1["id"]),
         true <- unique?(cohorts ++ deployments, & &1["seq"]) do
      {:ok,
       %{
         "normalizer" => @revision,
         "source_sha256" => :crypto.hash(:sha256, bytes) |> Base.encode16(case: :lower),
         "deployments" => sanitize(deployments, @deployment_fields),
         "cohorts" => sanitize(cohorts, @cohort_fields)
       }}
    else
      _ -> {:error, :invalid_input}
    end
  end

  def compare(
        %{"deployments" => deployments, "cohorts" => cohorts} = source,
        source_id,
        id,
        operation
      ) do
    with true <- Artifact.valid_id?(id) and Artifact.valid_id?(operation),
         %{"service" => service, "minute" => minute} = rollout <-
           Enum.find(deployments, &(&1["id"] == id)) do
      context = %{
        "rule_revision" => @revision,
        "source_sha256" => source["source_sha256"],
        "deployment_id" => id,
        "service" => service,
        "operation" => operation,
        "evidence" => refs(source_id, [rollout])
      }

      relevant = Enum.filter(cohorts, &(&1["service"] == service))

      overlapping =
        Enum.filter(deployments, fn other ->
          other["id"] != id and other["service"] == service and
            other["minute"] >= minute - @window and other["minute"] < minute + @window
        end)

      cond do
        overlapping != [] ->
          evidence = refs(source_id, [rollout | overlapping])
          abstain(Map.put(context, "evidence", evidence), "overlapping_deployment")

        relevant == [] ->
          abstain(context, "unrelated_deployment")

        true ->
          evaluate(context, source_id, relevant, rollout)
      end
    else
      _ -> {:error, :unavailable_reference}
    end
  end

  defp evaluate(context, source, cohorts, %{"minute" => minute} = rollout) do
    before = window(cohorts, minute - @window, minute)
    after_rollout = window(cohorts, minute, minute + @window)
    operation = context["operation"]

    with {:ok, left} <- by_operation(before),
         {:ok, right} <- by_operation(after_rollout),
         %{} = prior <- Map.get(left, operation),
         %{} = later <- Map.get(right, operation) do
      result =
        Map.merge(context, %{
          "before" => Map.take(prior, ["requests", "errors"]),
          "after" => Map.take(later, ["requests", "errors"]),
          "evidence" => refs(source, [rollout | before ++ after_rollout])
        })

      cond do
        Enum.any?(before ++ after_rollout, &(!&1["covered"])) ->
          abstain(result, "missing_coverage")

        Enum.any?(before ++ after_rollout, &(&1["sampling_ppm"] != prior["sampling_ppm"])) ->
          abstain(result, "incomparable_sampling")

        prior["requests"] < 100 or later["requests"] < 100 ->
          abstain(result, "low_volume")

        !same_mix?(left, right) ->
          abstain(result, "traffic_shift")

        true ->
          difference = later["errors"] * prior["requests"] - prior["errors"] * later["requests"]
          product = prior["requests"] * later["requests"]

          result =
            Map.put(result, "error_rate_change_basis_points", div(difference * 10_000, product))

          if difference * 100 >= product * 5 do
            {:ok,
             Map.merge(result, %{"status" => "correlated", "reason" => "error_rate_increased"})}
          else
            {:ok, Map.merge(result, %{"status" => "no_finding", "reason" => "below_threshold"})}
          end
      end
    else
      _ -> abstain(context, "missing_coverage")
    end
  end

  defp window(rows, start, finish) do
    Enum.filter(rows, &(&1["from_minute"] == start and &1["to_minute"] == finish))
  end

  defp by_operation(rows) do
    if unique?(rows, & &1["operation"]),
      do: {:ok, Map.new(rows, &{&1["operation"], &1})},
      else: :ambiguous
  end

  defp same_mix?(left, right) do
    left_total = Enum.sum(Enum.map(left, fn {_, row} -> row["requests"] end))
    right_total = Enum.sum(Enum.map(right, fn {_, row} -> row["requests"] end))

    map_size(left) == map_size(right) and
      Enum.all?(left, fn {operation, row} ->
        case Map.fetch(right, operation) do
          {:ok, other} -> row["requests"] * right_total == other["requests"] * left_total
          :error -> false
        end
      end)
  end

  defp abstain(context, reason),
    do: {:ok, Map.merge(context, %{"status" => "abstained", "reason" => reason})}

  defp refs(source, rows),
    do: Enum.map(Enum.sort_by(rows, & &1["seq"]), &%{"source_id" => source, "seq" => &1["seq"]})

  defp unique?(rows, key), do: length(Enum.uniq_by(rows, key)) == length(rows)
  defp sanitize(rows, keys), do: Enum.map(Enum.sort_by(rows, & &1["seq"]), &Map.take(&1, keys))

  defp valid_deployment?(%{"id" => id, "service" => service, "minute" => minute, "seq" => seq}) do
    Artifact.valid_id?(id) and Artifact.valid_id?(service) and
      integer?(minute, @window, @max_minute - @window) and integer?(seq, 1, @max_count)
  end

  defp valid_deployment?(_), do: false

  defp valid_cohort?(%{
         "service" => service,
         "operation" => operation,
         "from_minute" => start,
         "to_minute" => finish,
         "seq" => seq,
         "requests" => requests,
         "errors" => errors,
         "sampling_ppm" => sampling,
         "covered" => covered
       }) do
    Artifact.valid_id?(service) and Artifact.valid_id?(operation) and
      integer?(start, 0, @max_minute - @window) and finish === start + @window and
      integer?(seq, 1, @max_count) and integer?(requests, 0, @max_count) and
      integer?(errors, 0, requests) and integer?(sampling, 1, 1_000_000) and is_boolean(covered)
  end

  defp valid_cohort?(_), do: false
  defp integer?(value, min, max), do: is_integer(value) and value >= min and value <= max
end
