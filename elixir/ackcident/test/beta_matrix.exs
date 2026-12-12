defmodule Alchemy.Ackcident.BetaMatrix do
  @moduledoc false

  alias Alchemy.Ackcident.{Lab, Ledger, Queue}

  def run(["hold", port]) do
    :ok =
      Queue.with_queue(String.to_integer(port), "unrelated_control", fn queue ->
        IO.puts(queue.name)
        IO.read(:stdio, :line)
        :ok
      end)
  end

  def run([socket, port, trials]) do
    {:ok, writer} = Ledger.connect(socket, :worker)
    {:ok, observer} = Ledger.connect(socket, :observer)
    {:ok, supervisor} = Task.Supervisor.start_link(max_children: 1)
    lab = %{writer: writer, observer: observer, supervisor: supervisor}

    scenarios = [
      "no_fault",
      "worker_crash_before_commit",
      "worker_crash_after_commit",
      "worker_crash_after_ack"
    ]

    for {backend, endpoint} <- [{"otp", nil}, {"rabbitmq", String.to_integer(port)}],
        {scenario, index} <- Enum.with_index(scenarios),
        variant <- ["naive", "idempotent"],
        trial <- 1..String.to_integer(trials) do
      id = "#{backend}_#{index}_#{variant}_#{trial}"
      emit = fn frame -> IO.puts(JSON.encode!(Map.put(frame, :run_id, id))) end
      {:ok, acknowledged} = Lab.run(lab, id, scenario, variant, emit, endpoint)

      emit.(%{
        type: "finished",
        backend: backend,
        scenario: scenario,
        variant: variant,
        trial: trial,
        acknowledged: acknowledged
      })
    end
  end
end

{:ok, _} = Application.ensure_all_started(:alchemy_ackcident_lab)
Logger.configure(level: :none)
Alchemy.Ackcident.BetaMatrix.run(System.argv())
