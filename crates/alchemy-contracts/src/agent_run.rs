use super::{InputEnvelope, JsonObject, decode_input_envelope};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AgentRun {
    state: String,
    output_id: String,
}

/// Validate a successful v1 agent run's declared source and report references.
pub fn check_agent_run_envelope(bytes: &[u8]) -> Result<(), &'static str> {
    let invalid = "invalid_agent_run";
    let envelope: InputEnvelope<AgentRun, [String; 2]> =
        decode_input_envelope(bytes, "agent_run", "synapse", invalid)?;
    let [source, report] = envelope.input_ids;
    let JsonObject(run) = envelope.payload;
    if run.state != "succeeded" || source == report || run.output_id != report {
        return Err(invalid);
    }
    Ok(())
}
