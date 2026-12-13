use std::{cell::Cell, env, fs, sync::Barrier, thread, time::Instant};

use super::*;

#[test]
#[ignore = "runs with the Paradox reference workload"]
fn cancel_during_expansion() -> Result<(), String> {
    let directory = env::var_os("ALCHEMY_PARADOX_CANCEL_DIRECTORY")
        .map(PathBuf::from)
        .ok_or("missing cancellation workload directory")?;
    let describe = |error: FailureCode| format!("{error:?}");
    let paradox = Paradox::open(&directory.join("state"), "lab").map_err(describe)?;
    let imported = paradox
        .import(&directory.join("history.json"))
        .map_err(describe)?;
    let history_id = imported["history_id"]
        .as_str()
        .ok_or("missing imported history ID")?;
    paradox.access(history_id, true).map_err(describe)?;
    let build = "0".repeat(64);
    let mut samples = Vec::with_capacity(100);
    let barrier = Barrier::new(4);
    for _ in 0..25 {
        thread::scope(|scope| {
            let mut workers = Vec::with_capacity(4);
            for _ in 0..4 {
                workers.push(scope.spawn(|| -> Result<_, String> {
                    let polls = Cell::new(0);
                    let triggered = Cell::new(None);
                    let cancelled = || {
                        polls.set(polls.get() + 1);
                        // The first two checks precede the bounded register traversal.
                        if polls.get() == 4_096 {
                            triggered.set(Some(Instant::now()));
                        }
                        triggered.get().is_some()
                    };
                    let args = JsonObject::from_iter([("history_id".into(), json!(history_id))]);
                    barrier.wait();
                    let outcome = paradox.dispatch("paradox_check", args, &build, &cancelled);
                    let elapsed = triggered
                        .get()
                        .ok_or("the traversal completed before cancellation")?
                        .elapsed();
                    assert!(
                        matches!(outcome, Err(FailureCode::Cancelled)),
                        "{outcome:?}"
                    );
                    Ok(elapsed.as_secs_f64() * 1_000.0)
                }));
            }
            for worker in workers {
                samples.push(
                    worker
                        .join()
                        .map_err(|_| "cancellation worker panicked")??,
                );
            }
            Ok::<_, String>(())
        })?;
        assert_eq!(paradox.permits.available_permits(), 4);
    }
    let status = fs::read_to_string("/proc/self/status").map_err(|error| error.to_string())?;
    let rss: u64 = status
        .lines()
        .find_map(|line| line.strip_prefix("VmHWM:"))
        .and_then(|line| line.split_whitespace().next())
        .and_then(|value| value.parse().ok())
        .ok_or("missing cancellation worker RSS")?;
    let report = json!({
        "samples_ms": samples, "peak_rss_kib": rss,
        "active_permits_after_waves": 4 - paradox.permits.available_permits(),
        "callback_poll": 4096, "concurrency": 4
    });
    fs::write(directory.join("observations.json"), report.to_string())
        .map_err(|error| error.to_string())?;
    Ok(())
}

#[test]
#[ignore = "stopped by the disposable publication crash drill"]
fn pause_before_verdict_commit() -> Result<(), String> {
    use std::io::Write;

    let state = env::var_os("ALCHEMY_PARADOX_RESTART_STATE")
        .map(PathBuf::from)
        .ok_or("missing publication state directory")?;
    let paradox = Paradox::open(&state, "lab").map_err(|error| format!("{error:?}"))?;
    let polls = Cell::new(0);
    let cancelled = || {
        polls.set(polls.get() + 1);
        // The third poll is after the verdict, timing, and charges were inserted.
        if polls.get() == 3 {
            println!("verdict_transaction_staged");
            let _ = std::io::stdout().flush();
            loop {
                thread::park();
            }
        }
        false
    };
    let args = JsonObject::from_iter([("history_id".into(), json!("history_reservation_0"))]);
    let result = paradox.dispatch("paradox_check", args, &"0".repeat(64), &cancelled);
    Err(format!(
        "publication returned before the drill stopped it: {result:?}"
    ))
}
