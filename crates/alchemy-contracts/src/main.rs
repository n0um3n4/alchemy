//! Read one synthetic history payload from stdin and emit one verdict payload.
use std::io::{self, Read};
fn run() -> Result<(), &'static str> {
    let mut input = Vec::new();
    io::stdin()
        .lock()
        .take(1_048_577)
        .read_to_end(&mut input)
        .map_err(|_| "read_failed")?;
    let v = alchemy_contracts::check(&input)?;
    serde_json::to_writer(io::stdout().lock(), &v).map_err(|_| "write_failed")
}
fn main() -> std::process::ExitCode {
    match run() {
        Ok(()) => std::process::ExitCode::SUCCESS,
        Err(code) => {
            eprintln!("{code}");
            std::process::ExitCode::FAILURE
        }
    }
}
