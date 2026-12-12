defmodule Alchemy.Synapse.SubmissionsTest do
  use ExUnit.Case, async: false

  alias Alchemy.Synapse.Submissions

  @profiles %{"investigate_failure" => 1}
  @scope {"workspace_a", "actor_a"}
  @args %{
    "profile" => "investigate_failure",
    "input_id" => "art_source",
    "request_key" => "req_demo_1"
  }

  setup do
    opts = [
      socket_dir: System.fetch_env!("ALCHEMY_SYN_TEST_SOCKET"),
      username: "alchemy_test_admin",
      database: "postgres",
      pool_size: 8
    ]

    conn = start_supervised!({Postgrex, opts}, id: :db)

    Postgrex.query!(
      conn,
      "TRUNCATE synapse_dispatches, synapse_events, synapse_tasks, synapse_runs",
      []
    )

    %{conn: conn, opts: opts}
  end

  defp authorize(@scope, id), do: id in ["art_source", "art_source_fixed"]
  defp authorize(_, _), do: false

  test "concurrent duplicates commit one run, root task, and admission event", %{
    conn: conn,
    opts: opts
  } do
    results =
      1..24
      |> Task.async_stream(
        fn _ -> Submissions.submit(conn, @scope, @args, @profiles, &authorize/2) end,
        max_concurrency: 8
      )
      |> Enum.to_list()

    assert [{:ok, {:ok, %{run_id: run_id, state: "queued"}}}] = Enum.uniq(results)
    assert byte_size(run_id) == 32
    assert_counts(conn, 1)
    assert %{rows: [[1]]} = Postgrex.query!(conn, "SELECT profile_revision FROM synapse_runs", [])

    assert %{rows: [[0, "ready"]]} =
             Postgrex.query!(conn, "SELECT task_index, state FROM synapse_tasks", [])

    assert %{rows: [[1, "admitted"]]} =
             Postgrex.query!(conn, "SELECT sequence_no, kind FROM synapse_events", [])

    stop_supervised!(:db)
    conn = start_supervised!({Postgrex, opts}, id: :db)

    assert {:ok, %{run_id: ^run_id, state: "queued"}} =
             Submissions.submit(conn, @scope, @args, %{}, &authorize/2)

    assert {:ok, %{run_id: ^run_id, state: "queued"}} =
             Submissions.status(conn, @scope, run_id, &authorize/2)
  end

  test "rejects changed payloads, unknown profiles, and inaccessible references", %{conn: conn} do
    assert {:error, :unknown_profile} =
             Submissions.submit(conn, @scope, @args, %{}, &authorize/2)

    assert {:error, :unavailable_reference} =
             Submissions.submit(conn, @scope, @args, @profiles, fn _, _ -> false end)

    assert_counts(conn, 0)

    assert {:ok, %{run_id: run_id}} =
             Submissions.submit(conn, @scope, @args, @profiles, &authorize/2)

    changed = %{@args | "input_id" => "art_source_fixed"}

    assert {:error, :conflict} =
             Submissions.submit(conn, @scope, changed, @profiles, &authorize/2)

    assert {:error, :unavailable_reference} =
             Submissions.status(conn, {"workspace_b", "actor_a"}, run_id, fn _, _ -> true end)

    assert {:error, :unavailable_reference} =
             Submissions.status(conn, @scope, run_id, fn _, _ -> false end)

    assert_counts(conn, 1)
  end

  test "failure to record the initial event rolls back the run and root task", %{conn: conn} do
    Postgrex.query!(
      conn,
      """
      ALTER TABLE synapse_events ADD CONSTRAINT reject_admission CHECK (kind <> 'admitted')
      """,
      []
    )

    try do
      assert {:error, :storage_unavailable} =
               Submissions.submit(conn, @scope, @args, @profiles, &authorize/2)

      assert_counts(conn, 0)
    after
      Postgrex.query!(conn, "ALTER TABLE synapse_events DROP CONSTRAINT reject_admission", [])
    end

    assert {:ok, %{state: "queued"}} =
             Submissions.submit(conn, @scope, @args, @profiles, &authorize/2)

    assert_counts(conn, 1)
  end

  defp assert_counts(conn, expected) do
    statement = """
    SELECT (SELECT count(*) FROM synapse_runs),
           (SELECT count(*) FROM synapse_tasks),
           (SELECT count(*) FROM synapse_events)
    """

    assert %{rows: [[^expected, ^expected, ^expected]]} = Postgrex.query!(conn, statement, [])
  end
end
