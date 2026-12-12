defmodule Alchemy.Entropy do
  @moduledoc "Independently validates v1 Entropy diff and impact artifacts."

  alias Alchemy.Artifact

  @max_entries 4096
  @max_integer 9_007_199_254_740_991
  @name ~r/\A[A-Za-z0-9_.-]+\z/

  @spec validate_diff_envelope(binary()) :: :ok | {:error, :invalid_git_diff}
  def validate_diff_envelope(input) do
    with {:ok, _artifact, payload} <-
           Artifact.decode_original_envelope(input, "git_diff", "importer"),
         true <- valid_diff?(payload) do
      :ok
    else
      _ -> {:error, :invalid_git_diff}
    end
  end

  @spec validate_impact_envelope(binary()) :: :ok | {:error, :invalid_impact_report}
  def validate_impact_envelope(input) do
    with {:ok, _diff, payload} <-
           Artifact.decode_single_input_envelope(input, "impact_report", "entropy"),
         true <- valid_impact?(payload) do
      :ok
    else
      _ -> {:error, :invalid_impact_report}
    end
  end

  defp valid_diff?(%{"base" => base, "head" => head, "files" => files} = payload)
       when map_size(payload) == 3 and is_list(files) and length(files) in 1..@max_entries do
    Artifact.valid_id?(base) and Artifact.valid_id?(head) and unique_valid?(files, &valid_path?/1)
  end

  defp valid_diff?(_), do: false

  defp valid_impact?(
         %{
           "changed" => changed,
           "affected" => affected,
           "suggested_scenarios" => scenarios,
           "coverage" => coverage,
           "unresolved_edges" => unresolved
         } = payload
       )
       when map_size(payload) == 5 and is_list(changed) and is_list(affected) and
              is_list(scenarios) and
              length(changed) <= @max_entries and length(affected) <= @max_entries and
              length(scenarios) <= @max_entries do
    valid_coverage?(coverage, unresolved) and
      unique_valid?(changed ++ affected, &valid_module_name?/1) and
      unique_valid?(scenarios, &Artifact.valid_id?/1)
  end

  defp valid_impact?(_), do: false

  defp valid_coverage?("complete", 0), do: true
  defp valid_coverage?("partial", count), do: is_integer(count) and count in 0..@max_integer
  defp valid_coverage?(_, _), do: false

  defp unique_valid?(values, validator) do
    Enum.all?(values, validator) and length(values) == MapSet.size(MapSet.new(values))
  end

  defp valid_path?(path) when is_binary(path) and byte_size(path) in 1..512 do
    path
    |> :binary.split("/", [:global])
    |> Enum.all?(fn component ->
      component not in [".", ".."] and Regex.match?(@name, component)
    end)
  end

  defp valid_path?(_), do: false

  defp valid_module_name?(name),
    do: is_binary(name) and byte_size(name) in 1..128 and Regex.match?(@name, name)
end
