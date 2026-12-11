use std::io::{self, Read};
use std::process::ExitCode;

fn main() -> ExitCode {
    let mut bytes = Vec::new();
    let result = io::stdin()
        .lock()
        .take(1_048_577)
        .read_to_end(&mut bytes)
        .map_err(|_| "read_failed")
        .and_then(|_| alchemy_contracts::check_history_envelope(&bytes));
    match result {
        Ok(_) => {
            println!("accept");
            ExitCode::SUCCESS
        }
        Err(code) => {
            eprintln!("{code}");
            ExitCode::FAILURE
        }
    }
}
