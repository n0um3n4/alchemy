defmodule Alchemy.Synapse.BlackboxAdapter do
  @moduledoc false

  alias Alchemy.{Artifact, MCP.Tools}
  alias Anubis.Client
  alias Anubis.MCP.Response

  @name __MODULE__.Client
  @tool "blackbox_investigate"
  @deadline 1_500
  @version 1
  @profile "investigate_failure"

  def profile, do: @profile

  def configure(executable, state, file, scope) do
    if Enum.all?([executable, state, file], &(Path.type(&1) == :absolute)) and
         File.regular?(executable) and File.dir?(state) do
      {:ok, %{executable: executable, state: state, grants: file, scope: scope}}
    else
      {:error, :invalid_input}
    end
  end

  def granted?(%{grants: path, scope: {workspace, actor}}, input) do
    with {:ok, %{type: :regular, size: size}} when size in 1..1024 <- File.lstat(path),
         {:ok, bytes} <- File.open(path, [:read, :binary], &IO.binread(&1, 1025)),
         true <- is_binary(bytes) and byte_size(bytes) <= 1024,
         {:ok,
          %{
            "schema_version" => @version,
            "state" => "enabled",
            "workspace" => ^workspace,
            "actor" => ^actor,
            "input_ids" => inputs
          } = grant} <- Artifact.decode(bytes),
         true <- map_size(grant) == 5 and is_list(inputs) and length(inputs) in 1..2 do
      input in inputs and Enum.all?(inputs, &Artifact.valid_id?/1)
    else
      _ -> false
    end
  end

  def investigate(%{scope: {workspace, _}} = adapter, input) do
    with true <- granted?(adapter, input),
         {:ok, supervisor} <-
           Client.start_link(
             name: @name,
             transport:
               {:stdio, command: adapter.executable, args: ["stdio", adapter.state, workspace]},
             capabilities: %{},
             client_info: %{"name" => "alchemy-synapse", "version" => "0.0.1"}
           ) do
      try do
        with :ok <- Client.await_ready(@name, timeout: @deadline),
             :ok <- compatible(),
             true <- granted?(adapter, input),
             {:ok, response} <-
               Client.call_tool(@name, @tool, %{"source_id" => input}, timeout: @deadline) do
          result(response)
        else
          false -> {:error, :unavailable_reference}
          {:error, :unsupported_schema} = error -> error
          _ -> {:error, :deadline}
        end
      after
        if Process.alive?(supervisor), do: Supervisor.stop(supervisor)
      end
    else
      _ -> {:error, :unavailable_reference}
    end
  catch
    :exit, _ -> {:error, :deadline}
  end

  defp compatible do
    with {:ok, %Response{result: %{"tools" => tools}}} <-
           Client.list_tools(@name, timeout: @deadline),
         [%{"name" => @tool, "inputSchema" => input, "outputSchema" => output}] <-
           Enum.filter(tools, &match?(%{"name" => @tool}, &1)),
         [expected] <- Tools.descriptors(%{@tool => "Investigate a registered failure trace."}),
         true <- expected.input_schema == input and expected.output_schema == output do
      :ok
    else
      _ -> {:error, :unsupported_schema}
    end
  end

  defp result(%Response{
         is_error: false,
         result: %{
           "structuredContent" =>
             %{
               "report_id" => report,
               "finding_count" => count,
               "gap_count" => gaps
             } = summary
         }
       })
       when map_size(summary) == 3 and is_integer(count) and count in 0..512 and
              is_integer(gaps) and gaps in 0..512 do
    if Artifact.valid_id?(report), do: {:ok, summary}, else: {:error, :unsupported_schema}
  end

  defp result(%Response{
         is_error: true,
         result: %{"structuredContent" => %{"code" => "unavailable_reference"}}
       }),
       do: {:error, :unavailable_reference}

  defp result(_), do: {:error, :unsupported_schema}
end
