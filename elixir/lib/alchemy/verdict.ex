defmodule Alchemy.Verdict do
  @moduledoc "Independently validates the v1 reservation verdict envelope."

  alias Alchemy.Artifact

  @spec validate_envelope(binary()) :: :ok | {:error, :invalid_verdict}
  def validate_envelope(input) do
    with {:ok,
          %{
            "schema_version" => 1,
            "kind" => "verdict",
            "producer" => "paradox",
            "artifact_id" => artifact,
            "run_id" => run,
            "input_ids" => [history],
            "payload" => payload
          } = envelope}
         when map_size(envelope) == 7 <- Artifact.decode(input),
         true <- Enum.all?([artifact, run, history], &Artifact.valid_id?/1),
         true <- artifact != history and valid_payload?(payload) do
      :ok
    else
      _ -> {:error, :invalid_verdict}
    end
  end

  defp valid_payload?(
         %{
           "model" => "reservation_once_v1",
           "verdict" => status,
           "reason" => reason,
           "witness_op_ids" => witnesses
         } = payload
       )
       when map_size(payload) == 4 do
    case {status, reason, witnesses} do
      {"violated", "duplicate_effect", [first, second]} ->
        first != second and Artifact.valid_id?(first) and Artifact.valid_id?(second)

      {"satisfied", "no_duplicate", []} ->
        true

      {"inconclusive", reason, []} ->
        reason in ~w(unknown_outcome incomplete_history budget_exhausted)

      _ ->
        false
    end
  end

  defp valid_payload?(_), do: false
end
