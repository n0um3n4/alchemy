defmodule Alchemy.Synapse.Worker do
  @moduledoc false

  alias Alchemy.Synapse.{Budget, Ledger, Profile}

  def run(
        run,
        %{conn: conn, tasks: tasks, budget: budget, model: model},
        publish \\ &Ledger.publish/2
      ) do
    with {:ok, [_, first, second, _]} <- Profile.plan(run.profile, run.revision),
         {:ok, input} <- Profile.input(run.input),
         :ok <- Ledger.start_step(conn, run.id, 0),
         :ok <- Ledger.expand(conn, run.id),
         :ok <-
           children(tasks, [first, second], fn role, step ->
             with {:ok, digest} <- Budget.reserve(budget, %{role: role, context: 64}),
                  :ok <- Ledger.start_step(conn, run.id, step),
                  {:ok, output} <- model.(digest, role, input) do
               Ledger.complete_child(conn, run.id, step, output)
             end
           end),
         :ok <- Ledger.start_step(conn, run.id, 3) do
      publish.(conn, run)
    end
  end

  defp children(tasks, nodes, action) do
    children =
      Enum.with_index(nodes, 1)
      |> Enum.map(fn {node, index} ->
        Task.Supervisor.async(tasks, fn -> action.(node.role, index) end)
      end)

    results = Task.yield_many(children, 5_000)

    for {task, nil} <- results, do: Task.shutdown(task, :brutal_kill)

    if Enum.all?(results, fn {_task, result} -> result == {:ok, :ok} end),
      do: :ok,
      else: {:error, :child_incomplete}
  end
end
