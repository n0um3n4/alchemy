use alchemy_contracts::tool_failure::FailureCode;
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};

use crate::lab::{Backend, Scenario};

pub const REVISION: &str = "reservation_boundaries_v2";
const RECIPE_SCHEMA: u8 = 1;

#[derive(Clone, Copy, Deserialize, Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Variant {
    Naive,
    Idempotent,
}

impl Variant {
    pub fn name(self) -> &'static str {
        match self {
            Self::Naive => "naive",
            Self::Idempotent => "idempotent",
        }
    }
}

#[derive(Clone, Copy, Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Schedule {
    pub scenario: Scenario,
    pub variant: Variant,
    pub seed: u32,
    pub backend: Backend,
}

impl Schedule {
    pub fn fingerprint(self, replay_of: Option<&str>) -> Result<[u8; 32], FailureCode> {
        let normalized = match replay_of {
            Some(id) => serde_json::to_vec(&("replay_reservation_v1", id, self)),
            // Preserve the admission identity used by journals created in M2.
            None => serde_json::to_vec(&(
                "otp_reservations_v1",
                self.scenario,
                self.variant,
                self.seed,
                self.backend,
            )),
        }
        .map_err(|_| FailureCode::Internal)?;
        Ok(Sha256::digest(normalized).into())
    }

    fn fixture(self) -> String {
        let description = format!(
            "inventory_reservation_v1\norder_1\n{REVISION}\n{}\n",
            self.scenario.name(),
        );
        digest(&description.into_bytes())
    }

    pub fn reduction_fingerprint(source: &str) -> Result<[u8; 32], FailureCode> {
        let bytes = serde_json::to_vec(&("reduce_reservation_v1", source))
            .map_err(|_| FailureCode::Internal)?;
        Ok(Sha256::digest(bytes).into())
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Recipe {
    schema_version: u8,
    revision: String,
    fixture_sha256: String,
    pub worker_sha256: String,
    pub replay_of: Option<String>,
    pub schedule: Schedule,
}

impl Recipe {
    pub fn pin(schedule: Schedule, worker_sha256: String) -> Self {
        Self {
            schema_version: RECIPE_SCHEMA,
            revision: REVISION.into(),
            fixture_sha256: schedule.fixture(),
            worker_sha256,
            replay_of: None,
            schedule,
        }
    }

    pub fn verify(&self, current_worker: &str) -> Result<(), FailureCode> {
        if self.schema_version != RECIPE_SCHEMA
            || self.revision != REVISION
            || self.fixture_sha256 != self.schedule.fixture()
            || self.worker_sha256 != current_worker
        {
            return Err(FailureCode::UnsupportedSchema);
        }
        Ok(())
    }

    pub fn regression(&self) -> Result<Regression, FailureCode> {
        self.verify(&self.worker_sha256)?;
        let schedule = self.schedule;
        Ok(Regression {
            scenario: schedule.scenario,
            scenario_revision: self.revision.clone(),
            backend: schedule.backend,
            seed: schedule.seed,
            fixture_sha256: self.fixture_sha256.clone(),
            retained_steps: schedule
                .scenario
                .checkpoints()
                .iter()
                .map(|step| (*step).to_owned())
                .collect(),
            variant: Variant::Idempotent,
            expected_effects: 1,
        })
    }
}

#[derive(Deserialize, Serialize)]
#[serde(deny_unknown_fields)]
pub struct Regression {
    scenario: Scenario,
    scenario_revision: String,
    backend: Backend,
    seed: u32,
    fixture_sha256: String,
    retained_steps: Vec<String>,
    variant: Variant,
    expected_effects: u32,
}

impl Regression {
    pub fn schedule(&self) -> Result<Schedule, FailureCode> {
        let schedule = Schedule {
            scenario: self.scenario,
            variant: self.variant,
            seed: self.seed,
            backend: self.backend,
        };
        if self.scenario_revision != REVISION
            || self.fixture_sha256 != schedule.fixture()
            || self.retained_steps != self.scenario.checkpoints()
            || self.variant != Variant::Idempotent
            || self.expected_effects != 1
        {
            return Err(FailureCode::UnsupportedSchema);
        }
        Ok(schedule)
    }
}

fn digest(bytes: &[u8]) -> String {
    digest_hex(Sha256::digest(bytes).into())
}

pub fn digest_hex(digest: [u8; 32]) -> String {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut result = String::with_capacity(64);
    for byte in digest {
        result.push(char::from(HEX[usize::from(byte >> 4)]));
        result.push(char::from(HEX[usize::from(byte & 15)]));
    }
    result
}
