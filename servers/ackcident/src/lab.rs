use std::{
    fs,
    io::{self, Read},
    os::unix::fs::PermissionsExt,
    path::PathBuf,
    process::{ExitStatus, Stdio},
    time::Duration,
};

use alchemy_contracts::tool_failure::FailureCode;
use serde::Deserialize;
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use tokio::{
    io::{AsyncReadExt, AsyncWriteExt},
    process::Command,
    time::{interval, timeout},
};

pub const DEADLINE_MS: u64 = 30_000;
const JOURNAL_CAP: usize = 8192;
const WORKER_CAP: u64 = 32 * 1024 * 1024;
const ORDER_ID: &str = "order_1";

#[derive(Clone, Copy, Debug, Deserialize, serde::Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Backend {
    Otp,
    Rabbitmq,
}

impl Backend {
    pub fn parse(name: &str) -> Result<Self, FailureCode> {
        match name {
            "otp" => Ok(Self::Otp),
            "rabbitmq" => Ok(Self::Rabbitmq),
            _ => Err(FailureCode::UnavailableReference),
        }
    }
}

#[derive(Clone, Copy, Debug, Deserialize, serde::Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
pub enum Scenario {
    NoFault,
    WorkerCrashBeforeCommit,
    WorkerCrashAfterCommit,
    WorkerCrashAfterAck,
    WorkerCrashBeforeAndAfterCommit,
}

impl Scenario {
    pub const ALL: [Self; 5] = [
        Self::NoFault,
        Self::WorkerCrashBeforeCommit,
        Self::WorkerCrashAfterCommit,
        Self::WorkerCrashAfterAck,
        Self::WorkerCrashBeforeAndAfterCommit,
    ];

    pub fn name(self) -> &'static str {
        match self {
            Self::NoFault => "no_fault",
            Self::WorkerCrashBeforeCommit => "worker_crash_before_commit",
            Self::WorkerCrashAfterCommit => "worker_crash_after_commit",
            Self::WorkerCrashAfterAck => "worker_crash_after_ack",
            Self::WorkerCrashBeforeAndAfterCommit => "worker_crash_before_and_after_commit",
        }
    }

    pub fn attempts(self) -> usize {
        match self {
            Self::NoFault | Self::WorkerCrashAfterAck => 1,
            Self::WorkerCrashBeforeCommit | Self::WorkerCrashAfterCommit => 2,
            Self::WorkerCrashBeforeAndAfterCommit => 3,
        }
    }

    pub fn checkpoints(self) -> &'static [&'static str] {
        match self {
            Self::NoFault => &[],
            Self::WorkerCrashBeforeCommit => &["before_commit"],
            Self::WorkerCrashAfterCommit => &["after_commit"],
            Self::WorkerCrashAfterAck => &["after_ack"],
            Self::WorkerCrashBeforeAndAfterCommit => &["before_commit", "after_commit"],
        }
    }

    pub fn simplifications(self) -> &'static [Self] {
        match self {
            Self::NoFault => &[],
            Self::WorkerCrashBeforeAndAfterCommit => {
                &[Self::WorkerCrashAfterCommit, Self::WorkerCrashBeforeCommit]
            }
            Self::WorkerCrashBeforeCommit
            | Self::WorkerCrashAfterCommit
            | Self::WorkerCrashAfterAck => &[Self::NoFault],
        }
    }

    fn expects_crash(self, attempt: usize) -> bool {
        (1..=self.checkpoints().len()).contains(&attempt)
    }

    fn expected_outcome(self, attempt: usize) -> Outcome {
        if self.checkpoints().get(attempt - 1) == Some(&"before_commit") {
            Outcome::Aborted
        } else {
            Outcome::Committed
        }
    }
}

#[derive(Clone, Debug)]
pub struct Lab {
    worker: PathBuf,
    socket: PathBuf,
    rabbit_port: Option<u16>,
}

enum Termination {
    Exited(ExitStatus),
    Interrupted,
    Deadline,
}

impl Lab {
    pub fn configured(
        worker: PathBuf,
        socket: PathBuf,
        rabbit_port: Option<u16>,
    ) -> Result<Self, FailureCode> {
        let worker = fs::canonicalize(worker).map_err(|_| FailureCode::UnavailableReference)?;
        let socket = fs::canonicalize(socket).map_err(|_| FailureCode::UnavailableReference)?;
        let worker_meta = worker
            .metadata()
            .map_err(|_| FailureCode::UnavailableReference)?;
        let socket_meta = socket
            .metadata()
            .map_err(|_| FailureCode::UnavailableReference)?;
        if !worker_meta.is_file()
            || worker_meta.permissions().mode() & 0o111 == 0
            || worker_meta.len() > WORKER_CAP
            || !socket_meta.is_dir()
            || socket_meta.permissions().mode() & 0o077 != 0
        {
            return Err(FailureCode::UnavailableReference);
        }
        Ok(Self {
            worker,
            socket,
            rabbit_port,
        })
    }

    pub fn available(&self, backend: Backend) -> bool {
        use std::os::unix::fs::FileTypeExt;
        (backend == Backend::Otp || self.rabbit_port.is_some())
            && fs::symlink_metadata(self.socket.join(".s.PGSQL.5432"))
                .is_ok_and(|metadata| metadata.file_type().is_socket())
    }

    pub fn worker_hash(&self, backend: Backend) -> Result<String, FailureCode> {
        if !self.available(backend) {
            return Err(FailureCode::UnavailableReference);
        }
        let file = fs::File::open(&self.worker).map_err(|_| FailureCode::UnavailableReference)?;
        let mut file = file.take(WORKER_CAP + 1);
        let mut digest = Sha256::new();
        let mut buffer = [0; 16 * 1024];
        loop {
            let size = file
                .read(&mut buffer)
                .map_err(|_| FailureCode::UnavailableReference)?;
            if size == 0 {
                break;
            }
            digest.update(&buffer[..size]);
        }
        if file.limit() == 0 {
            return Err(FailureCode::UnavailableReference);
        }
        Ok(crate::recipe::digest_hex(digest.finalize().into()))
    }

    pub async fn run(
        &self,
        id: &str,
        scenario: Scenario,
        variant: &str,
        backend: Backend,
        cancelled: &dyn Fn() -> bool,
    ) -> Observation {
        let mut journal = Vec::new();
        let (status, cleanup_failed) = if cancelled() {
            (Termination::Interrupted, false)
        } else {
            self.collect(id, scenario, variant, backend, &mut journal, cancelled)
                .await
        };
        let mut observation = Observation::decode(
            &journal,
            scenario,
            matches!(status, Termination::Exited(status) if status.success()),
        );
        observation.deadline = matches!(status, Termination::Deadline);
        observation.diagnostics.cleanup_failure |= cleanup_failed;
        observation
    }

    async fn collect(
        &self,
        id: &str,
        scenario: Scenario,
        variant: &str,
        backend: Backend,
        journal: &mut Vec<u8>,
        cancelled: &dyn Fn() -> bool,
    ) -> (Termination, bool) {
        let mut command = Command::new(&self.worker);
        command
            .env_clear()
            .env(
                "PATH",
                std::env::var_os("PATH").unwrap_or_else(|| "/usr/bin:/bin".into()),
            )
            .env("LC_ALL", "C.UTF-8")
            .env("ERL_FLAGS", "+S 2:2 +SDcpu 1 +SDio 1 +A 2")
            .arg("--lease-stdin")
            .arg(&self.socket)
            .args([id, scenario.name(), variant])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::null())
            .kill_on_drop(true);
        if backend == Backend::Rabbitmq {
            let Some(port) = self.rabbit_port else {
                return (Termination::Interrupted, false);
            };
            command.arg("rabbitmq").arg(port.to_string());
        }
        let Ok(mut child) = command.spawn() else {
            return (Termination::Interrupted, false);
        };
        let (Some(mut lease), Some(stdout)) = (child.stdin.take(), child.stdout.take()) else {
            let cleanup_failed = child.kill().await.is_err();
            return (Termination::Interrupted, cleanup_failed);
        };
        let mut stdout = stdout.take(JOURNAL_CAP as u64 + 1);
        let work = timeout(Duration::from_millis(DEADLINE_MS), async {
            lease.write_all(&[1]).await?;
            stdout.read_to_end(journal).await?;
            if journal.len() > JOURNAL_CAP {
                return Ok::<_, io::Error>(Termination::Interrupted);
            }
            child.wait().await.map(Termination::Exited)
        });
        let stop = async {
            let mut check = interval(Duration::from_millis(25));
            loop {
                check.tick().await;
                if cancelled() {
                    break;
                }
            }
        };
        let status = tokio::select! {
            biased;
            _ = stop => Termination::Interrupted,
            result = work => match result {
                Ok(Ok(status)) => status,
                Ok(Err(_)) => Termination::Interrupted,
                Err(_) => Termination::Deadline,
            },
        };
        let cleanup_failed = if matches!(status, Termination::Exited(_)) {
            false
        } else {
            drop(lease);
            child.kill().await.is_err()
        };
        (status, cleanup_failed)
    }
}

#[derive(Debug, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
enum Frame {
    Attempt {
        attempt: u8,
        outcome: Outcome,
        delta: Option<u8>,
        crashed: bool,
    },
    Finished {
        acknowledged: bool,
    },
    CleanupFailed,
    UnexpectedDelivery,
}

#[derive(Clone, Copy, Debug, Deserialize, serde::Serialize, PartialEq, Eq)]
#[serde(rename_all = "snake_case")]
enum Outcome {
    Committed,
    Aborted,
    Unknown,
}

struct Attempt {
    outcome: Outcome,
    delta: Option<u8>,
    crashed: bool,
}

pub struct Observation {
    attempts: Vec<Attempt>,
    pub complete: bool,
    pub deadline: bool,
    pub diagnostics: Diagnostics,
}

#[derive(Default)]
pub struct Diagnostics {
    pub reconciliation_error: bool,
    pub unexpected_retry: bool,
    pub cleanup_failure: bool,
}

impl Observation {
    pub fn decode(journal: &[u8], scenario: Scenario, exited_cleanly: bool) -> Self {
        let mut attempts = Vec::new();
        let mut finished = None;
        let mut intact = journal.len() <= JOURNAL_CAP;
        let mut diagnostics = Diagnostics::default();
        for line in journal.split_inclusive(|byte| *byte == b'\n') {
            if !line.ends_with(b"\n") || finished.is_some() {
                intact = false;
                break;
            }
            match serde_json::from_slice(line) {
                Ok(Frame::Attempt { attempt, .. })
                    if usize::from(attempt) != attempts.len() + 1
                        || usize::from(attempt) > scenario.attempts() =>
                {
                    diagnostics.unexpected_retry = true;
                    intact = false;
                    break;
                }
                Ok(Frame::Attempt {
                    attempt,
                    outcome,
                    delta,
                    crashed,
                }) if (!crashed || scenario.expects_crash(usize::from(attempt)))
                    && matches!(
                        (outcome, delta),
                        (Outcome::Committed, Some(0 | 1))
                            | (Outcome::Aborted, Some(0))
                            | (Outcome::Unknown, None)
                    ) =>
                {
                    diagnostics.reconciliation_error |= outcome == Outcome::Unknown;
                    attempts.push(Attempt {
                        outcome,
                        delta,
                        crashed,
                    });
                }
                Ok(Frame::Finished { acknowledged }) => finished = Some(acknowledged),
                Ok(Frame::CleanupFailed) => diagnostics.cleanup_failure = true,
                Ok(Frame::UnexpectedDelivery) => diagnostics.unexpected_retry = true,
                _ => {
                    intact = false;
                    break;
                }
            }
        }
        let complete = intact
            && exited_cleanly
            && !diagnostics.unexpected_retry
            && !diagnostics.cleanup_failure
            && finished == Some(true)
            && attempts.len() == scenario.attempts()
            && attempts.iter().enumerate().all(|(index, attempt)| {
                attempt.outcome == scenario.expected_outcome(index + 1)
                    && attempt.crashed == scenario.expects_crash(index + 1)
            });
        Self {
            attempts,
            complete,
            deadline: false,
            diagnostics,
        }
    }

    pub fn attempt_count(&self) -> usize {
        self.attempts.len()
    }

    pub fn history(&self, run: &str, id: &str) -> Value {
        let operations: Vec<_> = self
            .attempts
            .iter()
            .enumerate()
            .map(|(index, attempt)| {
                let number = index + 1;
                json!({
                    "op_id": format!("op_{number}"),
                    "client_id": format!("worker_{number}"),
                    "key": ORDER_ID,
                    "action": "reserve",
                    "start_tick": 2 * index + 1,
                    "end_tick": 2 * index + 2,
                    "outcome": attempt.outcome,
                    "result": attempt.delta,
                })
            })
            .collect();
        json!({
            "schema_version": 1, "kind": "history", "artifact_id": id, "run_id": run,
            "producer": "ackcident",
            "payload": {"model": "reservation_once_v1", "complete": self.complete, "operations": operations},
        })
    }

    pub fn trace(&self, run: &str, id: &str) -> Option<Value> {
        let mut events = Vec::new();
        let mut add = |number, event| {
            events.push(json!({
                "seq": events.len() + 1, "event": event, "operation_id": ORDER_ID, "attempt": number,
            }));
        };
        for (index, attempt) in self.attempts.iter().enumerate() {
            let number = index + 1;
            if index > 0 {
                add(number, "redelivered");
            }
            if let (Outcome::Committed, Some(delta)) = (attempt.outcome, attempt.delta) {
                add(
                    number,
                    if delta == 1 {
                        "committed"
                    } else {
                        "deduplicated"
                    },
                );
            }
            if attempt.crashed {
                add(number, "worker_crashed");
            }
        }
        (!events.is_empty()).then(|| {
            json!({
                "schema_version": 1, "kind": "failure_trace", "artifact_id": id, "run_id": run,
                "producer": "ackcident", "payload": {"events": events},
            })
        })
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn an_interrupted_recorder_preserves_the_observed_attempt()
    -> Result<(), Box<dyn std::error::Error>> {
        let first =
            br#"{"type":"attempt","attempt":1,"outcome":"committed","delta":1,"crashed":true}"#;
        let journal = [first.as_slice(), b"\n{\"type\":\"finished\""].concat();
        let observed = Observation::decode(&journal, Scenario::WorkerCrashAfterCommit, false);
        assert_eq!(observed.attempt_count(), 1);
        assert!(!observed.complete);
        let history = serde_json::to_vec(&observed.history("run_test", "history_test"))?;
        let (_, verdict) = alchemy_contracts::check_history_envelope(&history)?;
        assert_eq!(
            (verdict.verdict, verdict.reason),
            ("inconclusive", "incomplete_history")
        );
        let trace = observed
            .trace("run_test", "trace_test")
            .ok_or("missing trace")?;
        alchemy_contracts::check_failure_trace_envelope(&serde_json::to_vec(&trace)?)?;
        assert_eq!(trace["payload"]["events"][0]["event"], "committed");
        assert_eq!(trace["payload"]["events"][1]["event"], "worker_crashed");
        Ok(())
    }
}
