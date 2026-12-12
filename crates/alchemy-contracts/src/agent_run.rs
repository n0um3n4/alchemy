use super::{InputEnvelope, JsonObject, decode_input_envelope};
use serde::Deserialize;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AgentRun {
    state: String,
    output_id: String,
}

#[derive(Debug, PartialEq, Eq)]
pub struct AgentRunReferences {
    pub artifact_id: String,
    pub trace_id: String,
    pub report_id: String,
}

/// Validate a successful v1 agent run's declared source and report references.
pub fn check_agent_run_envelope(bytes: &[u8]) -> Result<(), &'static str> {
    agent_run_references(bytes).map(drop)
}

/// Extract lineage only after validating the v1 success envelope.
pub fn agent_run_references(bytes: &[u8]) -> Result<AgentRunReferences, &'static str> {
    let invalid = "invalid_agent_run";
    let envelope: InputEnvelope<AgentRun, [String; 2]> =
        decode_input_envelope(bytes, "agent_run", "synapse", invalid)?;
    let [trace_id, report_id] = envelope.input_ids;
    let JsonObject(run) = envelope.payload;
    if run.state != "succeeded" || trace_id == report_id || run.output_id != report_id {
        return Err(invalid);
    }
    Ok(AgentRunReferences {
        artifact_id: envelope.artifact_id,
        trace_id,
        report_id,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::{Value, json};

    #[test]
    fn run_references_require_the_report_to_be_the_output() -> Result<(), Box<dyn std::error::Error>>
    {
        let bytes = include_bytes!("../../../examples/duplication/art_agent.json");
        let refs = agent_run_references(bytes)?;
        assert_eq!(refs.artifact_id, "art_agent");
        assert_eq!(refs.trace_id, "art_source");
        assert_eq!(refs.report_id, "art_report");

        let mut run: Value = serde_json::from_slice(bytes)?;
        run["payload"]["output_id"] = json!(refs.trace_id);
        assert_eq!(
            agent_run_references(&serde_json::to_vec(&run)?),
            Err("invalid_agent_run")
        );
        Ok(())
    }
}
