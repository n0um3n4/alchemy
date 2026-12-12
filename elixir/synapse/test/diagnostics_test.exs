defmodule Alchemy.Synapse.DiagnosticsTest do
  use ExUnit.Case, async: false
  import ExUnit.CaptureLog

  alias Alchemy.Synapse.{Budget, Ledger, Profile, Runtime, Submissions}

  @scope {"diagnostics_lab", "actor"}
  @input "inventory_baseline"
  @sentinel "ALCHEMY_SYN_DIAGNOSTIC_DUMMY_203"

  setup do
    conn =
      start_supervised!(
        {Postgrex,
         socket_dir: System.fetch_env!("ALCHEMY_SYN_TEST_SOCKET"),
         username: "alchemy_test_admin",
         database: "postgres",
         pool_size: 4}
      )

    tasks = start_supervised!({Task.Supervisor, max_children: 5})
    budget = start_supervised!({Budget, %{Profile.budget() | capacity: 8_704}})
    %{conn: conn, tasks: tasks, budget: budget, scope: @scope, inputs: [@input]}
  end

  test "a worker records memory pressure before launch and suppresses model content", ctx do
    parent = self()

    holder =
      Task.async(fn ->
        assert {:ok, _} = Budget.reserve(ctx.budget, %{role: :count, context: 64})
        send(parent, :reserved)
        receive do: (:release -> :ok)
      end)

    assert_receive :reserved, 1_000

    model = fn digest, role, input ->
      {:ok, value} = Profile.infer(digest, role, input)
      {:ok, Map.put(value, :untrusted_model_text, @sentinel)}
    end

    id = submit(ctx.conn, "budget_pressure")
    start_supervised!({Runtime, Map.put(ctx, :model, model)})

    waiting =
      wait_for(ctx.conn, id, fn report ->
        report.event_counts["budget_wait"] == 2
      end)

    assert waiting.state == "running"
    assert waiting.event_counts["dispatched"] == 1

    assert Enum.map(Enum.filter(waiting.events, &(&1.kind == "budget_wait")), & &1.wait_reason) ==
             ["memory_or_model", "memory_or_model"]

    send(holder.pid, :release)
    assert :ok = Task.await(holder)
    finished = wait_for(ctx.conn, id, &(&1.state == "succeeded"))
    assert finished.event_counts["budget_wait"] == 2
    assert finished.event_counts["dispatched"] == 4

    assert %{queue_ms: delay, deadline_at: deadline} =
             Enum.find(finished.events, &(&1.kind == "claimed"))

    assert is_integer(delay) and delay >= 0

    digest = Profile.model().digest
    model_steps = Enum.filter(finished.events, &Map.has_key?(&1, :model_digest))
    assert Enum.sort(Enum.map(model_steps, & &1.step)) == [1, 2]

    for record <- model_steps do
      assert %{kind: "dispatched", attempt_no: 1, model_digest: ^digest, deadline_at: ^deadline} =
               record
    end

    expected = {:error, :unavailable_reference}

    assert Ledger.diagnostics(ctx.conn, {"diagnostics_lab", "other"}, id, &authorize/2) ==
             expected

    assert Ledger.diagnostics(ctx.conn, @scope, id, fn _, _ -> false end) == expected
    assert {:ok, result} = Ledger.result(ctx.conn, @scope, id, &authorize/2)
    refute String.contains?(JSON.encode!([finished, result, expected |> elem(1)]), @sentinel)
    IO.puts("SYN-2.3 " <> JSON.encode!(%{budget: finished, sentinel_matches: 0}))
  end

  test "a raised model error reaches the ledger without the exception text", ctx do
    id = submit(ctx.conn, "raised_error")
    model = fn _, _, _ -> raise @sentinel end

    {report, logs} =
      with_log(fn ->
        start_supervised!({Runtime, Map.put(ctx, :model, model)})
        wait_for(ctx.conn, id, &(&1.state == "failed"))
      end)

    assert report.event_counts["failed"] == 1
    refute String.contains?(logs <> JSON.encode!(report), @sentinel)
    refute report.truncated
  end

  defp submit(conn, key) do
    args = %{"request_key" => key, "profile" => "inventory_summary", "input_id" => @input}

    {:ok, %{run_id: id}} =
      Submissions.submit(conn, @scope, args, Profile.versions(), &authorize/2)

    id
  end

  defp authorize(scope, input), do: scope == @scope and input == @input

  defp wait_for(conn, id, condition, deadline \\ System.monotonic_time(:millisecond) + 3_000) do
    assert {:ok, value} = Ledger.diagnostics(conn, @scope, id, &authorize/2)

    if condition.(value) do
      value
    else
      assert System.monotonic_time(:millisecond) < deadline, inspect(value)
      Process.sleep(10)
      wait_for(conn, id, condition, deadline)
    end
  end
end
