defmodule Alchemy.Ackcident.Lab do
  @moduledoc "Runs one supervised synthetic delivery in the registered PostgreSQL lab."

  alias Alchemy.Ackcident.{Ledger, Queue}

  @id ~r/\A[A-Za-z0-9_-]{1,64}\z/
  @checkpoints %{
    "no_fault" => [],
    "worker_crash_before_commit" => [:before_commit],
    "worker_crash_after_commit" => [:after_commit],
    "worker_crash_after_ack" => [:after_ack],
    "worker_crash_before_and_after_commit" => [:before_commit, :after_commit]
  }
  @variants ["naive", "idempotent"]
  @attempt_timeout 4_500

  def run(lab, run_id, scenario, variant, emit, port \\ nil)

  def run(lab, run_id, scenario, variant, emit, port)
      when is_binary(run_id) and is_map_key(@checkpoints, scenario) and variant in @variants do
    with true <- Regex.match?(@id, run_id),
         true <- Ledger.available?(lab.writer) and Ledger.available?(lab.observer) do
      work = fn queue ->
        with :ok <- Ledger.enqueue(lab.writer, run_id),
             :ok <- Queue.publish_order(queue) do
          deliver(lab, queue, run_id, 1, @checkpoints[scenario], variant, emit)
        end
      end

      Queue.with_queue(port, run_id, work, fn -> emit.(%{type: "cleanup_failed"}) end)
    else
      false -> {:error, :unavailable_lab}
      error -> error
    end
  end

  def run(_, _, _, _, _, _), do: {:error, :invalid_input}

  defp deliver(lab, queue, run_id, attempt, checkpoints, variant, emit) do
    {checkpoint, pending} =
      case checkpoints do
        [next | rest] -> {next, rest}
        [] -> {nil, []}
      end

    with {:ok, channel} <- Queue.open_attempt(queue) do
      result = supervised_attempt(lab, queue, channel, run_id, attempt, variant, checkpoint)
      closed? = Queue.close_attempt(channel) == :ok
      if !closed?, do: emit.(%{type: "cleanup_failed"})

      if result == {:ok, {:error, :unexpected_delivery}},
        do: emit.(%{type: "unexpected_delivery"})

      rolled_back? = result == {:exit, :ackcident_pre_commit}
      observation = Ledger.observe(lab.observer, run_id, attempt, rolled_back?)
      acknowledged = emit_attempt(observation, result, attempt, emit)

      case {observation, result, closed?} do
        {:aborted, {:exit, :ackcident_pre_commit}, true} ->
          deliver(lab, queue, run_id, attempt + 1, pending, variant, emit)

        {{:committed, _, false}, {:exit, :ackcident_post_commit}, true} ->
          deliver(lab, queue, run_id, attempt + 1, pending, variant, emit)

        _ ->
          {:ok,
           closed? and acknowledged and result in [{:ok, :acked}, {:exit, :ackcident_post_ack}]}
      end
    end
  end

  defp emit_attempt(:missing, _result, _attempt, _emit), do: false

  defp emit_attempt(observation, result, attempt, emit) do
    {outcome, delta, acknowledged} = observation_values(observation)

    crashed =
      result in [
        {:exit, :ackcident_pre_commit},
        {:exit, :ackcident_post_commit},
        {:exit, :ackcident_post_ack}
      ]

    emit.(%{type: "attempt", attempt: attempt, outcome: outcome, delta: delta, crashed: crashed})
    acknowledged
  end

  defp observation_values({:committed, delta, acknowledged}),
    do: {"committed", delta, acknowledged}

  defp observation_values(:aborted), do: {"aborted", 0, false}
  defp observation_values(:unknown), do: {"unknown", nil, false}

  defp supervised_attempt(lab, queue, channel, run_id, attempt, variant, checkpoint) do
    task =
      Task.Supervisor.async_nolink(lab.supervisor, fn ->
        with {:ok, delivery} <- Queue.take(queue, channel, attempt),
             {:ok, ^attempt} <- Ledger.next_attempt(lab.writer, run_id),
             {:ok, :committed} <- Ledger.reserve(lab.writer, run_id, attempt, variant, checkpoint) do
          if checkpoint == :after_commit, do: exit(:ackcident_post_commit)

          with {:committed, _, false} <- Ledger.observe(lab.observer, run_id, attempt),
               :ok <- Queue.acknowledge(queue, channel, delivery),
               true <- Ledger.acknowledge(lab.writer, run_id, attempt) do
            if checkpoint == :after_ack, do: exit(:ackcident_post_ack)
            :acked
          end
        end
      end)

    Task.yield(task, @attempt_timeout) || Task.shutdown(task, :brutal_kill)
  end
end
