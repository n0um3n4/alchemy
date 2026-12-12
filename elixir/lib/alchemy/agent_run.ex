defmodule Alchemy.AgentRun do
  @moduledoc "Independently validates successful v1 Synapse run artifacts."

  alias Alchemy.Artifact

  @spec validate_envelope(binary()) :: :ok | {:error, :invalid_agent_run}
  def validate_envelope(input) do
    with {:ok, [source, report], %{"state" => "succeeded", "output_id" => output} = payload}
         when map_size(payload) == 2 <-
           Artifact.decode_input_envelope(input, "agent_run", "synapse", 2),
         true <- source != report and output == report do
      :ok
    else
      _ -> {:error, :invalid_agent_run}
    end
  end
end
