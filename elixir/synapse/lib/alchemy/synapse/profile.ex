defmodule Alchemy.Synapse.Profile do
  @moduledoc false

  alias Alchemy.Synapse.LocalModel

  @name "inventory_summary"
  @local "inventory_local_count"
  @scheduler_fixture "inventory_scheduler_fixture"
  @scheduler_input "inventory_scheduler_sample"
  @fixture_start ~s({"expected":1,"observed":2,"padding":")
  @fixture_end ~s("})
  @fixture_payload @fixture_start <>
                     :binary.copy(
                       "x",
                       2_048 - byte_size(@fixture_start) - byte_size(@fixture_end)
                     ) <>
                     @fixture_end
  @effect_profiles %{
    "inventory_deduplicated" => :deduplicated,
    "inventory_unprotected" => :unprotected
  }
  @revision 1
  @roles [:planner, :count, :discrepancy, :join]
  @depth 3
  @tasks 16
  @digest :crypto.hash(:sha256, "alchemy-inventory-model-double-v1")
          |> Base.encode16(case: :lower)

  def versions, do: %{@name => @revision}
  def versions(false), do: versions()

  def versions(true),
    do: Map.merge(versions(), Map.new(@effect_profiles, fn {name, _} -> {name, @revision} end))

  def versions(effects, nil), do: versions(effects)
  def versions(effects, _local), do: Map.put(versions(effects), @local, @revision)

  def scheduler_fixture, do: {%{@scheduler_fixture => @revision}, @scheduler_input}
  def scheduler_fixture?(@scheduler_fixture), do: true
  def scheduler_fixture?(_), do: false

  def model_requirement(@local, :count), do: %{role: :local_count, context: 256}
  def model_requirement(_, role), do: %{role: role, context: 64}

  def effect_policy(name), do: Map.get(@effect_profiles, name, :read_only)

  def inventory_input?(@scheduler_input), do: false
  def inventory_input?(id), do: match?({:ok, _}, input(id))

  def input("inventory_baseline"), do: {:ok, %{expected: 1, observed: 2}}
  def input("inventory_corrected"), do: {:ok, %{expected: 1, observed: 1}}
  def input(@scheduler_input), do: {:ok, %{payload: @fixture_payload}}
  def input(_), do: {:error, :unavailable_reference}

  def model do
    %{
      digest: @digest,
      roles: [:count, :discrepancy],
      context: 256,
      weights: 4_096,
      runtime: 2_048,
      cache_per_token: 8,
      margin: 2_048,
      latency_us: 100
    }
  end

  def budget do
    %{
      capacity: 35_000,
      headroom: 35_000,
      slots: 4,
      models: [model()],
      approved: MapSet.new([@digest])
    }
  end

  def budget(nil), do: budget()

  def budget(_) do
    base = budget()
    model = LocalModel.profile()

    %{
      base
      | capacity: base.capacity + model.weights + model.runtime,
        headroom: max(base.headroom, LocalModel.headroom()),
        models: [model | base.models],
        approved: MapSet.put(base.approved, model.digest)
    }
  end

  def worker_budget(nil, slots) when slots > 4 do
    base = budget()
    capacity = div(base.capacity * slots, base.slots)
    %{base | slots: slots, capacity: capacity, headroom: capacity}
  end

  def worker_budget(local, _slots), do: budget(local)

  def scheduler_budget(slots) do
    base = worker_budget(nil, slots)
    %{base | models: [%{model() | roles: @roles}]}
  end

  def scheduler_model(@digest, role, %{payload: payload})
      when role in @roles and byte_size(payload) == 2_048 do
    Process.sleep(100)

    with {:ok, %{"expected" => expected, "observed" => observed}} <- JSON.decode(payload) do
      case role do
        :planner -> {:ok, %{role: "planner", value: 2}}
        :join -> {:ok, %{role: "join", value: observed - expected}}
        role -> infer(@digest, role, %{expected: expected, observed: observed})
      end
    end
  end

  def scheduler_model(_, _, _), do: {:error, :unregistered_model}

  def infer(@digest, :count, input), do: {:ok, %{role: "count", value: input.observed}}

  def infer(@digest, :discrepancy, input),
    do: {:ok, %{role: "discrepancy", value: input.observed - input.expected}}

  def infer(_, _, _), do: {:error, :unregistered_model}

  def plan(name, @revision)
      when name in [@name, @local, @scheduler_fixture] or is_map_key(@effect_profiles, name) do
    nodes = [
      %{role: :planner, needs: [], tool: nil},
      %{role: :count, needs: [0], tool: nil},
      %{role: :discrepancy, needs: [0], tool: nil},
      %{role: :join, needs: [1, 2], tool: nil}
    ]

    with :ok <- validate(nodes, MapSet.new()), do: {:ok, nodes}
  end

  def plan(_, _), do: {:error, :invalid_profile}

  def validate(nodes, grants) when is_list(nodes) and length(nodes) in 1..@tasks do
    indexed = Enum.with_index(nodes, fn node, index -> {index, node} end)
    with :ok <- validate_nodes(indexed, length(nodes), grants), do: visit(indexed, %{})
  end

  def validate(_, _), do: {:error, :invalid_graph}

  defp validate_nodes([], _size, _grants), do: :ok

  defp validate_nodes([{_index, %{role: role, needs: needs, tool: tool}} | rest], size, grants)
       when role in @roles and is_list(needs) do
    cond do
      length(needs) > size or Enum.uniq(needs) != needs ->
        {:error, :invalid_graph}

      Enum.any?(needs, &(not is_integer(&1) or &1 < 0 or &1 >= size)) ->
        {:error, :invalid_graph}

      tool != nil and not MapSet.member?(grants, {role, tool}) ->
        {:error, :unauthorized_tool}

      true ->
        validate_nodes(rest, size, grants)
    end
  end

  defp validate_nodes(_, _, _), do: {:error, :invalid_graph}

  defp visit([], _depths), do: :ok

  defp visit(nodes, depths) do
    {ready, blocked} =
      Enum.split_with(nodes, fn {_, node} ->
        Enum.all?(node.needs, &Map.has_key?(depths, &1))
      end)

    case ready do
      [] ->
        {:error, :cycle}

      _ ->
        new_depths =
          Map.new(ready, fn {index, node} ->
            parents = Enum.map(node.needs, &Map.fetch!(depths, &1))
            {index, Enum.max(parents, fn -> -1 end) + 1}
          end)

        if Enum.any?(new_depths, fn {_, depth} -> depth > @depth end),
          do: {:error, :depth_limit},
          else: visit(blocked, Map.merge(depths, new_depths))
    end
  end
end
