use alchemy_contracts::tool_failure::{FailureCode, ToolFailure};
use alchemy_request_ledger_probe::{Admission, Ledger, Reservation, Scope};
use rusqlite::Connection;
use std::{error::Error, path::Path, sync::Barrier, thread};
use tempfile::tempdir;

const SCOPE: Scope<'_> = Scope {
    workspace: "lab",
    actor: "worker",
    profile_revision: 1,
};
const INPUT: Reservation<'_> = Reservation {
    request_key: "req_1",
    order_id: "order_1",
    units: 2,
};
const SENTINEL: &str = "alchemy_m0_3_dummy_secret";

fn counts(path: &Path) -> rusqlite::Result<(u32, u32)> {
    Connection::open(path)?.query_row(
        "SELECT (SELECT COUNT(*) FROM reservation_effects), (SELECT COUNT(*) FROM reservation_requests)",
        [],
        |row| Ok((row.get(0)?, row.get(1)?)),
    )
}

#[test]
fn lost_reply_replays_after_reopen_and_changed_input_conflicts() -> Result<(), Box<dyn Error>> {
    let temp = tempdir()?;
    let path = temp.path().join("ledger.sqlite");
    let input = Reservation {
        order_id: SENTINEL,
        ..INPUT
    };
    let mut ledger = Ledger::open(&path, 1)?;
    // A client never observes the first committed response.
    let _discarded_reply = ledger.reserve(SCOPE, input, 100)?;
    drop(ledger);
    assert_eq!(counts(&path)?, (1, 1));

    let mut reopened = Ledger::open(&path, 1)?;
    assert_eq!(reopened.reserve(SCOPE, input, 101)?, Admission::Replayed(1));
    let changed = Reservation { units: 3, ..input };
    let failure = reopened
        .reserve(SCOPE, changed, 102)
        .err()
        .ok_or("expected conflict")?;
    assert_eq!(failure, FailureCode::Conflict);
    assert_eq!(counts(&path)?, (1, 1));
    let units: u16 =
        Connection::open(&path)?.query_row("SELECT units FROM reservation_effects", [], |row| {
            row.get(0)
        })?;
    assert_eq!(units, input.units);

    let mut event = Vec::new();
    ToolFailure::new(failure, [0x5a; 16]).write_event(&mut event)?;
    assert_eq!(
        serde_json::from_slice::<serde_json::Value>(&event)?,
        serde_json::json!({"code": "conflict", "retry": "reconcile", "correlation_id": "5a".repeat(16)})
    );
    drop(reopened);
    assert!(!String::from_utf8_lossy(&std::fs::read(&path)?).contains(SENTINEL));
    Ok(())
}

#[test]
fn bindings_and_expiry_preserve_the_original_key() -> Result<(), Box<dyn Error>> {
    let temp = tempdir()?;
    let path = temp.path().join("ledger.sqlite");
    let mut ledger = Ledger::open(&path, 4)?;
    assert_eq!(ledger.reserve(SCOPE, INPUT, 100)?, Admission::Committed(1));
    for scope in [
        Scope {
            workspace: "other",
            ..SCOPE
        },
        Scope {
            actor: "other",
            ..SCOPE
        },
        Scope {
            profile_revision: 2,
            ..SCOPE
        },
    ] {
        assert!(matches!(
            ledger.reserve(scope, INPUT, 100)?,
            Admission::Committed(_)
        ));
    }
    let expired_at = 100 + 7 * 24 * 60 * 60;
    assert_eq!(
        ledger.reserve(SCOPE, INPUT, expired_at - 1)?,
        Admission::Replayed(1)
    );
    assert_eq!(
        ledger.reserve(SCOPE, INPUT, expired_at),
        Err(FailureCode::UnavailableReference)
    );
    assert_eq!(
        ledger.reserve(
            SCOPE,
            Reservation {
                request_key: "req_new",
                ..INPUT
            },
            expired_at,
        ),
        Err(FailureCode::Busy)
    );
    assert_eq!(counts(&path)?, (4, 4));
    Ok(())
}

#[test]
fn a_failed_ledger_insert_rolls_back_the_effect() -> Result<(), Box<dyn Error>> {
    let temp = tempdir()?;
    let path = temp.path().join("ledger.sqlite");
    let mut ledger = Ledger::open(&path, 1)?;
    let fixture = Connection::open(&path)?;
    fixture.execute_batch(
        "CREATE TRIGGER fail_key BEFORE INSERT ON reservation_requests
         BEGIN SELECT RAISE(ABORT, 'synthetic write failure'); END;",
    )?;
    assert_eq!(
        ledger.reserve(SCOPE, INPUT, 100),
        Err(FailureCode::Internal)
    );
    assert_eq!(counts(&path)?, (0, 0));
    fixture.execute_batch("DROP TRIGGER fail_key")?;
    assert_eq!(ledger.reserve(SCOPE, INPUT, 100)?, Admission::Committed(1));
    assert_eq!(counts(&path)?, (1, 1));
    Ok(())
}

#[test]
fn racing_retries_commit_one_effect() -> Result<(), Box<dyn Error>> {
    let temp = tempdir()?;
    let path = temp.path().join("ledger.sqlite");
    let mut first = Ledger::open(&path, 1)?;
    let mut second = Ledger::open(&path, 1)?;
    let start = Barrier::new(2);
    thread::scope(|threads| -> Result<(), Box<dyn Error>> {
        let contender = threads.spawn(|| {
            start.wait();
            first.reserve(SCOPE, INPUT, 100)
        });
        start.wait();
        let other = second.reserve(SCOPE, INPUT, 100)?;
        let outcome = contender.join().map_err(|_| "contender panicked")??;
        assert!(matches!(
            (outcome, other),
            (Admission::Committed(1), Admission::Replayed(1))
                | (Admission::Replayed(1), Admission::Committed(1))
        ));
        Ok(())
    })?;
    assert_eq!(counts(&path)?, (1, 1));
    Ok(())
}
