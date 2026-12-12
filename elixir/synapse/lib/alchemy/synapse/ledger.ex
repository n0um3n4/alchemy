defmodule Alchemy.Synapse.Ledger do
  @moduledoc false

  alias Alchemy.{AgentRun, Artifact}

  @live ~w(queued running)
  @timeout 3_000
  @claim """
  SELECT run_id, input_id, profile, profile_revision FROM synapse_runs
  WHERE workspace_id = $1 AND actor_id = $2 AND input_id = ANY($3)
    AND state = 'queued' AND deadline_at > clock_timestamp()
  ORDER BY deadline_at, run_id LIMIT 1 FOR UPDATE SKIP LOCKED
  """

  def connect(socket) do
    Postgrex.start_link(
      socket_dir: socket,
      port: 5432,
      username: "synapse_worker",
      database: "postgres",
      pool_size: 4,
      parameters: [statement_timeout: "2000", lock_timeout: "1000"],
      timeout: @timeout
    )
  end

  def claim(conn, {workspace, actor}, inputs) do
    transaction(conn, fn tx ->
      case rows(tx, @claim, [workspace, actor, inputs]) do
        [[id, input, profile, revision]] ->
          rows(tx, "UPDATE synapse_runs SET state = 'running' WHERE run_id = $1", [id])
          {:ok, %{id: id, input: input, profile: profile, revision: revision}}

        [] ->
          :empty
      end
    end)
  end

  def start_step(conn, id, step) do
    active(conn, id, fn tx ->
      statement = """
      UPDATE synapse_tasks SET state = 'running', attempt_count = attempt_count + 1
      WHERE run_id = $1 AND task_index = $2 AND state = 'ready'
      RETURNING task_index
      """

      case rows(tx, statement, [id, step]) do
        [[^step]] -> event(tx, id, "dispatched", step)
        [] -> {:error, :unavailable_step}
      end
    end)
  end

  def expand(conn, id) do
    active(conn, id, fn tx ->
      with :ok <- finish_step(tx, id, 0, nil) do
        statement = """
        INSERT INTO synapse_tasks (run_id, task_index, state)
        VALUES ($1, 1, 'ready'), ($1, 2, 'ready'), ($1, 3, 'blocked')
        """

        rows(tx, statement, [id])
        :ok
      end
    end)
  end

  def complete_child(conn, id, step, output) when step in [1, 2] do
    active(conn, id, fn tx ->
      with :ok <- finish_step(tx, id, step, JSON.encode!(output)) do
        statement = """
        UPDATE synapse_tasks SET state = 'ready'
        WHERE run_id = $1 AND task_index = 3 AND state = 'blocked'
          AND NOT EXISTS (SELECT 1 FROM synapse_tasks WHERE run_id = $1
                          AND task_index IN (1, 2) AND state <> 'succeeded')
        """

        rows(tx, statement, [id])
        :ok
      end
    end)
  end

  def publish(conn, %{id: id, input: input}) do
    active(conn, id, fn tx ->
      statement = """
      SELECT output FROM synapse_tasks WHERE run_id = $1 AND task_index IN (1, 2)
        AND state = 'succeeded' ORDER BY task_index
      """

      with [[first], [second]] <- rows(tx, statement, [id]),
           {:ok, %{"role" => "count", "value" => count}} when is_integer(count) <-
             JSON.decode(first),
           {:ok, %{"role" => "discrepancy", "value" => delta}} when is_integer(delta) <-
             JSON.decode(second) do
        result = [%{role: "count", value: count}, %{role: "discrepancy", value: delta}]
        {artifact_id, artifact} = artifact(id, input)

        with :ok <- AgentRun.validate_envelope(JSON.encode!(artifact)),
             :ok <- finish_step(tx, id, 3, nil) do
          statement = """
          UPDATE synapse_runs SET state = 'succeeded', artifact_id = $2, result = $3 WHERE run_id = $1
          """

          rows(tx, statement, [
            id,
            artifact_id,
            JSON.encode!(%{artifact: artifact, result: result})
          ])

          event(tx, id, "succeeded")
        end
      else
        _ -> {:error, :invalid_output}
      end
    end)
  end

  def status(conn, scope, run_id, cursor, authorize) do
    owned(conn, scope, run_id, authorize, fn tx, [state, artifact, _result] ->
      statement = """
      SELECT task_index, state, attempt_count FROM synapse_tasks WHERE run_id = $1 ORDER BY task_index
      """

      steps = rows(tx, statement, [run_id])
      attempts = Enum.reduce(steps, 0, fn [_, _, attempts], total -> total + attempts end)

      visible =
        for [index, status, count] <- steps,
            index > cursor,
            do: %{step_id: "step_#{index}", state: status, attempt_count: count}

      value = %{run_id: run_id, state: state, attempt_count: attempts, steps: visible}
      {:ok, if(artifact, do: Map.put(value, :artifact_id, artifact), else: value)}
    end)
  end

  def result(conn, scope, run_id, authorize) do
    owned(conn, scope, run_id, authorize, fn
      _tx, ["succeeded", _, body] -> JSON.decode(body)
      _tx, _ -> {:error, :unavailable_reference}
    end)
  end

  def cancel(conn, scope, run_id, authorize) do
    owned(conn, scope, run_id, authorize, fn tx, [state, _, _] ->
      if state in @live do
        :ok = terminal(tx, run_id, "cancelled")
        {:ok, %{run_id: run_id, state: "cancelled", accepted: true}}
      else
        {:ok, %{run_id: run_id, state: state, accepted: false}}
      end
    end)
  end

  def failed(conn, id) do
    transaction(conn, fn tx ->
      case rows(tx, "SELECT state FROM synapse_runs WHERE run_id = $1 FOR UPDATE", [id]) do
        [[state]] when state in @live -> terminal(tx, id, "failed")
        _ -> :ok
      end
    end)
  end

  def expire(conn, {workspace, actor}) do
    transaction(conn, fn tx ->
      statement = """
      SELECT run_id FROM synapse_runs WHERE workspace_id = $1 AND actor_id = $2
        AND state IN ('queued', 'running') AND deadline_at <= clock_timestamp()
      ORDER BY deadline_at LIMIT 4 FOR UPDATE SKIP LOCKED
      """

      for [id] <- rows(tx, statement, [workspace, actor]), do: terminal(tx, id, "failed")
      :ok
    end)
  end

  def transaction(conn, action) do
    case Postgrex.transaction(conn, action, timeout: @timeout) do
      {:ok, result} -> result
      {:error, _} -> {:error, :storage_unavailable}
    end
  end

  def rows(tx, statement, values) do
    case Postgrex.query(tx, statement, values, timeout: @timeout) do
      {:ok, result} -> result.rows
      {:error, _} -> Postgrex.rollback(tx, :query_failed)
    end
  end

  defp active(conn, id, action) do
    transaction(conn, fn tx ->
      statement = """
      SELECT run_id FROM synapse_runs WHERE run_id = $1
        AND state = 'running' AND deadline_at > clock_timestamp() FOR UPDATE
      """

      case rows(tx, statement, [id]) do
        [[^id]] -> action.(tx)
        [] -> {:error, :inactive}
      end
    end)
  end

  defp owned(conn, {workspace, actor} = scope, id, authorize, action) do
    if Artifact.valid_id?(id) do
      transaction(conn, fn tx ->
        statement = """
        SELECT input_id, state, artifact_id, result FROM synapse_runs
        WHERE run_id = $1 AND workspace_id = $2 AND actor_id = $3 FOR UPDATE
        """

        case rows(tx, statement, [id, workspace, actor]) do
          [[input | run]] ->
            if authorize.(scope, input),
              do: action.(tx, run),
              else: {:error, :unavailable_reference}

          [] ->
            {:error, :unavailable_reference}
        end
      end)
    else
      {:error, :unavailable_reference}
    end
  end

  defp finish_step(tx, id, step, output) do
    statement = """
    UPDATE synapse_tasks SET state = 'succeeded', output = $3
    WHERE run_id = $1 AND task_index = $2 AND state = 'running' RETURNING task_index
    """

    case rows(tx, statement, [id, step, output]) do
      [[^step]] -> event(tx, id, "completed", step)
      [] -> {:error, :unavailable_step}
    end
  end

  defp terminal(tx, id, state) do
    rows(tx, "UPDATE synapse_runs SET state = $2 WHERE run_id = $1", [id, state])

    rows(
      tx,
      "UPDATE synapse_tasks SET state = 'cancelled' WHERE run_id = $1 AND state <> 'succeeded'",
      [id]
    )

    event(tx, id, state)
  end

  defp event(tx, id, kind, step \\ nil) do
    statement = """
    INSERT INTO synapse_events (run_id, sequence_no, kind, task_index)
    SELECT $1, COALESCE(max(sequence_no), 0) + 1, $2, $3 FROM synapse_events WHERE run_id = $1
    """

    rows(tx, statement, [id, kind, step])
    :ok
  end

  defp artifact(id, input) do
    artifact_id = "result_#{id}"
    output = "output_#{id}"

    {artifact_id,
     %{
       "schema_version" => 1,
       "kind" => "agent_run",
       "producer" => "synapse",
       "artifact_id" => artifact_id,
       "run_id" => id,
       "input_ids" => [input, output],
       "payload" => %{"state" => "succeeded", "output_id" => output}
     }}
  end
end
