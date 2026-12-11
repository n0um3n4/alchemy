defmodule Alchemy.StdioProbe.Tool do
  @moduledoc "Echo a synthetic ID. The reserved test_deadline ID exercises the request deadline."
  use Anubis.Server.Component, type: :tool

  alias Anubis.MCP.Error
  alias Anubis.Server.Response

  defoverridable input_schema: 0

  @revision "probe_v1"
  @request_deadline_ms 250
  @id_pattern ~r/\A[A-Za-z0-9_-]{1,64}\z/
  @id_schema %{
    "type" => "string",
    "minLength" => 1,
    "maxLength" => 64,
    "not" => %{"pattern" => "[^A-Za-z0-9_-]"}
  }

  @impl true
  def input_schema do
    %{
      "type" => "object",
      "additionalProperties" => false,
      "required" => ["id"],
      "properties" => %{"id" => @id_schema}
    }
  end

  @impl true
  def output_schema do
    %{
      "type" => "object",
      "additionalProperties" => false,
      "required" => ["id", "revision"],
      "properties" => %{"id" => @id_schema, "revision" => %{"const" => @revision}}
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
        response = Response.structured(Response.tool(), %{"code" => "deadline"})
        {:reply, %{response | isError: true}, frame}
    end
  end

  def execute(%{"id" => id} = args, frame) when is_binary(id) and map_size(args) == 1 do
    if Regex.match?(@id_pattern, id) do
      response = Response.structured(Response.tool(), %{"id" => id, "revision" => @revision})
      {:reply, response, frame}
    else
      execute(nil, frame)
    end
  end

  def execute(_, frame) do
    {:error, Error.protocol(:invalid_params, %{message: "Expected one synthetic ID"}), frame}
  end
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
