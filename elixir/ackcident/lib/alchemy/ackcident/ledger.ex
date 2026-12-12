defmodule Alchemy.Ackcident.Ledger do
  @moduledoc false

  alias Postgrex.Result

  @profile "otp_reservations_v1"
  @query_timeout 2_000

  def connect(socket, role) when role in [:worker, :observer] do
    Postgrex.start_link(
      socket_dir: socket,
      port: 5432,
      username: "ackcident_#{role}",
      database: "postgres",
      parameters: [statement_timeout: "1500", lock_timeout: "1000"],
      timeout: @query_timeout,
      backoff_type: :stop
    )
  end

  def available?(connection) do
    match?(
      {:ok, %Result{rows: [[@profile]]}},
      query(connection, "SELECT revision FROM ackcident_lab.profile", [])
    )
  end

  def enqueue(connection, run_id) do
    sql = """
    INSERT INTO ackcident_lab.deliveries (run_id) VALUES ($1)
    ON CONFLICT (run_id) DO NOTHING
    """

    case query(connection, sql, [run_id]) do
      {:ok, %Result{num_rows: 1}} -> :ok
      {:ok, %Result{num_rows: 0}} -> {:error, :conflict}
      _ -> {:error, :unavailable_lab}
    end
  end

  def next_attempt(connection, run_id) do
    sql = """
    UPDATE ackcident_lab.deliveries SET attempts = attempts + 1
    WHERE run_id = $1 AND NOT acknowledged AND attempts < 2
    RETURNING attempts
    """

    case query(connection, sql, [run_id]) do
      {:ok, %Result{rows: [[attempt]]}} -> {:ok, attempt}
      _ -> {:error, :unavailable_lab}
    end
  end

  def reserve(connection, run_id, attempt, variant) do
    Postgrex.transaction(
      connection,
      fn transaction ->
        with {:ok, delta} <- claim(transaction, run_id, variant),
             :ok <- insert_effect(transaction, run_id, attempt, delta),
             {:ok, %Result{num_rows: 1}} <-
               query(
                 transaction,
                 "INSERT INTO ackcident_lab.attempt_audit VALUES ($1, $2, $3)",
                 [run_id, attempt, delta]
               ) do
          :committed
        else
          _ -> Postgrex.rollback(transaction, :unknown_outcome)
        end
      end,
      timeout: 4_000
    )
  end

  def observe(connection, run_id, attempt) do
    sql = "SELECT delta FROM ackcident_lab.attempt_audit WHERE run_id = $1 AND attempt = $2"

    case query(connection, sql, [run_id, attempt]) do
      {:ok, %Result{rows: [[delta]]}} when delta in [0, 1] -> {:committed, delta}
      _ -> :unknown
    end
  end

  def acknowledge(connection, run_id, attempt) do
    sql = """
    UPDATE ackcident_lab.deliveries SET acknowledged = true
    WHERE run_id = $1 AND attempts = $2 AND NOT acknowledged
    """

    match?({:ok, %Result{num_rows: 1}}, query(connection, sql, [run_id, attempt]))
  end

  defp claim(_transaction, _run_id, "naive"), do: {:ok, 1}

  defp claim(transaction, run_id, "idempotent") do
    sql = "INSERT INTO ackcident_lab.claims VALUES ($1) ON CONFLICT (run_id) DO NOTHING"

    with {:ok, %Result{num_rows: delta}} <- query(transaction, sql, [run_id]) do
      {:ok, delta}
    end
  end

  defp insert_effect(_transaction, _run_id, _attempt, 0), do: :ok

  defp insert_effect(transaction, run_id, attempt, 1) do
    with {:ok, %Result{num_rows: 1}} <-
           query(
             transaction,
             "INSERT INTO ackcident_lab.effects VALUES ($1, $2)",
             [run_id, attempt]
           ) do
      :ok
    end
  end

  defp query(connection, sql, params) do
    Postgrex.query(connection, sql, params, timeout: @query_timeout)
  end
end
