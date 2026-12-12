defmodule Alchemy.StdioProbe.FixtureServer do
  @moduledoc false
  use Anubis.Server,
    name: "alchemy-test-probe-elixir",
    version: "0.0.1",
    capabilities: [:tools]

  alias Alchemy.MCP.Tools
  alias Alchemy.StdioProbe.Server
  alias Anubis.Server.Component.Tool
  alias Anubis.Server.Response

  @input_path Path.expand("../../../contracts/v1/tool-inputs.json", __DIR__)
  @output_path Path.expand("../../../contracts/v1/tool-results.json", __DIR__)
  @args_path Path.expand("../../../contracts/v1/tool-input-examples.json", __DIR__)
  @examples_path Path.expand("../../../contracts/v1/tool-result-examples.json", __DIR__)
  @external_resource @input_path
  @external_resource @output_path
  @external_resource @args_path
  @external_resource @examples_path

  @inputs @input_path |> File.read!() |> JSON.decode!()
  @outputs @output_path |> File.read!() |> JSON.decode!()
  @definitions Map.merge(@inputs["$defs"], @outputs["$defs"])
  @arguments @args_path |> File.read!() |> JSON.decode!()
  @examples @examples_path |> File.read!() |> JSON.decode!() |> Map.fetch!("tools")
  @row_count @examples |> Map.values() |> Enum.map(&length/1) |> Enum.max()

  @descriptors (for {name, input} <- Enum.sort(@inputs["tools"]) do
                  %Tool{
                    name: name,
                    description: "Replay a fixed synthetic result.",
                    input_schema: Map.put(input, "$defs", @inputs["$defs"]),
                    output_schema: %{
                      "type" => "object",
                      "$defs" => @definitions,
                      "oneOf" => [Map.fetch!(@outputs["tools"], name), @outputs["error"]]
                    }
                  }
                end)

  def configure(row) do
    case Integer.parse(row) do
      {index, ""} when index >= 0 and index < @row_count ->
        selected =
          Map.new(@examples, fn {name, [first | _] = examples} ->
            {name, Enum.at(examples, index, first)}
          end)

        Application.put_env(:alchemy_stdio_probe, :fixture_results, selected)
        {:ok, __MODULE__}

      _ ->
        {:error, :start_failed}
    end
  end

  @impl true
  defdelegate supported_protocol_versions(), to: Server

  @impl true
  def server_tools(_, _) do
    # The draft JSON Schema is advertised as written. Fixture admission compares
    # against the named examples, and the wire client validates encoded results.
    Enum.map(@descriptors, fn tool ->
      %{tool | validate_input: &decoded/1, validate_output: &decoded/1}
    end)
  end

  @impl true
  def handle_tool_call(name, args, frame) do
    if Enum.member?(Map.fetch!(@arguments, name), args) do
      result = Application.fetch_env!(:alchemy_stdio_probe, :fixture_results) |> Map.fetch!(name)
      {:reply, Response.structured(Response.tool(), result), frame}
    else
      Tools.reply({:error, :invalid_input}, frame)
    end
  end

  defp decoded(value), do: {:ok, value}
end
