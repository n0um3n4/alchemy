use alchemy_contracts::tool_failure::FailureCode;
use alchemy_request_ledger_probe::{Admission, Ledger, Reservation, Scope};
use rmcp::{RoleServer, model::JsonObject, service::RequestContext};
use serde::Deserialize;
use serde_json::Value;
use std::{
    path::{Path, absolute},
    sync::Arc,
    time::{SystemTime, UNIX_EPOCH},
};
use tokio::sync::Mutex;

const SCOPE: Scope<'static> = Scope {
    workspace: "lab",
    actor: "worker",
    profile_revision: 1,
};
const MAX_RETAINED_EFFECTS: u32 = 1;

pub struct ReservationProbe {
    ledger: Arc<Mutex<Ledger>>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Arguments {
    request_key: String,
    order_id: String,
    units: f64,
}

impl ReservationProbe {
    pub fn open(path: &Path) -> Result<Self, FailureCode> {
        if path == Path::new(":memory:") {
            return Err(FailureCode::InvalidInput);
        }
        let path = absolute(path).map_err(|_| FailureCode::InvalidInput)?;
        let ledger = Ledger::open(&path, MAX_RETAINED_EFFECTS)?;
        Ok(Self {
            ledger: Arc::new(Mutex::new(ledger)),
        })
    }

    pub async fn reserve(
        &self,
        arguments: Option<JsonObject>,
        context: RequestContext<RoleServer>,
    ) -> Result<Admission, FailureCode> {
        let arguments = arguments.ok_or(FailureCode::InvalidInput)?;
        let args: Arguments = serde_json::from_value(Value::Object(arguments))
            .map_err(|_| FailureCode::InvalidInput)?;
        if !(1.0..=100.0).contains(&args.units) || args.units.fract() != 0.0 {
            return Err(FailureCode::InvalidInput);
        }
        let units = args.units as u16;

        // Hold the only admission slot until the blocking transaction finishes,
        // even if the client disconnects and the handler is dropped.
        let mut ledger = Arc::clone(&self.ledger)
            .try_lock_owned()
            .map_err(|_| FailureCode::Busy)?;
        let cancellation = context.ct;
        tokio::task::spawn_blocking(move || {
            if cancellation.is_cancelled() {
                return Err(FailureCode::Cancelled);
            }
            let elapsed = SystemTime::now()
                .duration_since(UNIX_EPOCH)
                .map_err(|_| FailureCode::Internal)?;
            let now = i64::try_from(elapsed.as_secs()).map_err(|_| FailureCode::Internal)?;
            ledger.reserve(
                SCOPE,
                Reservation {
                    request_key: &args.request_key,
                    order_id: &args.order_id,
                    units,
                },
                now,
            )
        })
        .await
        .map_err(|_| FailureCode::Internal)?
    }
}
