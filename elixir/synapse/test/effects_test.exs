defmodule Alchemy.Synapse.EffectsTest do
  use ExUnit.Case, async: false

  alias Alchemy.Synapse.{Budget, Effects, Ledger, Profile, Submissions, Worker}

  @scope {"effect_lab", "actor"}
  @input "inventory_baseline"

  setup do
    conn =
      start_supervised!(
        {Postgrex,
         socket_dir: System.fetch_env!("ALCHEMY_SYN_TEST_SOCKET"),
         username: "alchemy_test_admin",
         database: "postgres",
         pool_size: 6},
        id: :effect_db
      )

    tasks = start_supervised!({Task.Supervisor, max_children: 5})
    budget = start_supervised!({Budget, Profile.budget()})
    %{conn: conn, tasks: tasks, budget: budget, model: &Profile.infer/3}
  end

  for policy <- [:deduplicated, :unprotected], boundary <- [:before, :after] do
    @tag :effects
    test "#{policy} timeout #{boundary} destination commit", context do
      check(context, unquote(policy), unquote(boundary))
    end
  end

  defp check(context, policy, boundary) do
    conn = context.conn
    profile = "inventory_#{policy}"
    args = %{"profile" => profile, "request_key" => "#{policy}_#{boundary}", "input_id" => @input}
    authorized = fn scope, input -> scope == @scope and input == @input end

    assert {:error, :unknown_profile} =
             Submissions.submit(conn, @scope, args, Profile.versions(), authorized)

    assert {:ok, %{run_id: id}} =
             Submissions.submit(conn, @scope, args, Profile.versions(true), authorized)

    assert :empty = Ledger.claim(conn, @scope, [@input])

    assert {:ok, %{id: ^id} = claim} =
             Ledger.claim(conn, @scope, [@input], Ledger.worker_id(), [profile])

    caller = self()

    destination = fn db, intent, input ->
      send(caller, {:delivery, intent.key, intent.attempt})

      case {intent.attempt, boundary} do
        {1, :before} ->
          {:error, :deadline}

        {1, :after} ->
          {:ok, _} = Effects.deliver(db, intent, input)
          {:error, :deadline}

        _ ->
          Effects.deliver(db, intent, input)
      end
    end

    result = Worker.run(claim, Map.put(context, :destination, destination))

    {state, attempts, effects} =
      case policy do
        :deduplicated ->
          assert result == :ok
          {"succeeded", 2, 1}

        :unprotected ->
          assert result == {:error, :child_incomplete}
          assert :ok = Ledger.failed(conn, claim)
          {"needs_review", 1, if(boundary == :after, do: 1, else: 0)}
      end

    assert_receive {:delivery, key, 1}
    if attempts == 2, do: assert_receive({:delivery, ^key, 2})
    refute_received {:delivery, _, _}
    assert {:ok, %{state: ^state, steps: steps}} = Ledger.status(conn, @scope, id, -1, authorized)
    assert Enum.find(steps, &(&1.step_id == "step_1")).attempt_count == attempts

    assert Postgrex.query!(
             conn,
             "SELECT count(*) FROM synapse_synthetic_effects WHERE operation_key = $1",
             [key]
           ).rows == [[effects]]

    resolved = state == "succeeded"

    assert Postgrex.query!(conn, "SELECT resolved FROM synapse_dispatches WHERE run_id = $1", [id]).rows ==
             [[resolved]]

    IO.puts(
      "SYN-2.2 " <>
        JSON.encode!(%{
          policy: policy,
          boundary: boundary,
          state: state,
          attempts: attempts,
          effects: effects
        })
    )
  end
end
