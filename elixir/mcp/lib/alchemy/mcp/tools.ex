defmodule Alchemy.MCP.Tools do
  @moduledoc false

  alias Anubis.Server.Component.Tool
  alias Anubis.Server.Response
  alias Alchemy.ToolFailure

  @inputs_path Path.expand("../../../../../contracts/v1/tool-inputs.json", __DIR__)
  @outputs_path Path.expand("../../../../../contracts/v1/tool-results.json", __DIR__)
  @external_resource @inputs_path
  @external_resource @outputs_path
  @inputs @inputs_path |> File.read!() |> JSON.decode!()
  @outputs @outputs_path |> File.read!() |> JSON.decode!()
  @definitions Map.merge(@inputs["$defs"], @outputs["$defs"])
  @versions ["2026-07-28", "2025-11-25"]

  def supported_protocol_versions, do: @versions

  def descriptors(registered) do
    for {name, description} <- Enum.sort(registered) do
      %Tool{
        name: name,
        description: description,
        input_schema: Map.put(Map.fetch!(@inputs["tools"], name), "$defs", @inputs["$defs"]),
        output_schema: %{
          "type" => "object",
          "$defs" => @definitions,
          "oneOf" => [Map.fetch!(@outputs["tools"], name), @outputs["error"]]
        },
        validate_input: &decoded/1,
        validate_output: &decoded/1
      }
    end
  end

  def reply({:ok, value}, frame) do
    if byte_size(JSON.encode!(value)) <= 16 * 1024 do
      {:reply, Response.structured(Response.tool(), value), frame}
    else
      reply({:error, :internal}, frame)
    end
  end

  def reply({:error, code}, frame) do
    {:reply, failure(code), frame}
  end

  def failure(code) do
    correlation = :crypto.strong_rand_bytes(16)
    {:ok, body} = ToolFailure.body(code, correlation)
    _ = ToolFailure.write_event(:stderr, code, correlation)
    response = Response.structured(Response.tool(), body)
    %{response | isError: true}
  end

  defp decoded(value), do: {:ok, value}
end
