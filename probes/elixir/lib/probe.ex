defmodule Alchemy.StdioProbe.Failure do
  @moduledoc false
  alias Alchemy.ToolFailure
  alias Anubis.Server.Response

  def reply(code, frame) do
    correlation = :crypto.strong_rand_bytes(16)
    {:ok, body} = ToolFailure.body(code, correlation)
    _ = ToolFailure.write_event(:stderr, code, correlation)
    response = Response.structured(Response.tool(), body)
    {:reply, %{response | isError: true}, frame}
  end
end

defmodule Alchemy.StdioProbe.Tool do
  @moduledoc "Echo a synthetic ID. The reserved test_deadline ID exercises the request deadline."
  use Anubis.Server.Component, type: :tool

  alias Alchemy.StdioProbe.Failure
  alias Anubis.Server.Response

  defoverridable input_schema: 0

  @revision "probe_v1"
  @request_deadline_ms 250
  @id_pattern ~r/\A[A-Za-z0-9_-]{1,64}\z/
  @probe_contract Path.expand("../../../contracts/v1/probe-tool.json", __DIR__)
  @input_contract Path.expand("../../../contracts/v1/tool-inputs.json", __DIR__)
  @result_contract Path.expand("../../../contracts/v1/tool-results.json", __DIR__)
  @external_resource @probe_contract
  @external_resource @input_contract
  @external_resource @result_contract
  @probe File.read!(@probe_contract) |> JSON.decode!()
  @inputs File.read!(@input_contract) |> JSON.decode!()
  @results File.read!(@result_contract) |> JSON.decode!()

  @impl true
  def input_schema, do: @probe["inputSchema"]

  @impl true
  def output_schema do
    %{
      "type" => "object",
      "$defs" => %{"id" => @inputs["$defs"]["id"]},
      "oneOf" => [@probe["outputSchema"], @results["error"]]
    }
  end

  # Give execute/2 the original map so it can reject extra keys with a fixed diagnostic.
  def mcp_schema(params), do: {:ok, params}

  def mcp_output_schema(%{"id" => id, "revision" => @revision} = result)
      when is_binary(id) and map_size(result) == 2 do
    if Regex.match?(@id_pattern, id), do: {:ok, result}, else: {:error, []}
  end

  def mcp_output_schema(_), do: {:error, []}

  @impl true
  def execute(%{"id" => "test_deadline"} = args, frame) when map_size(args) == 1 do
    receive do
    after
      @request_deadline_ms ->
        Failure.reply(:deadline, frame)
    end
  end

  def execute(%{"id" => id} = args, frame) when is_binary(id) and map_size(args) == 1 do
    if Regex.match?(@id_pattern, id) do
      response = Response.structured(Response.tool(), %{"id" => id, "revision" => @revision})
      {:reply, response, frame}
    else
      Failure.reply(:invalid_input, frame)
    end
  end

  def execute(_, frame), do: Failure.reply(:invalid_input, frame)
end

defmodule Alchemy.StdioProbe.Server do
  @moduledoc false
  use Anubis.Server,
    name: "alchemy-test-probe-elixir",
    version: "0.0.1",
    capabilities: [:tools]

  component(Alchemy.StdioProbe.Tool, name: "alchemy_probe")

  @impl true
  def supported_protocol_versions, do: ["2026-07-28", "2025-11-25"]
end
