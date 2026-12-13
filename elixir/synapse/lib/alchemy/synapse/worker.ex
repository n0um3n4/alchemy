defmodule Alchemy.Synapse.Worker do
  @moduledoc false

  alias Alchemy.Synapse.{BlackboxAdapter, Budget, Effects, Ledger, Profile}
  @budget_poll_ms 50

  def run(run, context, publish \\ &Ledger.publish/2)

  def run(
        %{profile: "investigate_failure", revision: 1} = run,
        %{conn: conn, blackbox: adapter},
        _publish
      )
      when is_map(adapter) do
    with true <- BlackboxAdapter.granted?(adapter, run.input),
         :ok <- Ledger.start_step(conn, run, 0),
         {:ok, report} <- BlackboxAdapter.investigate(adapter, run.input) do
      Ledger.publish_investigation(conn, run, report)
    else
      false -> {:error, :unavailable_reference}
      error -> error
    end
  end

  def run(run, %{conn: conn, tasks: tasks} = context, publish) do
    with {:ok, [_, first, second, _]} <- Profile.plan(run.profile, run.revision),
         {:ok, input} <- Profile.input(run.input),
         :ok <- prepare(context, run, input),
         :ok <-
           children(tasks, [first, second], fn role, step ->
             child(context, run, step, role, input)
           end),
         :ok <- start_stage(context, run, 3, :join, input) do
      publish.(conn, run)
    end
  end

  defp prepare(%{conn: conn} = context, run, input) do
    case Ledger.step_state(conn, run, 0) do
      {:ok, "succeeded"} ->
        :ok

      {:ok, "ready"} ->
        with :ok <- start_stage(context, run, 0, :planner, input), do: Ledger.expand(conn, run)

      _ ->
        {:error, :inactive}
    end
  end

  defp start_stage(%{conn: conn, tasks: tasks} = context, run, step, role, input) do
    if Profile.scheduler_fixture?(run.profile) do
      name = Atom.to_string(role)

      children(tasks, [%{role: role}], fn role, _index ->
        with {:ok, digest} <- reserve(context, run, step, role),
             :ok <- Ledger.start_step(conn, run, step, digest),
             {:ok, %{role: ^name, value: value}} when is_integer(value) <-
               context.model.(digest, role, input) do
          :ok
        end
      end)
    else
      Ledger.start_step(conn, run, step)
    end
  end

  defp child(%{conn: conn} = context, run, step, role, input) do
    case Ledger.step_state(conn, run, step) do
      {:ok, "succeeded"} ->
        :ok

      {:ok, "ready"} ->
        with {:ok, digest} <- reserve(context, run, step, role),
             :ok <- Ledger.start_step(conn, run, step, digest),
             {:ok, output} <- child_output(context, run, step, role, digest, input) do
          Ledger.complete_child(conn, run, step, output)
        end

      _ ->
        {:error, :inactive}
    end
  end

  defp reserve(%{conn: conn, budget: budget} = context, run, step, role) do
    case Budget.reserve(budget, Profile.model_requirement(run.profile, role)) do
      {:wait, reason} ->
        with :ok <- Ledger.budget_wait(conn, run, step, reason) do
          Process.sleep(@budget_poll_ms)
          reserve(context, run, step, role)
        end

      result ->
        result
    end
  end

  defp child_output(context, run, step, role, digest, input) do
    name = Atom.to_string(role)

    case invoke(context, run, step, role, digest, input) do
      {:ok, %{role: ^name, value: value}} when is_integer(value) ->
        {:ok, %{role: name, value: value}}

      _ ->
        {:error, :child_failed}
    end
  rescue
    _ -> {:error, :child_failed}
  catch
    _, _ -> {:error, :child_failed}
  end

  defp invoke(context, run, step, :count, digest, input) do
    case Profile.effect_policy(run.profile) do
      :read_only ->
        context.model.(digest, :count, input)

      policy ->
        Effects.apply(context.conn, run, step, input, policy, Map.get(context, :destination))
    end
  end

  defp invoke(context, _, _, role, digest, input), do: context.model.(digest, role, input)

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
