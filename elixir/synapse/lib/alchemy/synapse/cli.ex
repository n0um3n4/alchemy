defmodule Alchemy.Synapse.Cli do
  @moduledoc false
  require Logger

  alias Alchemy.Artifact

  alias Alchemy.Synapse.{
    BlackboxAdapter,
    Budget,
    Effects,
    Ledger,
    LocalModel,
    Profile,
    Runtime,
    Server
  }

  def main(args) do
    Logger.configure(level: :none)

    case run(args) do
      :ok ->
        :ok

      {:ok, value} ->
        IO.puts(JSON.encode!(value))

      {:error, code} ->
        IO.puts(:stderr, JSON.encode!(%{"code" => code}))
        System.halt(1)
    end
  end

  defp run(["stdio", socket, workspace, actor | inputs]) do
    with {:ok, ctx} <- context(socket, {workspace, actor}, inputs),
         {:ok, runtime} <- worker(ctx) do
      try do
        stdio(ctx, runtime)
      after
        Runtime.drain(runtime)
      end
    end
  end

  defp run(["stdio-queue", socket, workspace, actor | inputs]) do
    with {:ok, ctx} <- context(socket, {workspace, actor}, inputs), do: stdio(ctx, nil)
  end

  defp run(["worker", "--slots", count, socket, workspace, actor | inputs]) do
    case Integer.parse(count) do
      {slots, ""} when slots in 1..8 -> run_workers(socket, {workspace, actor}, inputs, slots)
      _ -> {:error, :invalid_input}
    end
  end

  defp run(["worker", socket, workspace, actor | inputs]) do
    run_workers(socket, {workspace, actor}, inputs, 1)
  end

  defp run(["result", socket, workspace, actor, run_id | inputs]) do
    with {:ok, ctx} <- context(socket, {workspace, actor}, inputs) do
      Ledger.result(ctx.conn, ctx.scope, run_id, ctx.authorize)
    end
  end

  defp run(["diagnostics", socket, workspace, actor, run_id | inputs]) do
    with {:ok, ctx} <- context(socket, {workspace, actor}, inputs) do
      Ledger.diagnostics(ctx.conn, ctx.scope, run_id, ctx.authorize)
    end
  end

  defp run(_), do: {:error, :invalid_input}

  defp stdio(ctx, runtime) do
    Application.put_env(:alchemy_synapse, :context, Map.put(ctx, :runtime, runtime))
    Alchemy.MCP.Stdio.run(Server)
  end

  defp worker(ctx) do
    with {:ok, options} <- worker_options(ctx, 1), do: Runtime.start_link(options)
  end

  defp run_workers(socket, scope, inputs, slots) do
    with {:ok, ctx} <- context(socket, scope, inputs),
         {:ok, options} <- worker_options(ctx, slots),
         options <- Map.put(options, :owner, Ledger.worker_id()),
         {:ok, workers} <- Runtime.start_workers(options, slots) do
      control = Port.open({:fd, 0, 1}, [:binary, :eof])
      state = %{"worker" => "ready"}
      state = if ctx.scheduler_fixture, do: Map.put(state, "owner", options.owner), else: state
      IO.puts(JSON.encode!(state))

      try do
        receive do
          {^control, :eof} -> :ok
          {^control, {:data, _}} -> {:error, :invalid_input}
        end
      after
        Runtime.drain_workers(workers)
      end
    end
  end

  defp worker_options(ctx, slots) do
    with {:ok, tasks} <- Task.Supervisor.start_link(max_children: 4 * slots + 1),
         {:ok, limits, model} <- model_options(ctx, slots),
         {:ok, budget} <- Budget.start_link(limits) do
      {:ok, Map.merge(ctx, %{tasks: tasks, budget: budget, model: model})}
    end
  end

  defp model_options(ctx, slots) do
    if ctx.scheduler_fixture do
      {:ok, Profile.scheduler_budget(slots), &Profile.scheduler_model/3}
    else
      with {:ok, local} <- LocalModel.start(ctx.local_model) do
        model = fn digest, role, input -> LocalModel.infer(local, digest, role, input) end
        {:ok, Profile.worker_budget(ctx.local_model, slots), model}
      end
    end
  end

  defp context(socket, {workspace, actor} = scope, inputs) do
    with true <- Artifact.valid_id?(workspace) and Artifact.valid_id?(actor),
         true <- Path.type(socket) == :absolute and File.dir?(socket),
         {:ok, settings, inputs} <- capabilities(inputs, scope),
         true <- inputs != [] and length(inputs) <= 2 and Enum.all?(inputs, settings.valid_input),
         {:ok, conn} <- Ledger.connect(socket),
         {:ok, _} <-
           Postgrex.query(conn, "SELECT lease_generation FROM synapse_runs LIMIT 0", [],
             timeout: 4_000
           ) do
      authorize = fn request_scope, input ->
        request_scope == scope and input in inputs and settings.granted.(input)
      end

      {:ok,
       %{
         conn: conn,
         scope: scope,
         inputs: Enum.uniq(inputs),
         authorize: authorize,
         profiles: settings.profiles,
         scheduler_fixture: Enum.any?(Map.keys(settings.profiles), &Profile.scheduler_fixture?/1),
         local_model: settings.local_model,
         destination: settings.destination,
         blackbox: settings.blackbox
       }}
    else
      false -> {:error, :invalid_input}
      {:error, code} = error when code in [:unavailable_model, :invalid_input] -> error
      {:error, _} -> {:error, :storage_unavailable}
    end
  end

  defp capabilities(["--effects" | rest], _scope), do: {:ok, inventory(true, nil), rest}

  defp capabilities(["--scheduler-fixture" | rest], _scope) do
    {profiles, input} = Profile.scheduler_fixture()
    settings = %{inventory(false, nil) | profiles: profiles, valid_input: &(&1 == input)}
    {:ok, settings, rest}
  end

  defp capabilities(["--local-model", script, executable, model | rest], _scope) do
    with {:ok, config} <- LocalModel.configure(script, executable, model),
         do: {:ok, inventory(false, config), rest}
  end

  defp capabilities(["--blackbox", executable, state, grants | rest], scope) do
    with {:ok, adapter} <- BlackboxAdapter.configure(executable, state, grants, scope) do
      settings = %{
        profiles: %{BlackboxAdapter.profile() => 1},
        local_model: nil,
        destination: nil,
        blackbox: adapter,
        valid_input: &Artifact.valid_id?/1,
        granted: &BlackboxAdapter.granted?(adapter, &1)
      }

      {:ok, settings, rest}
    end
  end

  defp capabilities(inputs, _scope), do: {:ok, inventory(false, nil), inputs}

  defp inventory(effects, local) do
    %{
      profiles: Profile.versions(effects, local),
      local_model: local,
      destination: if(effects, do: &Effects.deliver/3),
      blackbox: nil,
      valid_input: &Profile.inventory_input?/1,
      granted: fn _ -> true end
    }
  end
end
