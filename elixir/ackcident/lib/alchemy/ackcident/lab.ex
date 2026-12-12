defmodule Alchemy.Ackcident.Lab do
  @moduledoc "Runs one supervised synthetic delivery in the registered PostgreSQL lab."

  alias Alchemy.Ackcident.Ledger

  @id ~r/\A[A-Za-z0-9_-]{1,64}\z/
  @checkpoints %{
    "no_fault" => nil,
    "worker_crash_before_commit" => :before_commit,
    "worker_crash_after_commit" => :after_commit,
    "worker_crash_after_ack" => :after_ack
  }
  @variants ["naive", "idempotent"]
  @attempt_timeout 4_500

  def run(lab, run_id, scenario, variant, emit)
      when is_binary(run_id) and is_map_key(@checkpoints, scenario) and variant in @variants do
    with true <- Regex.match?(@id, run_id),
         true <- Ledger.available?(lab.writer) and Ledger.available?(lab.observer),
         :ok <- Ledger.enqueue(lab.writer, run_id) do
      deliver(lab, run_id, @checkpoints[scenario], variant, emit)
    else
      false -> {:error, :unavailable_lab}
      error -> error
    end
  end

  def run(_, _, _, _, _), do: {:error, :invalid_input}

  defp deliver(lab, run_id, checkpoint, variant, emit) do
    with {:ok, attempt} <- Ledger.next_attempt(lab.writer, run_id) do
      result = supervised_attempt(lab, run_id, attempt, variant, checkpoint)
      rolled_back? = result == {:exit, :ackcident_pre_commit}
      observation = Ledger.observe(lab.observer, run_id, attempt, rolled_back?)
      {outcome, delta, acknowledged} = observation_values(observation)

      crashed =
        result in [
          {:exit, :ackcident_pre_commit},
          {:exit, :ackcident_post_commit},
          {:exit, :ackcident_post_ack}
        ]

      emit.(%{
        type: "attempt",
        attempt: attempt,
        outcome: outcome,
        delta: delta,
        crashed: crashed
      })

      case {observation, result} do
        {:aborted, {:exit, :ackcident_pre_commit}} ->
          deliver(lab, run_id, nil, variant, emit)

        {{:committed, _, false}, {:exit, :ackcident_post_commit}} ->
          deliver(lab, run_id, nil, variant, emit)

        _ ->
          {:ok, acknowledged and result in [{:ok, :acked}, {:exit, :ackcident_post_ack}]}
      end
    end
  end

  defp observation_values({:committed, delta, acknowledged}),
    do: {"committed", delta, acknowledged}

  defp observation_values(:aborted), do: {"aborted", 0, false}
  defp observation_values(:unknown), do: {"unknown", nil, false}

  defp supervised_attempt(lab, run_id, attempt, variant, checkpoint) do
    task =
      Task.Supervisor.async_nolink(lab.supervisor, fn ->
        with {:ok, :committed} <- Ledger.reserve(lab.writer, run_id, attempt, variant, checkpoint) do
          if checkpoint == :after_commit, do: exit(:ackcident_post_commit)

          with {:committed, _, false} <- Ledger.observe(lab.observer, run_id, attempt),
               true <- Ledger.acknowledge(lab.writer, run_id, attempt) do
            if checkpoint == :after_ack, do: exit(:ackcident_post_ack)
            :acked
          end
        end
      end)

    Task.yield(task, @attempt_timeout) || Task.shutdown(task, :brutal_kill)
  end
end
