defmodule Alchemy.Synapse.Submissions do
  @moduledoc """
  Durable SYN-1.1 submissions. The caller supplies a trusted scope, the
  installed profile revisions, and an input authorization check.
  """

  alias Alchemy.Synapse.{Admission, Ledger}

  @max_active 16
  @insert """
  WITH admitted AS (
    INSERT INTO synapse_runs
      (run_id, workspace_id, actor_id, request_key, profile, profile_revision, input_id)
    VALUES ($1, $2, $3, $4, $5, $6, $7)
    ON CONFLICT (workspace_id, actor_id, request_key) DO NOTHING
    RETURNING run_id, state
  ), root AS (
    INSERT INTO synapse_tasks (run_id, task_index, state)
    SELECT run_id, 0, 'ready' FROM admitted
  ), event AS (
    INSERT INTO synapse_events (run_id, sequence_no, kind)
    SELECT run_id, 1, 'admitted' FROM admitted
  )
  SELECT run_id, state FROM admitted
  """

  def submit(conn, scope, args, profiles, authorize_input) do
    with {:ok, request} <- Admission.parse(scope, args),
         :ok <- authorize(authorize_input, scope, request.input_id) do
      Ledger.transaction(conn, fn tx ->
        Ledger.rows(tx, "SET TRANSACTION ISOLATION LEVEL READ COMMITTED", [])
        {workspace, actor} = request.scope
        lock = "SELECT 1 FROM pg_advisory_xact_lock(hashtextextended($1, 0))"
        Ledger.rows(tx, lock, ["synapse:#{workspace}:#{actor}"])

        case find_request(tx, request) do
          nil -> insert_request(tx, request, profiles)
          prior -> replay(tx, request, prior, profiles)
        end
      end)
    end
  end

  def status(conn, {workspace, actor} = scope, run_id, authorize_input)
      when is_binary(workspace) and is_binary(actor) and is_binary(run_id) and
             byte_size(run_id) == 32 do
    case Base.decode16(run_id, case: :lower) do
      {:ok, _} -> read_status(conn, scope, run_id, authorize_input)
      :error -> {:error, :unavailable_reference}
    end
  end

  def status(_, _, _, _), do: {:error, :unavailable_reference}

  defp read_status(conn, {workspace, actor} = scope, run_id, authorize_input) do
    statement = """
    SELECT input_id, state FROM synapse_runs
    WHERE workspace_id = $1 AND actor_id = $2 AND run_id = $3
    """

    case Postgrex.query(conn, statement, [workspace, actor, run_id]) do
      {:ok, %{rows: [[input_id, state]]}} ->
        with :ok <- authorize(authorize_input, scope, input_id), do: response(run_id, state)

      {:ok, %{rows: []}} ->
        {:error, :unavailable_reference}

      {:error, _} ->
        {:error, :storage_unavailable}
    end
  end

  defp insert_request(tx, request, profiles) do
    with {:new, revision} <- Admission.decide(request, nil, profiles),
         {{workspace, actor}, key} <- Admission.lookup_key(request),
         :ok <- capacity(tx, workspace, actor) do
      run_id = :crypto.strong_rand_bytes(16) |> Base.encode16(case: :lower)
      params = [run_id, workspace, actor, key, request.profile, revision, request.input_id]

      case Ledger.rows(tx, @insert, params) do
        [[^run_id, state]] -> response(run_id, state)
        [] -> replay(tx, request, find_request(tx, request), profiles)
      end
    end
  end

  defp capacity(tx, workspace, actor) do
    statement = """
    SELECT count(*) FROM synapse_runs WHERE workspace_id = $1 AND actor_id = $2
      AND state IN ('queued', 'running')
    """

    [[count]] = Ledger.rows(tx, statement, [workspace, actor])
    if count < @max_active, do: :ok, else: {:error, :busy}
  end

  defp find_request(tx, request) do
    {{workspace, actor}, key} = Admission.lookup_key(request)

    statement = """
    SELECT run_id, profile, input_id, state FROM synapse_runs
    WHERE workspace_id = $1 AND actor_id = $2 AND request_key = $3
    """

    case Ledger.rows(tx, statement, [workspace, actor, key]) do
      [[run_id, profile, input_id, state]] ->
        stored = %{request | profile: profile, input_id: input_id}
        {{stored, run_id}, state}

      [] ->
        nil
    end
  end

  defp replay(tx, request, {prior, state}, profiles) do
    case Admission.decide(request, prior, profiles) do
      {:replay, run_id} -> response(run_id, state)
      {:error, :conflict} = error -> error
      _ -> Postgrex.rollback(tx, :invalid_prior_record)
    end
  end

  defp replay(tx, _, nil, _), do: Postgrex.rollback(tx, :missing_conflicting_record)

  defp authorize(check, scope, input_id) do
    if check.(scope, input_id) == true, do: :ok, else: {:error, :unavailable_reference}
  end

  defp response(run_id, state), do: {:ok, %{run_id: run_id, state: state}}
end
