defmodule Alchemy.IncidentReport do
  @moduledoc "Independently validates v1 Blackbox incident reports."

  alias Alchemy.Artifact

  @max_integer 9_007_199_254_740_991

  @spec validate_envelope(binary()) :: :ok | {:error, :invalid_incident_report}
  def validate_envelope(input) do
    with {:ok, source, payload} <-
           Artifact.decode_single_input_envelope(input, "incident_report", "blackbox"),
         true <- valid_payload?(payload, source) do
      :ok
    else
      _ -> {:error, :invalid_incident_report}
    end
  end

  defp valid_payload?(%{"findings" => findings, "gaps" => gaps} = payload, source)
       when map_size(payload) == 2 and is_list(findings) and is_list(gaps) and
              length(findings) <= 4096 and length(gaps) <= 4096 do
    if Enum.all?(findings, &valid_finding?(&1, source)) do
      sequences = for %{"evidence" => refs} <- findings, %{"seq" => seq} <- refs, do: seq
      valid_gaps?(gaps, 0, Enum.sort(sequences))
    else
      false
    end
  end

  defp valid_payload?(_, _), do: false

  defp valid_finding?(
         %{
           "rule" => "duplicate_commit",
           "confidence" => "observed",
           "evidence" => [
             %{"source_id" => first_source, "seq" => first} = first_ref,
             %{"source_id" => second_source, "seq" => second} = second_ref
           ]
         } = finding,
         source
       )
       when map_size(finding) == 3 and map_size(first_ref) == 2 and map_size(second_ref) == 2 and
              is_integer(first) and is_integer(second) and first > 0 and first < second and
              second <= @max_integer,
       do: first_source == source and second_source == source

  defp valid_finding?(_, _), do: false

  defp valid_gaps?([], _, _), do: true

  defp valid_gaps?([%{"from" => first, "to" => last} = gap | gaps], previous, sequences)
       when map_size(gap) == 2 and is_integer(first) and is_integer(last) and first > previous and
              first <= last and last <= @max_integer do
    case Enum.drop_while(sequences, &(&1 < first)) do
      [seq | _] when seq <= last -> false
      remaining -> valid_gaps?(gaps, last, remaining)
    end
  end

  defp valid_gaps?(_, _, _), do: false
end
