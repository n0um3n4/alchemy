defmodule Alchemy.ToolFailureTest do
  use ExUnit.Case, async: true

  alias Alchemy.ToolFailure

  test "exports exactly the failure fields and retry advice in the contract examples" do
    examples =
      Path.expand("../../contracts/v1/tool-result-examples.json", __DIR__)
      |> File.read!()
      |> JSON.decode!()
      |> Map.fetch!("errors")

    codes = [
      :invalid_input,
      :unsupported_schema,
      :unavailable_reference,
      :conflict,
      :busy,
      :cancelled,
      :deadline,
      :needs_review,
      :internal
    ]

    for {code, example} <- Enum.zip(codes, examples) do
      {:ok, device} = StringIO.open("")
      assert :ok = ToolFailure.write_event(device, code, :binary.copy(<<0x5A>>, 16))
      assert {:ok, {"", output}} = StringIO.close(device)
      assert String.ends_with?(output, "\n")
      assert JSON.decode!(output) == %{example | "correlation_id" => String.duplicate("5a", 16)}
    end

    assert length(codes) == length(examples)
  end

  test "declines free text codes and malformed correlation IDs without writing" do
    {:ok, device} = StringIO.open("")
    assert {:error, :invalid_input} = ToolFailure.write_event(device, "conflict", <<0::128>>)

    assert {:error, :invalid_input} =
             ToolFailure.write_event(device, :conflict, "req_from_client")

    assert {:ok, {"", ""}} = StringIO.close(device)
  end
end
