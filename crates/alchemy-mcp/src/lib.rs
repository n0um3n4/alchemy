//! Shared stdio transport and tool descriptors for Alchemy's Rust servers.

use alchemy_contracts::tool_failure::{FailureCode, ToolFailure};
pub use rmcp::model::JsonObject;
use rmcp::{
    ErrorData, RoleServer, ServerHandler, ServiceExt,
    model::{
        CallToolRequestParams, CallToolResponse, CallToolResult, Implementation, ListToolsResult,
        PaginatedRequestParams, ProtocolVersion, ServerCapabilities, ServerConfig, Tool,
    },
    service::{QuitReason, RequestContext},
    transport::{async_rw::AsyncRwTransport, stdio_pipes},
};
use serde::de::DeserializeOwned;
use serde_json::{Value, json};
use std::{borrow::Cow, io, process::ExitCode, sync::Arc};
use std::{
    fs,
    os::unix::fs::{DirBuilderExt, PermissionsExt},
    path::{Path, PathBuf},
    time::{Duration, SystemTime, UNIX_EPOCH},
};
use tokio::sync::Semaphore;

mod strict_input;

const MAX_FRAME_BYTES: usize = 1024 * 1024;
const CALL_TIMEOUT: Duration = Duration::from_secs(4);
const MAX_SUMMARY_BYTES: usize = 16 * 1024;
pub const SUPPORTED_VERSIONS: &[ProtocolVersion] =
    &[ProtocolVersion::V_2026_07_28, ProtocolVersion::V_2025_11_25];

pub fn valid_id(id: &str) -> bool {
    (1..=64).contains(&id.len())
        && id
            .bytes()
            .all(|byte| byte.is_ascii_alphanumeric() || matches!(byte, b'_' | b'-'))
}

pub fn decode_args<T: DeserializeOwned>(args: JsonObject) -> Result<T, FailureCode> {
    serde_json::from_value(Value::Object(args)).map_err(|_| FailureCode::InvalidInput)
}

pub fn opaque_id() -> Result<String, FailureCode> {
    let mut id = [0; 16];
    getrandom::fill(&mut id).map_err(|_| FailureCode::Internal)?;
    Ok(format!("{:032x}", u128::from_be_bytes(id)))
}

pub fn private_directory(path: &Path) -> Result<PathBuf, FailureCode> {
    if !path.exists() {
        fs::DirBuilder::new()
            .mode(0o700)
            .create(path)
            .map_err(|_| FailureCode::Internal)?;
    }
    let metadata = fs::symlink_metadata(path).map_err(|_| FailureCode::Internal)?;
    if !metadata.is_dir() || metadata.permissions().mode() & 0o077 != 0 {
        return Err(FailureCode::InvalidInput);
    }
    fs::canonicalize(path).map_err(|_| FailureCode::Internal)
}

pub fn unix_seconds() -> Result<i64, FailureCode> {
    let elapsed = SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map_err(|_| FailureCode::Internal)?;
    i64::try_from(elapsed.as_secs()).map_err(|_| FailureCode::Internal)
}

pub fn tool_failure(code: FailureCode) -> Result<CallToolResponse, ErrorData> {
    let mut correlation = [0; 16];
    getrandom::fill(&mut correlation)
        .map_err(|_| ErrorData::internal_error("Could not create a correlation ID", None))?;
    let failure = ToolFailure::new(code, correlation);
    let body = serde_json::to_value(&failure)
        .map_err(|_| ErrorData::internal_error("Could not encode a tool error", None))?;
    let _ = failure.write_event(&mut io::stderr().lock());
    Ok(CallToolResult::structured_error(body).into())
}

pub async fn serve_stdio(handler: impl ServerHandler, label: &'static str) -> ExitCode {
    let (reader, writer) = stdio_pipes();
    let (sdk_input, filter_output) = tokio::io::duplex(8192);
    let transport =
        AsyncRwTransport::new(sdk_input, writer).with_max_line_length(MAX_FRAME_BYTES + 1);
    let server = async {
        match handler.serve(transport).await {
            Ok(service) => match service.waiting().await {
                Ok(QuitReason::Closed | QuitReason::Cancelled) => ExitCode::SUCCESS,
                _ => {
                    eprintln!("{label}_transport_failed");
                    ExitCode::FAILURE
                }
            },
            Err(_) => {
                eprintln!("{label}_start_failed");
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
            Err(strict_input::FrameError::Oversized) => {
                eprintln!("{label}_invalid_frame");
                ExitCode::FAILURE
            },
            Err(strict_input::FrameError::Transport) => {
                eprintln!("{label}_transport_failed");
                ExitCode::FAILURE
            },
        },
        result = &mut server => result,
    }
}

pub struct ToolServer<F> {
    name: &'static str,
    tools: Vec<Tool>,
    dispatch: Arc<F>,
    admission: Arc<Semaphore>,
}

impl<F> ToolServer<F> {
    pub fn new(
        name: &'static str,
        registered: &[(&'static str, &'static str)],
        dispatch: F,
    ) -> Result<Self, FailureCode> {
        Self::with_concurrency(name, registered, 1, dispatch)
    }

    pub fn with_concurrency(
        name: &'static str,
        registered: &[(&'static str, &'static str)],
        limit: usize,
        dispatch: F,
    ) -> Result<Self, FailureCode> {
        if !(1..=Semaphore::MAX_PERMITS).contains(&limit) {
            return Err(FailureCode::InvalidInput);
        }
        let tools = product_tools(registered)?;
        Ok(Self {
            name,
            tools,
            dispatch: Arc::new(dispatch),
            admission: Arc::new(Semaphore::new(limit)),
        })
    }
}

fn product_tools(registered: &[(&'static str, &'static str)]) -> Result<Vec<Tool>, FailureCode> {
    let inputs: Value =
        serde_json::from_str(include_str!("../../../contracts/v1/tool-inputs.json"))
            .map_err(|_| FailureCode::Internal)?;
    let outputs: Value =
        serde_json::from_str(include_str!("../../../contracts/v1/tool-results.json"))
            .map_err(|_| FailureCode::Internal)?;
    let input_definitions = inputs["$defs"].as_object().ok_or(FailureCode::Internal)?;
    let mut definitions = input_definitions.clone();
    definitions.extend(
        outputs["$defs"]
            .as_object()
            .ok_or(FailureCode::Internal)?
            .clone(),
    );
    let mut tools = Vec::new();
    for &(name, description) in registered {
        let mut input = inputs["tools"][name]
            .as_object()
            .ok_or(FailureCode::Internal)?
            .clone();
        let success = outputs["tools"][name]
            .as_object()
            .ok_or(FailureCode::Internal)?;
        input.insert("$defs".into(), json!(input_definitions));
        let output = JsonObject::from_iter([
            ("type".into(), json!("object")),
            ("$defs".into(), json!(definitions)),
            ("oneOf".into(), json!([success, outputs["error"]])),
        ]);
        tools.push(Tool::new(name, description, input).with_raw_output_schema(output.into()));
    }
    tools.sort_by(|left, right| left.name.cmp(&right.name));
    Ok(tools)
}

impl<F> ServerHandler for ToolServer<F>
where
    F: Fn(&str, JsonObject, &dyn Fn() -> bool) -> Result<Value, FailureCode>
        + Send
        + Sync
        + 'static,
{
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build())
            .with_server_info(Implementation::new(self.name, env!("CARGO_PKG_VERSION")))
    }

    fn supported_protocol_versions(&self) -> Cow<'static, [ProtocolVersion]> {
        Cow::Borrowed(SUPPORTED_VERSIONS)
    }

    async fn list_tools(
        &self,
        request: Option<PaginatedRequestParams>,
        _: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, ErrorData> {
        if request.and_then(|page| page.cursor).is_some() {
            return Err(ErrorData::invalid_params("Invalid cursor", None));
        }
        Ok(ListToolsResult::with_all_items(self.tools.clone()))
    }

    async fn call_tool(
        &self,
        request: CallToolRequestParams,
        context: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, ErrorData> {
        if !self.tools.iter().any(|tool| tool.name == request.name) {
            return Err(ErrorData::invalid_params("Unknown tool", None));
        }
        let Ok(permit) = Arc::clone(&self.admission).try_acquire_owned() else {
            return tool_failure(FailureCode::Busy);
        };
        let dispatch = Arc::clone(&self.dispatch);
        let cancellation = context.ct.clone();
        let deadline = tokio::time::Instant::now() + CALL_TIMEOUT;
        let task = tokio::task::spawn_blocking(move || {
            let _permit = permit;
            let cancelled =
                || cancellation.is_cancelled() || tokio::time::Instant::now() >= deadline;
            if cancelled() {
                return Err(FailureCode::Cancelled);
            }
            dispatch(
                &request.name,
                request.arguments.unwrap_or_default(),
                &cancelled,
            )
        });
        // The blocking operation retains its permit and observes the same deadline.
        let result = tokio::time::timeout_at(deadline, task).await;
        if context.ct.is_cancelled() {
            return Ok(CallToolResult::error(Vec::new()).into());
        }
        let result = match result {
            Ok(Ok(Err(FailureCode::Cancelled))) if tokio::time::Instant::now() >= deadline => {
                Err(FailureCode::Deadline)
            }
            Ok(Ok(value)) => value,
            Ok(Err(_)) => Err(FailureCode::Internal),
            Err(_) => Err(FailureCode::Deadline),
        };
        match result {
            Ok(value)
                if serde_json::to_vec(&value).is_ok_and(|body| body.len() <= MAX_SUMMARY_BYTES) =>
            {
                Ok(CallToolResult::structured(value).into())
            }
            Ok(_) => tool_failure(FailureCode::Internal),
            Err(code) => tool_failure(code),
        }
    }
}
