defmodule Alchemy.Synapse.Cli do
  @moduledoc false
  require Logger

  alias Alchemy.Artifact
  alias Alchemy.Synapse.{Budget, Effects, Ledger, LocalModel, Profile, Runtime, Server}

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

  defp run(["worker", socket, workspace, actor | inputs]) do
    with {:ok, ctx} <- context(socket, {workspace, actor}, inputs),
         {:ok, runtime} <- worker(ctx) do
      control = Port.open({:fd, 0, 1}, [:binary, :eof])
      IO.puts(~s({"worker":"ready"}))

      try do
        receive do
          {^control, :eof} -> :ok
          {^control, {:data, _}} -> {:error, :invalid_input}
        end
      after
        Runtime.drain(runtime)
      end
    end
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
    with {:ok, tasks} <- Task.Supervisor.start_link(max_children: 5),
         {:ok, budget} <- Budget.start_link(Profile.budget(ctx.local_model)),
         {:ok, local} <- LocalModel.start(ctx.local_model) do
      model = fn digest, role, input -> LocalModel.infer(local, digest, role, input) end
      Runtime.start_link(Map.merge(ctx, %{tasks: tasks, budget: budget, model: model}))
    end
  end

  defp context(socket, {workspace, actor} = scope, inputs) do
    with {:ok, effects, local, inputs} <- capabilities(inputs),
         true <- Artifact.valid_id?(workspace) and Artifact.valid_id?(actor),
         true <- Path.type(socket) == :absolute and File.dir?(socket),
         true <-
           inputs != [] and length(inputs) <= 2 and
             Enum.all?(inputs, &match?({:ok, _}, Profile.input(&1))),
         {:ok, conn} <- Ledger.connect(socket),
         {:ok, _} <-
           Postgrex.query(conn, "SELECT lease_generation FROM synapse_runs LIMIT 0", [],
             timeout: 4_000
           ) do
      authorize = fn request_scope, input -> request_scope == scope and input in inputs end

      {:ok,
       %{
         conn: conn,
         scope: scope,
         inputs: Enum.uniq(inputs),
         authorize: authorize,
         profiles: Profile.versions(effects, local),
         local_model: local,
         destination: if(effects, do: &Effects.deliver/3)
       }}
    else
      false -> {:error, :invalid_input}
      {:error, :unavailable_model} = error -> error
      {:error, _} -> {:error, :storage_unavailable}
    end
  end

  defp capabilities(["--effects" | rest]), do: {:ok, true, nil, rest}

  defp capabilities(["--local-model", script, executable, model | rest]) do
    with {:ok, config} <- LocalModel.configure(script, executable, model),
         do: {:ok, false, config, rest}
  end

  defp capabilities(inputs), do: {:ok, false, nil, inputs}
end
