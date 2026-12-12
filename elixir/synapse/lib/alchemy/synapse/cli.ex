defmodule Alchemy.Synapse.Cli do
  @moduledoc false
  require Logger

  alias Alchemy.Artifact
  alias Alchemy.Synapse.{Budget, Ledger, Profile, Runtime, Server}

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
         {:ok, tasks} <- Task.Supervisor.start_link(max_children: 5),
         {:ok, budget} <- Budget.start_link(Profile.budget()),
         {:ok, runtime} <-
           Runtime.start_link(
             Map.merge(ctx, %{
               tasks: tasks,
               budget: budget,
               model: &Profile.infer/3
             })
           ) do
      Application.put_env(:alchemy_synapse, :context, Map.put(ctx, :runtime, runtime))

      try do
        Alchemy.MCP.Stdio.run(Server)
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

  defp run(_), do: {:error, :invalid_input}

  defp context(socket, {workspace, actor} = scope, inputs) do
    with true <- Artifact.valid_id?(workspace) and Artifact.valid_id?(actor),
         true <- Path.type(socket) == :absolute and File.dir?(socket),
         true <-
           inputs != [] and length(inputs) <= 2 and
             Enum.all?(inputs, &match?({:ok, _}, Profile.input(&1))),
         {:ok, conn} <- Ledger.connect(socket),
         {:ok, _} <-
           Postgrex.query(conn, "SELECT run_id FROM synapse_runs LIMIT 0", [], timeout: 4_000) do
      authorize = fn request_scope, input -> request_scope == scope and input in inputs end
      {:ok, %{conn: conn, scope: scope, inputs: Enum.uniq(inputs), authorize: authorize}}
    else
      false -> {:error, :invalid_input}
      {:error, _} -> {:error, :storage_unavailable}
    end
  end
end
