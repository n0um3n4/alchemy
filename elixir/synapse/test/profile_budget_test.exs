defmodule Alchemy.Synapse.ProfileBudgetTest do
  use ExUnit.Case, async: true

  alias Alchemy.Synapse.{Budget, Profile}

  @request %{role: :count, context: 64}

  test "only an approved fitting model reserves memory" do
    options = Profile.budget()
    model = Profile.model()
    bytes = model.weights + model.runtime + model.cache_per_token * 64 + model.margin

    for headroom <- [0, bytes - 1] do
      {:ok, budget} = Budget.start_link(%{options | headroom: headroom})
      assert {:wait, :memory_or_model} = Budget.reserve(budget, @request)
      assert [] = Budget.snapshot(budget)
      GenServer.stop(budget)
    end

    {:ok, budget} = Budget.start_link(%{options | capacity: bytes})
    assert {:wait, :memory_or_model} = Budget.reserve(budget, %{role: :join, context: 64})
    assert {:wait, :memory_or_model} = Budget.reserve(budget, %{role: :count, context: 257})
    assert {:ok, digest} = Budget.reserve(budget, @request)
    assert digest == model.digest
    assert [%{digest: ^digest, bytes: ^bytes}] = Budget.snapshot(budget)
    GenServer.stop(budget)
  end

  test "100 contenders for one slot launch exactly one model and release its reservation" do
    options = %{Profile.budget() | slots: 1}
    budget = start_supervised!({Budget, options})
    caller = self()

    tasks =
      for _ <- 1..100 do
        Task.async(fn ->
          send(caller, {:ready, self()})

          receive do
            :go ->
              case Budget.reserve(budget, @request) do
                {:ok, model} ->
                  send(caller, {:launched, self(), model})
                  receive do: (:exit -> :ok)

                {:wait, :slots} ->
                  send(caller, :waiting)
              end
          end
        end)
      end

    for _ <- tasks, do: assert_receive({:ready, _}, 5_000)
    Enum.each(tasks, &send(&1.pid, :go))
    for _ <- 1..99, do: assert_receive(:waiting, 5_000)
    assert_receive {:launched, winner, model}, 5_000
    refute_receive {:launched, _, _}, 0
    assert [%{digest: ^model, bytes: 8_704}] = Budget.snapshot(budget)
    send(winner, :exit)
    Task.await_many(tasks, 5_000)
    assert wait_until_released(budget)
  end

  test "cyclic, deep and ungranted delegations fail before dispatch" do
    node = fn needs -> %{role: :count, needs: needs, tool: nil} end
    assert {:error, :cycle} = Profile.validate([node.([1]), node.([0])], MapSet.new())
    deep = [node.([]) | for(parent <- 0..3, do: node.([parent]))]
    assert {:error, :depth_limit} = Profile.validate(deep, MapSet.new())
    unauthorized = %{node.([]) | tool: "blackbox_investigate"}
    assert {:error, :unauthorized_tool} = Profile.validate([unauthorized], MapSet.new())
  end

  def wait_until_released(budget, remaining \\ 100)

  def wait_until_released(_, 0), do: false

  def wait_until_released(budget, remaining) do
    if Budget.snapshot(budget) == [] do
      true
    else
      receive after: (1 -> wait_until_released(budget, remaining - 1))
    end
  end
end
