use serde::{Deserialize, Deserializer, de};
use std::{collections::HashSet, fmt, io};
use tokio::io::{AsyncBufReadExt, AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt, BufReader};

#[derive(Debug)]
pub enum FrameError {
    Oversized,
    Transport,
}

impl From<io::Error> for FrameError {
    fn from(_: io::Error) -> Self {
        Self::Transport
    }
}

/// Forward complete, strictly valid JSON lines to the SDK without rewriting them.
pub async fn forward(
    reader: impl AsyncRead + Unpin,
    mut writer: impl AsyncWrite + Unpin,
    max_frame_bytes: usize,
) -> Result<(), FrameError> {
    let mut reader = BufReader::new(reader);
    let mut frame = Vec::new();
    loop {
        frame.clear();
        // One byte for the delimiter and one to distinguish an oversized line.
        (&mut reader)
            .take(max_frame_bytes as u64 + 2)
            .read_until(b'\n', &mut frame)
            .await?;
        let line = frame.strip_suffix(b"\n");
        if line.unwrap_or(&frame).len() > max_frame_bytes {
            return Err(FrameError::Oversized);
        }
        let Some(line) = line else {
            // A partial final line is not an MCP message.
            return Ok(());
        };
        let json = line.strip_prefix(b"\xef\xbb\xbf").unwrap_or(line);
        if serde_json::from_slice::<StrictJson>(json).is_ok() {
            writer.write_all(&frame).await?;
        }
    }
}

struct StrictJson;

impl<'de> Deserialize<'de> for StrictJson {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        deserializer.deserialize_any(StrictVisitor)
    }
}

struct StrictVisitor;

impl<'de> de::Visitor<'de> for StrictVisitor {
    type Value = StrictJson;

    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str("JSON without duplicate object keys")
    }

    fn visit_map<A: de::MapAccess<'de>>(self, mut map: A) -> Result<StrictJson, A::Error> {
        let mut keys = HashSet::new();
        while let Some(key) = map.next_key::<String>()? {
            if !keys.insert(key) {
                return Err(de::Error::custom("duplicate object key"));
            }
            map.next_value::<StrictJson>()?;
        }
        Ok(StrictJson)
    }

    fn visit_seq<A: de::SeqAccess<'de>>(self, mut seq: A) -> Result<StrictJson, A::Error> {
        while seq.next_element::<StrictJson>()?.is_some() {}
        Ok(StrictJson)
    }

    fn visit_bool<E: de::Error>(self, _: bool) -> Result<StrictJson, E> {
        Ok(StrictJson)
    }

    fn visit_i64<E: de::Error>(self, _: i64) -> Result<StrictJson, E> {
        Ok(StrictJson)
    }

    fn visit_u64<E: de::Error>(self, _: u64) -> Result<StrictJson, E> {
        Ok(StrictJson)
    }

    fn visit_f64<E: de::Error>(self, _: f64) -> Result<StrictJson, E> {
        Ok(StrictJson)
    }

    fn visit_str<E: de::Error>(self, _: &str) -> Result<StrictJson, E> {
        Ok(StrictJson)
    }

    fn visit_unit<E: de::Error>(self) -> Result<StrictJson, E> {
        Ok(StrictJson)
    }
}
