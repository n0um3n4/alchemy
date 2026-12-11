use rmcp::{
    ClientHandler, ClientLifecycleMode, ClientServiceExt,
    model::{
        CallToolRequestParams, ClientCapabilities, ClientConfig, Implementation, JsonObject,
        ProtocolVersion,
    },
    transport::async_rw::AsyncRwTransport,
};
use serde_json::json;
use std::{error::Error, path::Path, process::Stdio, time::Duration};
use tokio::{process::Command, time::timeout};

struct ProbeClient;

impl ClientHandler for ProbeClient {
    fn get_info(&self) -> ClientConfig {
        ClientConfig::new(
            ClientCapabilities::default(),
            Implementation::new("alchemy-sdk-check", "1"),
        )
        .with_protocol_version(ProtocolVersion::V_2025_11_25)
    }
}

async fn exercise(command: impl Fn() -> Command) -> Result<(), Box<dyn Error>> {
    let modes = [
        ClientLifecycleMode::Initialize,
        ClientLifecycleMode::Discover {
            preferred_versions: vec![ProtocolVersion::V_2026_07_28],
        },
    ];
    for mode in modes {
        timeout(Duration::from_secs(10), async {
            let mut child = command()
                .stdin(Stdio::piped())
                .stdout(Stdio::piped())
                .kill_on_drop(true)
                .spawn()?;
            let transport = AsyncRwTransport::new(
                child.stdout.take().ok_or("missing probe stdout")?,
                child.stdin.take().ok_or("missing probe stdin")?,
            );
            let client = ProbeClient.serve_with_lifecycle(transport, mode).await?;
            let tools = client.list_tools(None).await?;
            assert_eq!(tools.tools.len(), 1);
            assert_eq!(tools.tools[0].name, "alchemy_probe");
            let input = JsonObject::from_iter([("id".into(), json!("sdk_order-1"))]);
            let result = client
                .call_tool(CallToolRequestParams::new("alchemy_probe").with_arguments(input))
                .await?;
            assert_eq!(
                result.structured_content,
                Some(json!({"id":"sdk_order-1","revision":"probe_v1"}))
            );
            client.cancel().await?;
            assert!(child.wait().await?.success());
            Ok::<_, Box<dyn Error>>(())
        })
        .await??;
    }
    Ok(())
}

#[tokio::test]
async fn rust_probe() -> Result<(), Box<dyn Error>> {
    exercise(|| Command::new(env!("CARGO_BIN_EXE_alchemy-stdio-probe"))).await
}

#[tokio::test]
#[ignore = "requires the separately compiled Mix probe"]
async fn elixir_probe() -> Result<(), Box<dyn Error>> {
    let cwd = Path::new(env!("CARGO_MANIFEST_DIR")).join("../elixir");
    exercise(|| {
        let mut command = Command::new("elixir");
        command.current_dir(&cwd).args([
            "--erl",
            "-noinput",
            "-S",
            "mix",
            "run",
            "--no-compile",
            "stdio.exs",
        ]);
        command
    })
    .await
}
