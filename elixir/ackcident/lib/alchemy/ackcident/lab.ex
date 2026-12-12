defmodule Alchemy.Ackcident.Lab do
  @moduledoc "Runs one supervised synthetic delivery in the registered PostgreSQL lab."

  alias Alchemy.Ackcident.Ledger

  @id ~r/\A[A-Za-z0-9_-]{1,64}\z/
  @scenarios ["no_fault", "worker_crash_after_commit"]
  @variants ["naive", "idempotent"]
  @attempt_timeout 4_500

  def run(lab, run_id, scenario, variant, emit)
      when is_binary(run_id) and scenario in @scenarios and variant in @variants do
    with true <- Regex.match?(@id, run_id),
         true <- Ledger.available?(lab.writer) and Ledger.available?(lab.observer),
         :ok <- Ledger.enqueue(lab.writer, run_id) do
      deliver(lab, run_id, scenario, variant, emit)
    else
      false -> {:error, :unavailable_lab}
      error -> error
    end
  end

  def run(_, _, _, _, _), do: {:error, :invalid_input}

  defp deliver(lab, run_id, scenario, variant, emit) do
    with {:ok, attempt} <- Ledger.next_attempt(lab.writer, run_id) do
      crash? = scenario == "worker_crash_after_commit" and attempt == 1
      result = supervised_reservation(lab, run_id, attempt, variant, crash?)
      observation = Ledger.observe(lab.observer, run_id, attempt)
      crashed = result == {:exit, :ackcident_post_commit}

      case observation do
        {:committed, delta} ->
          emit.(%{
            type: "attempt",
            attempt: attempt,
            outcome: "committed",
            delta: delta,
            crashed: crashed
          })

          cond do
            crashed ->
              deliver(lab, run_id, scenario, variant, emit)

            result == {:ok, {:ok, :committed}} ->
              {:ok, Ledger.acknowledge(lab.writer, run_id, attempt)}

            true ->
              {:ok, false}
          end

        :unknown ->
          emit.(%{
            type: "attempt",
            attempt: attempt,
            outcome: "unknown",
            delta: nil,
            crashed: crashed
          })

          {:ok, false}
      end
    end
  end

  defp supervised_reservation(lab, run_id, attempt, variant, crash?) do
    task =
      Task.Supervisor.async_nolink(lab.supervisor, fn ->
        case Ledger.reserve(lab.writer, run_id, attempt, variant) do
          {:ok, :committed} when crash? -> exit(:ackcident_post_commit)
          result -> result
        end
      end)

    Task.yield(task, @attempt_timeout) || Task.shutdown(task, :brutal_kill)
  end
end
