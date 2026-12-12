# This driver receives only the synthetic corpus from scripts/check_artifact_compat.py.
validate =
  case System.argv() do
    ["history-payload"] -> &Alchemy.History.validate/1
    ["history"] -> &Alchemy.History.validate_envelope/1
    ["register_history"] -> &Alchemy.History.validate_register_envelope/1
    ["verdict"] -> &Alchemy.Verdict.validate_envelope/1
    ["failure_trace"] -> &Alchemy.Trace.investigate_envelope/1
    ["incident_report"] -> &Alchemy.IncidentReport.validate_envelope/1
    ["git_diff"] -> &Alchemy.Entropy.validate_diff_envelope/1
    ["impact_report"] -> &Alchemy.Entropy.validate_impact_envelope/1
    ["agent_run"] -> &Alchemy.AgentRun.validate_envelope/1
  end

IO.stream(:stdio, :line)
|> Enum.each(fn line ->
  result = line |> String.trim_trailing("\n") |> validate.()
  accepted = result == :ok or match?({:ok, _}, result)
  IO.puts(if accepted, do: "accept", else: "reject")
end)
