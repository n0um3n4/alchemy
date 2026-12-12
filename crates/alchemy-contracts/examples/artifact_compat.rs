use alchemy_contracts::{
    check, check_agent_run_envelope, check_failure_trace_envelope, check_git_diff_envelope,
    check_history_envelope, check_impact_report_envelope, check_incident_report_envelope,
    check_verdict_envelope, validate_register_history_envelope,
};
use std::io::{self, Read};
use std::process::ExitCode;

fn main() -> ExitCode {
    let kind = std::env::args().nth(1);
    let mut bytes = Vec::new();
    let result = io::stdin()
        .lock()
        .take(1_048_577)
        .read_to_end(&mut bytes)
        .map_err(|_| "read_failed")
        .and_then(|_| match kind.as_deref() {
            Some("history-payload") => check(&bytes).map(drop),
            Some("history") => check_history_envelope(&bytes).map(drop),
            Some("register_history") => validate_register_history_envelope(&bytes),
            Some("verdict") => check_verdict_envelope(&bytes).map(drop),
            Some("failure_trace") => check_failure_trace_envelope(&bytes),
            Some("incident_report") => check_incident_report_envelope(&bytes),
            Some("git_diff") => check_git_diff_envelope(&bytes),
            Some("impact_report") => check_impact_report_envelope(&bytes),
            Some("agent_run") => check_agent_run_envelope(&bytes),
            _ => Err("unsupported_artifact_kind"),
        });
    match result {
        Ok(_) => {
            println!("accept");
            ExitCode::SUCCESS
        }
        Err(code) => {
            eprintln!("{code}");
            ExitCode::FAILURE
        }
    }
}
