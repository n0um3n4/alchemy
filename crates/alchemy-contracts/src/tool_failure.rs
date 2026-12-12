//! Bounded failure summaries and diagnostics for the proposed tool contract.

use serde::Serialize;
use std::{fmt, io, io::Write};

#[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum FailureCode {
    InvalidInput,
    UnsupportedSchema,
    UnavailableReference,
    Conflict,
    Cancelled,
    Deadline,
    Busy,
    NeedsReview,
    Internal,
}

impl fmt::Display for FailureCode {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        write!(formatter, "{self:?}")
    }
}

impl std::error::Error for FailureCode {}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum Retry {
    CorrectRequest,
    ResolveReference,
    Reconcile,
    Backoff,
    Review,
    None,
}

impl FailureCode {
    fn retry(self) -> Retry {
        match self {
            Self::InvalidInput | Self::UnsupportedSchema => Retry::CorrectRequest,
            Self::UnavailableReference => Retry::ResolveReference,
            Self::Conflict | Self::Cancelled | Self::Deadline => Retry::Reconcile,
            Self::Busy => Retry::Backoff,
            Self::NeedsReview => Retry::Review,
            Self::Internal => Retry::None,
        }
    }
}

#[derive(Serialize)]
pub struct ToolFailure {
    code: FailureCode,
    retry: Retry,
    correlation_id: String,
}

impl ToolFailure {
    /// The host supplies a correlation ID independently of tool arguments.
    pub fn new(code: FailureCode, correlation_id: [u8; 16]) -> Self {
        Self {
            code,
            retry: code.retry(),
            correlation_id: format!("{:032x}", u128::from_be_bytes(correlation_id)),
        }
    }

    /// Export one diagnostic line containing only the typed failure summary.
    pub fn write_event(&self, writer: &mut impl Write) -> io::Result<()> {
        let mut line = serde_json::to_vec(self)?;
        line.push(b'\n');
        writer.write_all(&line)
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    #[test]
    fn exported_failures_match_the_contract_examples() -> Result<(), Box<dyn std::error::Error>> {
        let examples: Value = serde_json::from_str(include_str!(
            "../../../contracts/v1/tool-result-examples.json"
        ))?;
        let expected = examples["errors"]
            .as_array()
            .ok_or("missing error examples")?;
        let codes = [
            FailureCode::InvalidInput,
            FailureCode::UnsupportedSchema,
            FailureCode::UnavailableReference,
            FailureCode::Conflict,
            FailureCode::Busy,
            FailureCode::Cancelled,
            FailureCode::Deadline,
            FailureCode::NeedsReview,
            FailureCode::Internal,
        ];
        assert_eq!(expected.len(), codes.len());
        for (code, example) in codes.into_iter().zip(expected) {
            let failure = ToolFailure::new(code, [0x5a; 16]);
            let mut event = Vec::new();
            failure.write_event(&mut event)?;
            assert!(event.ends_with(b"\n"));
            let decoded: Value = serde_json::from_slice(&event)?;
            assert_eq!(decoded, serde_json::to_value(&failure)?);
            assert_eq!(
                decoded,
                serde_json::json!({
                    "code": example["code"],
                    "retry": example["retry"],
                    "correlation_id": "5a".repeat(16),
                })
            );
        }
        Ok(())
    }
}
