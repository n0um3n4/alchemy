use alchemy_contracts::tool_failure::{FailureCode, ToolFailure};
use alchemy_request_ledger_probe::Admission;
use reservation::ReservationProbe;
use rmcp::{
    ErrorData, RoleServer, ServerHandler, ServiceExt,
    model::{
        CallToolRequestParams, CallToolResponse, CallToolResult, Implementation, JsonObject,
        ListToolsResult, PaginatedRequestParams, ProtocolVersion, ServerCapabilities, ServerConfig,
        Tool,
    },
    service::{QuitReason, RequestContext},
    transport::{async_rw::AsyncRwTransport, stdio_pipes},
};
use serde::Deserialize;
use serde_json::{Value, json};
use std::{borrow::Cow, io, path::Path, process::ExitCode, time::Duration};
use strict_input::FrameError;
use tool_fixtures::ToolFixtures;

mod reservation;
mod strict_input;
mod tool_fixtures;

const REVISION: &str = "probe_v1";
const SLOW_FIXTURE: &str = "test_deadline";
const REQUEST_DEADLINE: Duration = Duration::from_millis(250);
const MAX_FRAME_BYTES: usize = 1024 * 1024;
const VERSIONS: &[ProtocolVersion] =
    &[ProtocolVersion::V_2026_07_28, ProtocolVersion::V_2025_11_25];

enum Probe {
    Echo(Tool),
    Reservation {
        tool: Tool,
        ledger: ReservationProbe,
    },
    Fixtures(ToolFixtures),
}

impl Probe {
    fn configured() -> Result<Self, FailureCode> {
        let mut args = std::env::args_os().skip(1);
        let flag = args.next();
        match (flag.as_deref(), args.next(), args.next()) {
            (None, None, None) => load_tool(
                include_str!("../../../contracts/v1/probe-tool.json"),
                "Echo a synthetic ID. The reserved test_deadline ID exercises the request deadline.",
            )
            .map(Self::Echo)
            .map_err(|_| FailureCode::Internal),
            (Some(flag), Some(path), None) if flag == "--reservation-ledger" => {
                let tool = load_tool(
                    include_str!("../../../contracts/v1/reservation-probe.json"),
                    "Record one synthetic reservation. An identical request key replays its effect for seven days.",
                )
                .map_err(|_| FailureCode::Internal)?;
                let ledger = ReservationProbe::open(Path::new(&path))?;
                Ok(Self::Reservation { tool, ledger })
            }
            (Some(flag), Some(row), None) if flag == "--tool-fixtures" => {
                let row = row.to_str().and_then(|value| value.parse::<usize>().ok())
                    .ok_or(FailureCode::InvalidInput)?;
                ToolFixtures::load(row).map(Self::Fixtures)
            }
            _ => Err(FailureCode::InvalidInput),
        }
    }
}

#[derive(Deserialize)]
#[serde(rename_all = "camelCase")]
struct ProbeContract {
    name: String,
    input_schema: JsonObject,
    output_schema: JsonObject,
}

fn load_tool(source: &str, description: &'static str) -> serde_json::Result<Tool> {
    let contract: ProbeContract = serde_json::from_str(source)?;
    let inputs: Value =
        serde_json::from_str(include_str!("../../../contracts/v1/tool-inputs.json"))?;
    let results: Value =
        serde_json::from_str(include_str!("../../../contracts/v1/tool-results.json"))?;
    let output = JsonObject::from_iter([
        ("type".into(), json!("object")),
        ("$defs".into(), json!({"id": inputs["$defs"]["id"]})),
        (
            "oneOf".into(),
            json!([contract.output_schema, results["error"]]),
        ),
    ]);
    Ok(Tool::new(contract.name, description, contract.input_schema)
        .with_raw_output_schema(output.into()))
}

fn tool_failure(code: FailureCode) -> Result<CallToolResponse, ErrorData> {
    let mut correlation = [0; 16];
    getrandom::fill(&mut correlation)
        .map_err(|_| ErrorData::internal_error("Could not create a correlation ID", None))?;
    let failure = ToolFailure::new(code, correlation);
    let body = serde_json::to_value(&failure)
        .map_err(|_| ErrorData::internal_error("Could not encode a tool error", None))?;
    let _ = failure.write_event(&mut io::stderr().lock());
    Ok(CallToolResult::structured_error(body).into())
}

fn valid_id(id: &str) -> bool {
    (1..=64).contains(&id.len())
        && id
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
}

impl ServerHandler for Probe {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build()).with_server_info(
            Implementation::new("alchemy-test-probe-rust", env!("CARGO_PKG_VERSION")),
        )
    }

    fn supported_protocol_versions(&self) -> Cow<'static, [ProtocolVersion]> {
        Cow::Borrowed(VERSIONS)
    }

    async fn list_tools(
        &self,
        request: Option<PaginatedRequestParams>,
        _: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        if request.and_then(|page| page.cursor).is_some() {
            return Err(ErrorData::invalid_params("Invalid cursor", None));
        }
        let tools = match self {
            Self::Echo(tool) | Self::Reservation { tool, .. } => vec![tool.clone()],
            Self::Fixtures(fixtures) => fixtures.list(),
        };
        Ok(ListToolsResult::with_all_items(tools))
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        let (tool, ledger) = match self {
            Self::Echo(tool) => (tool, None),
            Self::Reservation { tool, ledger } => (tool, Some(ledger)),
            Self::Fixtures(fixtures) => return fixtures.call(request),
        };
        if request.name != tool.name {
            return Err(ErrorData::invalid_params("Unknown tool", None));
        }
        if let Some(ledger) = ledger {
            return match ledger.reserve(request.arguments, context).await {
                Ok(admission) => {
                    let (effect_id, replayed) = match admission {
                        Admission::Committed(id) => (id, false),
                        Admission::Replayed(id) => (id, true),
                    };
                    Ok(CallToolResult::structured(json!({
                        "effect_id": effect_id.to_string(),
                        "replayed": replayed
                    }))
                    .into())
                }
                // rmcp suppresses the reply to a cancelled call.
                Err(FailureCode::Cancelled) => Ok(CallToolResult::error(Vec::new()).into()),
                Err(code) => tool_failure(code),
            };
        }
        let id = request
            .arguments
            .as_ref()
            .filter(|arguments| arguments.len() == 1)
            .and_then(|arguments| arguments.get("id"))
            .and_then(Value::as_str)
            .filter(|id| valid_id(id));
        match id {
            Some(SLOW_FIXTURE) => {
                tokio::select! {
                    biased;
                    // rmcp drops the response after it removes the cancelled request.
                    _ = context.ct.cancelled() => {
                        Ok(CallToolResult::error(Vec::new()).into())
                    }
                    _ = tokio::time::sleep(REQUEST_DEADLINE) => {
                        tool_failure(FailureCode::Deadline)
                    }
                }
            }
            Some(id) => Ok(CallToolResult::structured(json!({"id":id,"revision":REVISION})).into()),
            None => tool_failure(FailureCode::InvalidInput),
        }
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    let Ok(probe) = Probe::configured() else {
        eprintln!("probe_start_failed");
        return ExitCode::FAILURE;
    };
    let (reader, writer) = stdio_pipes();
    let (sdk_input, filter_output) = tokio::io::duplex(8192);
    let transport =
        AsyncRwTransport::new(sdk_input, writer).with_max_line_length(MAX_FRAME_BYTES + 1);
    let server = async {
        match probe.serve(transport).await {
            Ok(service) => match service.waiting().await {
                Ok(QuitReason::Closed | QuitReason::Cancelled) => ExitCode::SUCCESS,
                _ => {
                    eprintln!("probe_transport_failed");
                    ExitCode::FAILURE
                }
            },
            Err(_) => {
                eprintln!("probe_start_failed");
                ExitCode::FAILURE
            }
        }
    };

    tokio::pin!(server);
    tokio::select! {
        // Report a filter failure before the SDK observes closure of the pipe.
        biased;
        result = strict_input::forward(reader, filter_output, MAX_FRAME_BYTES) => match result {
            Ok(()) => server.await,
            Err(error) => {
                match error {
                    FrameError::Oversized => eprintln!("probe_invalid_frame"),
                    FrameError::Transport => eprintln!("probe_transport_failed"),
                }
                ExitCode::FAILURE
            },
        },
        result = &mut server => result,
    }
}
