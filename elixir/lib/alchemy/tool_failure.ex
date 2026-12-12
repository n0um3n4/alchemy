defmodule Alchemy.ToolFailure do
  @moduledoc """
  Bounded failure bodies and diagnostics for the proposed tool contract.

  Supply the 16 correlation bytes from the host, independently of tool arguments.
  """

  @retry %{
    invalid_input: :correct_request,
    unsupported_schema: :correct_request,
    unavailable_reference: :resolve_reference,
    conflict: :reconcile,
    cancelled: :reconcile,
    deadline: :reconcile,
    busy: :backoff,
    needs_review: :review,
    internal: :none
  }

  @type body :: %{code: atom(), retry: atom(), correlation_id: String.t()}

  @spec body(atom(), binary()) :: {:ok, body()} | {:error, :invalid_input}
  def body(code, <<_::128>> = correlation_id) when is_map_key(@retry, code) do
    {:ok,
     %{
       code: code,
       retry: Map.fetch!(@retry, code),
       correlation_id: Base.encode16(correlation_id, case: :lower)
     }}
  end

  def body(_, _), do: {:error, :invalid_input}

  @doc "Writes one diagnostic line to a host-selected output device."
  def write_event(device, code, correlation_id) do
    with {:ok, event} <- body(code, correlation_id) do
      IO.binwrite(device, [JSON.encode!(event), "\n"])
    end
  end
end
