use std::{
    fs::{self, File, OpenOptions},
    io::{self, Read, Write},
    os::unix::fs::OpenOptionsExt,
    path::{Path, PathBuf},
};

use alchemy_contracts::tool_failure::FailureCode;
use alchemy_mcp::{private_directory, valid_id};
use rustix::fs::{FlockOperation, Mode, OFlags, flock, open};
use rustix::io::Errno;
use serde::{Serialize, de::DeserializeOwned};

use crate::digest;

const MAX_RECORD_BYTES: usize = 2 * 1024 * 1024;
const MAX_SNAPSHOT_BYTES: usize = 32 * 1024 * 1024;

pub struct Store {
    directory: PathBuf,
}

#[derive(Clone, Copy)]
pub enum Kind {
    Snapshot,
    Diff,
    Report,
    History,
}

impl Kind {
    pub fn max_bytes(self) -> usize {
        match self {
            Self::Snapshot => MAX_SNAPSHOT_BYTES,
            Self::Diff | Self::Report | Self::History => MAX_RECORD_BYTES,
        }
    }

    fn prefix(self) -> &'static str {
        match self {
            Self::Snapshot => "snapshot",
            Self::Diff => "diff",
            Self::Report => "report",
            Self::History => "history",
        }
    }
}

impl Store {
    pub fn open(root: &Path, workspace: &str) -> Result<Self, FailureCode> {
        if !valid_id(workspace) {
            return Err(FailureCode::InvalidInput);
        }
        Ok(Self {
            directory: private_directory(&private_directory(root)?.join(workspace))?,
        })
    }

    fn name(&self, kind: Kind, id: &str) -> Result<PathBuf, FailureCode> {
        if !valid_id(id) {
            return Err(FailureCode::InvalidInput);
        }
        Ok(self.directory.join(format!("{}_{id}.data", kind.prefix())))
    }

    pub fn put(&self, kind: Kind, id: &str, value: &impl Serialize) -> Result<(), FailureCode> {
        let final_name = self.name(kind, id)?;
        let bytes = serde_json::to_vec(value).map_err(|_| FailureCode::Internal)?;
        if bytes.len() > kind.max_bytes() {
            return Err(FailureCode::Busy);
        }
        let digest = digest(&bytes);
        let lock = open(
            self.directory.join(".publish.lock"),
            OFlags::RDWR | OFlags::CREATE | OFlags::NOFOLLOW | OFlags::CLOEXEC,
            Mode::RUSR | Mode::WUSR,
        )
        .map_err(|_| FailureCode::Internal)?;
        flock(&lock, FlockOperation::NonBlockingLockExclusive).map_err(|error| {
            if error == Errno::WOULDBLOCK {
                FailureCode::Busy
            } else {
                FailureCode::Internal
            }
        })?;
        let staged = self.directory.join(".publishing");
        match fs::remove_file(&staged) {
            Ok(()) => {}
            Err(error) if error.kind() == io::ErrorKind::NotFound => {}
            Err(_) => return Err(FailureCode::Internal),
        }
        let mut output = OpenOptions::new()
            .create_new(true)
            .write(true)
            .mode(0o600)
            .open(&staged)
            .map_err(|_| FailureCode::Internal)?;
        let result = (|| {
            writeln!(output, "{digest}")?;
            output.write_all(&bytes)?;
            output.sync_all()?;
            fs::hard_link(&staged, final_name)?;
            File::open(&self.directory)?.sync_all()
        })();
        let _ = fs::remove_file(&staged);
        result.map_err(|error: io::Error| {
            if error.kind() == io::ErrorKind::AlreadyExists {
                FailureCode::Conflict
            } else {
                FailureCode::Internal
            }
        })
    }

    pub fn get<T: DeserializeOwned>(&self, kind: Kind, id: &str) -> Result<T, FailureCode> {
        let path = self.name(kind, id)?;
        let mut file = Vec::new();
        let source = open(
            path,
            OFlags::RDONLY | OFlags::CLOEXEC | OFlags::NOFOLLOW | OFlags::NONBLOCK,
            Mode::empty(),
        )
        .map(File::from)
        .map_err(|_| FailureCode::UnavailableReference)?;
        if !source.metadata().is_ok_and(|metadata| metadata.is_file()) {
            return Err(FailureCode::UnavailableReference);
        }
        let max_bytes = kind.max_bytes();
        source
            .take(max_bytes as u64 + 66)
            .read_to_end(&mut file)
            .map_err(|_| FailureCode::UnavailableReference)?;
        let boundary = file
            .iter()
            .position(|byte| *byte == b'\n')
            .ok_or(FailureCode::UnavailableReference)?;
        let payload = &file[boundary + 1..];
        if boundary != 64
            || payload.len() > max_bytes
            || &file[..boundary] != digest(payload).as_bytes()
        {
            return Err(FailureCode::UnavailableReference);
        }
        serde_json::from_slice(payload).map_err(|_| FailureCode::UnavailableReference)
    }
}
