use super::{ReadLease, Scope, Store, valid_id};
use alchemy_contracts::tool_failure::FailureCode;
use serde_json::Value;

/// Host selection for the synthetic reservation checker.
#[derive(Default)]
pub struct CapabilityPolicy<'host> {
    paradox: Option<&'host Scope>,
}

/// Allows a previously authorized check to load its source history.
pub struct AuthorizedCheck<'call>(ReadLease<'call>);

impl AuthorizedCheck<'_> {
    pub fn history(&self, now: i64) -> Result<Vec<u8>, FailureCode> {
        self.0
            .read(now)
            .map_err(|_| FailureCode::UnavailableReference)
    }
}

impl<'host> CapabilityPolicy<'host> {
    /// Enable the test adapter in the operator-supplied Paradox scope.
    pub fn enable_paradox(scope: &'host Scope) -> Result<Self, FailureCode> {
        if scope.owner != "paradox" {
            return Err(FailureCode::UnavailableReference);
        }
        Ok(Self {
            paradox: Some(scope),
        })
    }

    /// Check the host grant and authorize the one history before dispatch.
    pub fn authorize<'call>(
        &self,
        store: &'call Store,
        caller: &'call Scope,
        adapter: &str,
        arguments: &'call Value,
        now: i64,
    ) -> Result<AuthorizedCheck<'call>, FailureCode> {
        let configured = self.paradox.ok_or(FailureCode::UnavailableReference)?;
        if adapter != "paradox_check"
            || caller.workspace != configured.workspace
            || caller.owner != configured.owner
        {
            return Err(FailureCode::UnavailableReference);
        }
        let history_id = arguments
            .as_object()
            .filter(|object| object.len() == 1)
            .and_then(|object| object.get("history_id"))
            .and_then(Value::as_str)
            .filter(|id| valid_id(id))
            .ok_or(FailureCode::InvalidInput)?;
        store
            .lease_history(caller, history_id, now)
            .map(AuthorizedCheck)
            .map_err(|_| FailureCode::UnavailableReference)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::StoreError;
    use serde_json::json;
    use std::cell::Cell;

    const HISTORY: &[u8] = include_bytes!("../../../examples/duplication/art_history.json");

    #[test]
    fn policy_refuses_work_before_dispatch_and_rechecks_revocation() -> Result<(), StoreError> {
        let directory = tempfile::tempdir().map_err(|_| StoreError::Storage)?;
        let mut store = Store::open(&directory.path().join("artifacts.sqlite"), 8192)?;
        let recorder = Scope::new("lab", "ackcident")?;
        let reviewer = Scope::new("lab", "paradox")?;
        let other_workspace = Scope::new("other", "paradox")?;
        let id = store.publish_history(&recorder, HISTORY, 1)?;
        store.grant_read(&recorder, &reviewer, &id, 1, 60)?;
        let disabled = CapabilityPolicy::default();
        let enabled =
            CapabilityPolicy::enable_paradox(&reviewer).map_err(|_| StoreError::InvalidScope)?;
        assert!(CapabilityPolicy::enable_paradox(&recorder).is_err());
        let arguments = json!({"history_id": id});
        let dispatches = Cell::new(0);
        let dispatch =
            |policy: &CapabilityPolicy<'_>, caller: &Scope, adapter: &str, args: &Value| {
                policy
                    .authorize(&store, caller, adapter, args, 2)
                    .and_then(|permit| {
                        dispatches.set(dispatches.get() + 1);
                        permit.history(2)
                    })
            };
        for (policy, caller, adapter, args, code) in [
            (
                &disabled,
                &reviewer,
                "paradox_check",
                arguments.clone(),
                FailureCode::UnavailableReference,
            ),
            (
                &enabled,
                &reviewer,
                "unregistered",
                arguments.clone(),
                FailureCode::UnavailableReference,
            ),
            (
                &enabled,
                &other_workspace,
                "paradox_check",
                arguments.clone(),
                FailureCode::UnavailableReference,
            ),
            (
                &enabled,
                &recorder,
                "paradox_check",
                arguments.clone(),
                FailureCode::UnavailableReference,
            ),
            (
                &enabled,
                &reviewer,
                "paradox_check",
                json!({"history_id": "absent"}),
                FailureCode::UnavailableReference,
            ),
            (
                &enabled,
                &reviewer,
                "paradox_check",
                json!({"history_id": "../example.json"}),
                FailureCode::InvalidInput,
            ),
            (
                &enabled,
                &reviewer,
                "paradox_check",
                json!({"history_id": id, "path": "/fixture/history.json"}),
                FailureCode::InvalidInput,
            ),
            (
                &enabled,
                &reviewer,
                "paradox_check",
                json!({"history_id": id, "destination": "https://example.invalid"}),
                FailureCode::InvalidInput,
            ),
        ] {
            assert_eq!(dispatch(policy, caller, adapter, &args), Err(code));
        }
        assert_eq!(dispatches.get(), 0);
        assert_eq!(
            dispatch(&enabled, &reviewer, "paradox_check", &arguments)
                .ok()
                .as_deref(),
            Some(HISTORY)
        );
        assert_eq!(dispatches.get(), 1);

        let permit = enabled
            .authorize(&store, &reviewer, "paradox_check", &arguments, 2)
            .map_err(|_| StoreError::Unavailable)?;
        store.revoke_read(&recorder, &reviewer, &id)?;
        assert_eq!(permit.history(3), Err(FailureCode::UnavailableReference));
        assert_eq!(
            dispatch(&enabled, &reviewer, "paradox_check", &arguments),
            Err(FailureCode::UnavailableReference)
        );
        assert_eq!(dispatches.get(), 1);
        Ok(())
    }
}
