defmodule Alchemy.Synapse.WorkflowTest do
  use ExUnit.Case, async: false

  alias Alchemy.AgentRun
  alias Alchemy.Synapse.{Budget, Ledger, Profile, ProfileBudgetTest, Runtime, Submissions, Worker}

  @scope {"workflow_lab", "actor"}
  @input "inventory_baseline"

  setup do
    conn =
      start_supervised!(
        {Postgrex,
         socket_dir: System.fetch_env!("ALCHEMY_SYN_TEST_SOCKET"),
         username: "alchemy_test_admin",
         database: "postgres",
         pool_size: 8},
        id: :db
      )

    Postgrex.query!(
      conn,
      "TRUNCATE synapse_dispatches, synapse_events, synapse_tasks, synapse_runs",
      []
    )

    tasks = start_supervised!({Task.Supervisor, max_children: 5})
    budget = start_supervised!({Budget, Profile.budget()})
    caller = self()

    model = fn digest, role, input ->
      send(caller, {:model_ready, role, self()})
      receive do: (:complete -> Profile.infer(digest, role, input))
    end

    %{conn: conn, tasks: tasks, budget: budget, model: model, scope: @scope, inputs: [@input]}
  end

  test "reverse completion produces one ordered, typed join", ctx do
    run = admit_and_claim(ctx.conn, "reverse")
    worker = Task.Supervisor.async_nolink(ctx.tasks, fn -> Worker.run(run, ctx) end)
    {left, right} = both_children()
    ref = Process.monitor(right)
    send(right, :complete)
    assert_receive {:DOWN, ^ref, :process, ^right, :normal}, 3_000
    assert Process.alive?(left)
    send(left, :complete)

    assert :ok = Task.await(worker, 5_000)
    assert finished_steps(ctx.conn, run.id, "completed") == [0, 2, 1, 3]
    assert Enum.count(finished_steps(ctx.conn, run.id, "dispatched"), &(&1 == 3)) == 1

    assert {:ok, %{"artifact" => artifact, "result" => result}} =
             Ledger.result(ctx.conn, @scope, run.id, &authorize/2)

    assert :ok = AgentRun.validate_envelope(JSON.encode!(artifact))

    assert result == [
             %{"role" => "count", "value" => 2},
             %{"role" => "discrepancy", "value" => 1}
           ]

    assert ProfileBudgetTest.wait_until_released(ctx.budget)
  end

  test "cancelling an active supervised run terminates both reserved children", ctx do
    runtime = start_supervised!({Runtime, ctx})
    id = admit(ctx.conn, "live_cancel")
    Runtime.wake(runtime)
    {left, right} = both_children()
    refs = Enum.map([left, right], &Process.monitor/1)
    assert length(Budget.snapshot(ctx.budget)) == 2

    assert {:ok, %{state: "cancelled", accepted: true}} =
             Ledger.cancel(ctx.conn, @scope, id, &authorize/2)

    Runtime.interrupt(runtime, id)
    for ref <- refs, do: assert_receive({:DOWN, ^ref, :process, _, _}, 5_000)
    assert ProfileBudgetTest.wait_until_released(ctx.budget)

    assert {:error, :inactive} =
             Ledger.start_step(ctx.conn, %{id: id, owner: "closed", generation: 1}, 3)

    assert terminal_events(ctx.conn, id) == ["cancelled"]
  end

  test "eight worker slots share one model budget and release every claim when drained", ctx do
    budget = start_supervised!({Budget, Profile.worker_budget(nil, 8)}, id: :host_budget)
    tasks = start_supervised!({Task.Supervisor, max_children: 33}, id: :host_tasks)
    ctx = %{ctx | budget: budget, tasks: tasks}
    runs = for index <- 1..9, do: admit(ctx.conn, "slot_#{index}")
    assert {:ok, workers} = Runtime.start_workers(ctx, 8)

    try do
      for _ <- 1..8, do: assert_receive({:model_ready, _, _}, 5_000)
      assert length(Budget.snapshot(budget)) == 8

      assert await_counts(ctx.conn, [["queued", 1], ["running", 8]])

      assert %{rows: [[1]]} =
               Postgrex.query!(
                 ctx.conn,
                 "SELECT count(DISTINCT lease_owner) FROM synapse_runs WHERE state = 'running'",
                 []
               )

      assert :ok = Runtime.drain_workers(workers)
      assert Task.Supervisor.children(tasks) == []
      assert ProfileBudgetTest.wait_until_released(budget)

      assert %{rows: [[8]]} =
               Postgrex.query!(
                 ctx.conn,
                 "SELECT count(*) FROM synapse_runs WHERE state = 'running' AND lease_expires_at <= clock_timestamp()",
                 []
               )
    after
      Supervisor.stop(workers)
    end

    assert {:ok, replacement} = Runtime.start_workers(%{ctx | model: &Profile.infer/3}, 8)

    try do
      assert await_counts(ctx.conn, [["succeeded", 9]])

      for id <- runs do
        assert terminal_events(ctx.conn, id) == ["succeeded"]
      end
    after
      Supervisor.stop(replacement)
    end
  end

  @tag timeout: 120_000
  test "500 generated cancellation and completion schedules each commit one terminal outcome",
       ctx do
    :rand.seed(:exsss, {115, 627, 953})

    outcomes =
      Enum.frequencies_by(0..499, fn seed ->
        run = admit_and_claim(ctx.conn, "schedule_#{seed}")
        caller = self()
        finish_together? = seed > 1 and rem(seed, 3) == 2

        worker =
          Task.Supervisor.async_nolink(ctx.tasks, fn ->
            Worker.run(run, ctx, fn conn, record ->
              if finish_together? do
                send(caller, {:join_ready, self()})
                receive do: (:publish -> :ok)
              end

              Ledger.publish(conn, record)
            end)
          end)

        {left, right} = both_children()
        cancel = fn -> Ledger.cancel(ctx.conn, @scope, run.id, &authorize/2) end
        release = fn pid -> send(pid, :complete) end

        cancellation =
          case seed do
            0 ->
              release.(left)
              release.(right)
              assert :ok = Task.await(worker, 5_000)
              cancel.()

            1 ->
              outcome = cancel.()
              release.(left)
              release.(right)
              outcome

            _ when finish_together? ->
              release.(left)
              release.(right)
              assert_receive {:join_ready, join}, 4_000

              [cancel_task] =
                for action <- Enum.shuffle([:cancel, :publish]),
                    result = act(action, cancel, fn :publish -> send(join, :publish) end),
                    result != nil,
                    do: result

              Task.await(cancel_task, 5_000)

            _ ->
              {early, pending} = [left, right] |> Enum.shuffle() |> Enum.split(rem(seed, 3))
              Enum.each(early, &complete_first/1)
              actions = Enum.shuffle([:cancel | pending])

              [cancel_task] =
                for action <- actions,
                    result = act(action, cancel, release),
                    result != nil,
                    do: result

              Task.await(cancel_task, 5_000)
          end

        if seed != 0, do: Task.await(worker, 5_000)
        assert {:ok, %{state: state, accepted: accepted}} = cancellation
        assert {state, accepted} in [{"cancelled", true}, {"succeeded", false}]
        assert terminal_events(ctx.conn, run.id) == [state]
        assert ProfileBudgetTest.wait_until_released(ctx.budget)
        assert {:error, :inactive} = Ledger.start_step(ctx.conn, run, 3)
        state
      end)

    assert Map.keys(outcomes) |> Enum.sort() == ["cancelled", "succeeded"]
    assert Enum.sum(Map.values(outcomes)) == 500

    late_dispatches = """
    SELECT count(*) FROM synapse_events AS d JOIN synapse_events AS c USING (run_id)
    WHERE c.kind = 'cancelled' AND d.kind = 'dispatched' AND d.sequence_no > c.sequence_no
    """

    assert %{rows: [[0]]} = Postgrex.query!(ctx.conn, late_dispatches, [])
    IO.puts("SYN-1.4 " <> JSON.encode!(%{schedules: 500, outcomes: outcomes, late_dispatches: 0}))
  end

  defp act(:cancel, cancel, _), do: Task.async(cancel)

  defp act(pid, _, release) do
    release.(pid)
    nil
  end

  defp complete_first(pid) do
    ref = Process.monitor(pid)
    send(pid, :complete)
    assert_receive {:DOWN, ^ref, :process, ^pid, :normal}, 4_000
  end

  defp both_children do
    assert_receive {:model_ready, :count, left}, 4_000
    assert_receive {:model_ready, :discrepancy, right}, 4_000
    {left, right}
  end

  test "a replaced lease cannot finish a step under the current generation", %{conn: conn} do
    original = admit_and_claim(conn, "lease_generation")
    assert :ok = Ledger.start_step(conn, original, 0)
    assert :ok = Ledger.expand(conn, original)
    assert :ok = Ledger.start_step(conn, original, 2)
    assert :ok = Ledger.complete_child(conn, original, 2, %{role: "discrepancy", value: 1})
    assert :ok = Ledger.start_step(conn, original, 1)

    Postgrex.query!(
      conn,
      "UPDATE synapse_runs SET lease_expires_at = clock_timestamp() - interval '1 second' WHERE run_id = $1",
      [original.id]
    )

    assert {:ok, current} = Ledger.claim(conn, @scope, [@input])
    assert current.id == original.id and current.generation == original.generation + 1
    assert :ok = Ledger.start_step(conn, current, 1)

    assert {:error, :inactive} =
             Ledger.complete_child(conn, original, 1, %{role: "count", value: 99})

    assert {:error, :inactive} = Ledger.renew(conn, original)
    assert :ok = Ledger.complete_child(conn, current, 1, %{role: "count", value: 2})
    assert :ok = Ledger.start_step(conn, current, 3)
    assert :ok = Ledger.publish(conn, current)
    assert terminal_events(conn, current.id) == ["succeeded"]
    assert finished_steps(conn, current.id, "completed") == [0, 2, 1, 3]

    assert {:ok, %{"result" => [%{"value" => 2}, %{"value" => 1}]}} =
             Ledger.result(conn, @scope, current.id, &authorize/2)
  end

  defp admit_and_claim(conn, key) do
    id = admit(conn, key)
    assert {:ok, %{id: ^id} = run} = Ledger.claim(conn, @scope, [@input])
    run
  end

  defp admit(conn, key) do
    args = %{"request_key" => key, "input_id" => @input, "profile" => "inventory_summary"}

    assert {:ok, %{run_id: id}} =
             Submissions.submit(conn, @scope, args, Profile.versions(), &authorize/2)

    id
  end

  defp authorize(scope, input), do: scope == @scope and input == @input

  defp await_counts(conn, expected, attempts \\ 200)
  defp await_counts(_conn, _expected, 0), do: false

  defp await_counts(conn, expected, attempts) do
    %{rows: rows} =
      Postgrex.query!(
        conn,
        "SELECT state, count(*) FROM synapse_runs GROUP BY state ORDER BY state",
        []
      )

    if rows == expected do
      true
    else
      Process.sleep(25)
      await_counts(conn, expected, attempts - 1)
    end
  end

  defp finished_steps(conn, id, kind) do
    statement =
      "SELECT task_index FROM synapse_events WHERE run_id = $1 AND kind = $2 ORDER BY sequence_no"

    Enum.map(Postgrex.query!(conn, statement, [id, kind]).rows, &hd/1)
  end

  defp terminal_events(conn, id) do
    statement =
      "SELECT kind FROM synapse_events WHERE run_id = $1 AND kind IN ('succeeded', 'failed', 'cancelled')"

    Enum.map(Postgrex.query!(conn, statement, [id]).rows, &hd/1)
  end
end
