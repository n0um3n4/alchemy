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
use serde_json::{Value, json};
use std::{borrow::Cow, process::ExitCode, time::Duration};
use strict_input::FrameError;

mod strict_input;

const NAME: &str = "alchemy_probe";
const REVISION: &str = "probe_v1";
const SLOW_FIXTURE: &str = "test_deadline";
const REQUEST_DEADLINE: Duration = Duration::from_millis(250);
const MAX_FRAME_BYTES: usize = 1024 * 1024;
const VERSIONS: &[ProtocolVersion] =
    &[ProtocolVersion::V_2026_07_28, ProtocolVersion::V_2025_11_25];

struct Probe;

fn id_schema() -> Value {
    json!({"type":"string","minLength":1,"maxLength":64,"not":{"pattern":"[^A-Za-z0-9_-]"}})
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
        let input = JsonObject::from_iter([
            ("type".into(), json!("object")),
            ("additionalProperties".into(), json!(false)),
            ("required".into(), json!(["id"])),
            ("properties".into(), json!({"id":id_schema()})),
        ]);
        let output = JsonObject::from_iter([
            ("type".into(), json!("object")),
            ("additionalProperties".into(), json!(false)),
            ("required".into(), json!(["id", "revision"])),
            (
                "properties".into(),
                json!({"id":id_schema(),"revision":{"const":REVISION}}),
            ),
        ]);
        let tool = Tool::new(
            NAME,
            "Echo a synthetic ID. The reserved test_deadline ID exercises the request deadline.",
            input,
        )
        .with_raw_output_schema(output.into());
        Ok(ListToolsResult::with_all_items(vec![tool]))
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        if request.name != NAME {
            return Err(ErrorData::invalid_params("Unknown tool", None));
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
                        Ok(CallToolResult::structured_error(json!({"code":"cancelled"})).into())
                    }
                    _ = tokio::time::sleep(REQUEST_DEADLINE) => {
                        Ok(CallToolResult::structured_error(json!({"code":"deadline"})).into())
                    }
                }
            }
            Some(id) => Ok(CallToolResult::structured(json!({"id":id,"revision":REVISION})).into()),
            None => Err(ErrorData::invalid_params("Expected one synthetic ID", None)),
        }
    }
}

#[tokio::main(flavor = "current_thread")]
async fn main() -> ExitCode {
    let (reader, writer) = stdio_pipes();
    let (sdk_input, filter_output) = tokio::io::duplex(8192);
    let transport =
        AsyncRwTransport::new(sdk_input, writer).with_max_line_length(MAX_FRAME_BYTES + 1);
    let server = async {
        match Probe.serve(transport).await {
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
