defmodule Alchemy.Synapse.Ledger do
  @moduledoc false

  alias Alchemy.{AgentRun, Artifact}

  @live ~w(queued running)
  @diagnostic_events ~w(admitted claimed lease_reclaimed budget_wait retry_scheduled dispatched completed succeeded failed cancelled needs_review unavailable_reference unsupported_schema deadline)
  @event_limit 128
  @timeout 3_000
  @claim """
  SELECT run_id, input_id, profile, profile_revision, state FROM synapse_runs
  WHERE workspace_id = $1 AND actor_id = $2 AND input_id = ANY($3)
    AND profile = ANY($4)
    AND deadline_at > clock_timestamp()
    AND (state = 'queued' OR (state = 'running' AND
         COALESCE(lease_expires_at, '-infinity'::timestamptz) <= clock_timestamp()))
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

  def worker_id, do: :crypto.strong_rand_bytes(16) |> Base.encode16(case: :lower)

  def claim(
        conn,
        {workspace, actor},
        inputs,
        owner \\ worker_id(),
        profiles \\ ["inventory_summary"]
      ) do
    transaction(conn, fn tx ->
      case rows(tx, @claim, [workspace, actor, inputs, profiles]) do
        [[id, input, profile, revision, state]] ->
          with :ok <- recover_claim(tx, id, state) do
            [[generation, deadline]] =
              rows(
                tx,
                """
                UPDATE synapse_runs SET state = 'running', lease_owner = $2,
                  lease_generation = lease_generation + 1,
                  lease_expires_at = clock_timestamp() + interval '15 seconds'
                WHERE run_id = $1 RETURNING lease_generation, deadline_at
                """,
                [id, owner]
              )

            :ok = record_claim(tx, id, state, deadline)

            {:ok,
             %{
               id: id,
               input: input,
               profile: profile,
               revision: revision,
               owner: owner,
               generation: generation
             }}
          end

        [] ->
          :empty
      end
    end)
  end

  defp record_claim(tx, id, "queued", deadline) do
    statement = """
    SELECT GREATEST(0, floor(EXTRACT(EPOCH FROM clock_timestamp() - recorded_at) * 1000))::bigint
    FROM synapse_events WHERE run_id = $1 AND kind = 'admitted' ORDER BY sequence_no LIMIT 1
    """

    queue_ms =
      case rows(tx, statement, [id]) do
        [[elapsed]] -> elapsed
        [] -> nil
      end

    event(tx, id, "claimed", nil, %{queue_ms: queue_ms, deadline_at: deadline})
  end

  defp record_claim(_tx, _id, "running", _deadline), do: :ok

  defp recover_claim(_tx, _id, "queued"), do: :ok

  defp recover_claim(tx, id, "running") do
    attempts_used =
      rows(
        tx,
        """
        SELECT task_index FROM synapse_tasks WHERE run_id = $1
          AND state = 'running' AND attempt_count >= 3 LIMIT 1
        """,
        [id]
      )

    cond do
      ambiguous_effect?(tx, id) ->
        terminal(tx, id, "needs_review")
        :empty

      attempts_used == [] ->
        rows(
          tx,
          "UPDATE synapse_tasks SET state = 'ready' WHERE run_id = $1 AND state = 'running'",
          [id]
        )

        event(tx, id, "lease_reclaimed")

      true ->
        terminal(tx, id, "failed")
        :empty
    end
  end

  def intent(conn, %{id: id} = claim, step, policy)
      when policy in [:deduplicated, :unprotected] do
    key = :crypto.hash(:sha256, "#{id}/#{step}/0") |> Base.encode16(case: :lower)

    active(conn, claim, fn tx ->
      rows(
        tx,
        """
        INSERT INTO synapse_dispatches (run_id, task_index, operation_key, policy)
        SELECT $1, $2, $3, $4 FROM synapse_tasks
        WHERE run_id = $1 AND task_index = $2 AND state = 'running'
        ON CONFLICT DO NOTHING
        """,
        [id, step, key, Atom.to_string(policy)]
      )

      case rows(
             tx,
             """
             SELECT d.operation_key, t.attempt_count FROM synapse_dispatches d
             JOIN synapse_tasks t USING (run_id, task_index)
             WHERE d.run_id = $1 AND d.task_index = $2 AND d.policy = $3 AND NOT d.resolved
               AND t.state = 'running'
             """,
             [id, step, Atom.to_string(policy)]
           ) do
        [[^key, attempt]] -> {:ok, key, attempt}
        _ -> {:error, :inactive}
      end
    end)
  end

  def retry_effect(conn, %{id: id} = claim, step) do
    active(conn, claim, fn tx ->
      case rows(
             tx,
             """
             UPDATE synapse_tasks SET state = 'ready' WHERE run_id = $1 AND task_index = $2
              AND state = 'running' AND attempt_count < 3 RETURNING task_index
             """,
             [id, step]
           ) do
        [[^step]] -> event(tx, id, "retry_scheduled", step)
        _ -> {:error, :attempt_limit}
      end
    end)
  end

  def renew(conn, %{id: id, owner: owner, generation: generation}) do
    transaction(conn, fn tx ->
      case rows(
             tx,
             """
             UPDATE synapse_runs SET lease_expires_at = clock_timestamp() + interval '15 seconds'
             WHERE run_id = $1 AND lease_owner = $2 AND lease_generation = $3
               AND state = 'running' AND lease_expires_at > clock_timestamp() AND deadline_at > clock_timestamp()
             RETURNING run_id
             """,
             [id, owner, generation]
           ) do
        [[^id]] -> :ok
        [] -> {:error, :inactive}
      end
    end)
  end

  def release(conn, %{id: id, owner: owner, generation: generation}) do
    transaction(conn, fn tx ->
      rows(
        tx,
        """
        UPDATE synapse_runs SET lease_expires_at = clock_timestamp()
        WHERE run_id = $1 AND lease_owner = $2 AND lease_generation = $3 AND state = 'running'
        """,
        [id, owner, generation]
      )

      :ok
    end)
  end

  def step_state(conn, %{id: id} = claim, step) do
    active(conn, claim, fn tx ->
      case rows(tx, "SELECT state FROM synapse_tasks WHERE run_id = $1 AND task_index = $2", [
             id,
             step
           ]) do
        [[state]] -> {:ok, state}
        [] -> {:error, :unavailable_step}
      end
    end)
  end

  def budget_wait(conn, %{id: id} = claim, step, reason)
      when step in [1, 2] and reason in [:slots, :memory_or_model] do
    reason = Atom.to_string(reason)

    active(conn, claim, fn tx ->
      statement = """
      SELECT 1 FROM synapse_events WHERE run_id = $1 AND task_index = $2
        AND kind = 'budget_wait' AND wait_reason = $3 LIMIT 1
      """

      case rows(tx, statement, [id, step, reason]) do
        [] -> event(tx, id, "budget_wait", step, %{wait_reason: reason})
        [_] -> :ok
      end
    end)
  end

  def start_step(conn, %{id: id} = claim, step, model_digest \\ nil) do
    active(conn, claim, fn tx ->
      statement = """
      UPDATE synapse_tasks SET state = 'running', attempt_count = attempt_count + 1
      WHERE run_id = $1 AND task_index = $2 AND state = 'ready' AND attempt_count < 3
      RETURNING attempt_count, (SELECT deadline_at FROM synapse_runs WHERE run_id = $1)
      """

      case rows(tx, statement, [id, step]) do
        [[attempt, deadline]] ->
          event(tx, id, "dispatched", step, %{
            attempt_no: attempt,
            deadline_at: deadline,
            model_digest: model_digest
          })

        [] ->
          {:error, :unavailable_step}
      end
    end)
  end

  def expand(conn, %{id: id} = claim) do
    active(conn, claim, fn tx ->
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

  def complete_child(conn, %{id: id} = claim, step, output) when step in [1, 2] do
    active(conn, claim, fn tx ->
      with :ok <- finish_step(tx, id, step, JSON.encode!(output)) do
        rows(
          tx,
          "UPDATE synapse_dispatches SET resolved = true WHERE run_id = $1 AND task_index = $2",
          [id, step]
        )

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

  def publish(conn, %{id: id, input: input} = claim) do
    active(conn, claim, fn tx ->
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
        publish_result(tx, id, input, 3, "output_#{id}", result)
      else
        _ -> {:error, :invalid_output}
      end
    end)
  end

  def publish_investigation(
        conn,
        %{id: id, input: input} = claim,
        %{"report_id" => report} = result
      ) do
    active(conn, claim, &publish_result(&1, id, input, 0, report, result))
  end

  defp publish_result(tx, id, input, step, output, result) do
    artifact_id = "result_#{id}"

    artifact = %{
      "schema_version" => 1,
      "kind" => "agent_run",
      "producer" => "synapse",
      "artifact_id" => artifact_id,
      "run_id" => id,
      "input_ids" => [input, output],
      "payload" => %{"state" => "succeeded", "output_id" => output}
    }

    with :ok <- AgentRun.validate_envelope(JSON.encode!(artifact)),
         :ok <- finish_step(tx, id, step, nil) do
      statement = """
      UPDATE synapse_runs SET state = 'succeeded', artifact_id = $2, result = $3,
        lease_owner = NULL, lease_expires_at = NULL WHERE run_id = $1
      """

      rows(tx, statement, [id, artifact_id, JSON.encode!(%{artifact: artifact, result: result})])
      event(tx, id, "succeeded")
    end
  end

  def status(conn, scope, run_id, cursor, authorize) do
    owned(conn, scope, run_id, authorize, fn tx, [state, artifact] ->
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
      tx, ["succeeded", _] ->
        [[body]] = rows(tx, "SELECT result FROM synapse_runs WHERE run_id = $1", [run_id])
        JSON.decode(body)

      _tx, _ ->
        {:error, :unavailable_reference}
    end)
  end

  def diagnostics(conn, scope, run_id, authorize) do
    owned(conn, scope, run_id, authorize, fn tx, [state, _] ->
      statement = """
      SELECT sequence_no, kind, task_index, recorded_at, queue_ms, wait_reason,
        model_digest, attempt_no, deadline_at
      FROM synapse_events WHERE run_id = $1 AND kind = ANY($2)
      ORDER BY sequence_no LIMIT $3
      """

      records = rows(tx, statement, [run_id, @diagnostic_events, @event_limit + 1])

      events =
        for [sequence, kind, step, time, queue, wait, model, attempt, deadline] <-
              Enum.take(records, @event_limit) do
          %{
            sequence: sequence,
            kind: kind,
            step: step,
            recorded_at: DateTime.to_iso8601(time),
            queue_ms: queue,
            wait_reason: wait,
            model_digest: model,
            attempt_no: attempt,
            deadline_at: deadline && DateTime.to_iso8601(deadline)
          }
          |> Map.reject(fn {_key, value} -> is_nil(value) end)
        end

      {:ok,
       %{
         run_id: run_id,
         state: state,
         events: events,
         truncated: length(records) > @event_limit,
         event_counts: Enum.frequencies_by(events, & &1.kind)
       }}
    end)
  end

  def cancel(conn, scope, run_id, authorize) do
    owned(conn, scope, run_id, authorize, fn tx, [state, _] ->
      if state in @live do
        final = decision(tx, run_id, "cancelled")
        :ok = terminal(tx, run_id, final)
        {:ok, %{run_id: run_id, state: final, accepted: true}}
      else
        {:ok, %{run_id: run_id, state: state, accepted: false}}
      end
    end)
  end

  def failed(conn, %{id: id} = claim, reason \\ nil) do
    active(conn, claim, fn tx ->
      if reason in [:unavailable_reference, :unsupported_schema, :deadline] do
        event(tx, id, Atom.to_string(reason))
      end

      terminal(tx, id, decision(tx, id, "failed"))
    end)
  end

  def expire(conn, {workspace, actor}) do
    transaction(conn, fn tx ->
      statement = """
      SELECT run_id FROM synapse_runs WHERE workspace_id = $1 AND actor_id = $2
        AND state IN ('queued', 'running') AND deadline_at <= clock_timestamp()
      ORDER BY deadline_at LIMIT 4 FOR UPDATE SKIP LOCKED
      """

      for [id] <- rows(tx, statement, [workspace, actor]) do
        event(tx, id, "deadline")
        terminal(tx, id, decision(tx, id, "failed"))
      end

      :ok
    end)
  end

  def transaction(conn, action) do
    case Postgrex.transaction(conn, action, timeout: @timeout) do
      {:ok, result} -> result
      {:error, :inactive} -> {:error, :inactive}
      {:error, _} -> {:error, :storage_unavailable}
    end
  rescue
    DBConnection.ConnectionError -> {:error, :storage_unavailable}
  end

  def rows(tx, statement, values) do
    case Postgrex.query(tx, statement, values, timeout: @timeout) do
      {:ok, result} -> result.rows
      {:error, _} -> Postgrex.rollback(tx, :query_failed)
    end
  end

  defp active(conn, %{id: id, owner: owner, generation: generation}, action) do
    transaction(conn, fn tx ->
      statement = """
      SELECT LEAST(lease_expires_at, deadline_at) FROM synapse_runs WHERE run_id = $1
        AND lease_owner = $2 AND lease_generation = $3 AND state = 'running'
        AND lease_expires_at > clock_timestamp() AND deadline_at > clock_timestamp() FOR UPDATE
      """

      case rows(tx, statement, [id, owner, generation]) do
        [[expiry]] ->
          result = action.(tx)

          case rows(tx, "SELECT $1::timestamptz > clock_timestamp()", [expiry]) do
            [[true]] -> result
            _ -> Postgrex.rollback(tx, :inactive)
          end

        [] ->
          {:error, :inactive}
      end
    end)
  end

  defp owned(conn, {workspace, actor} = scope, id, authorize, action) do
    if Artifact.valid_id?(id) do
      transaction(conn, fn tx ->
        statement = """
        SELECT input_id, state, artifact_id FROM synapse_runs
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

  defp ambiguous_effect?(tx, id) do
    [[ambiguous]] =
      rows(
        tx,
        """
        SELECT EXISTS (SELECT 1 FROM synapse_dispatches WHERE run_id = $1
          AND policy = 'unprotected' AND NOT resolved)
        """,
        [id]
      )

    ambiguous
  end

  defp decision(tx, id, normal),
    do: if(ambiguous_effect?(tx, id), do: "needs_review", else: normal)

  defp terminal(tx, id, state) do
    rows(
      tx,
      """
      UPDATE synapse_runs SET state = $2, lease_owner = NULL, lease_expires_at = NULL WHERE run_id = $1
      """,
      [id, state]
    )

    rows(
      tx,
      "UPDATE synapse_tasks SET state = 'cancelled' WHERE run_id = $1 AND state <> 'succeeded'",
      [id]
    )

    event(tx, id, state)
  end

  defp event(tx, id, kind, step \\ nil, details \\ %{}) do
    statement = """
    INSERT INTO synapse_events
      (run_id, sequence_no, kind, task_index, queue_ms, wait_reason, model_digest, attempt_no, deadline_at)
    SELECT $1, COALESCE(max(sequence_no), 0) + 1, $2, $3, $4, $5, $6, $7, $8
    FROM synapse_events WHERE run_id = $1
    """

    rows(tx, statement, [
      id,
      kind,
      step,
      details[:queue_ms],
      details[:wait_reason],
      details[:model_digest],
      details[:attempt_no],
      details[:deadline_at]
    ])

    :ok
  end
end
