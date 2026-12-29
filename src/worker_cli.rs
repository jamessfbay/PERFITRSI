//! Continuous host adapter driver. Transport failures leave the durable job pending.
use perfit_rsi::{parse, runtime::Worker};
use serde_json::{json, Value};
use std::{
    env,
    io::Write,
    path::Path,
    process::{Command, Stdio},
    sync::atomic::{AtomicBool, Ordering},
    thread,
    time::{Duration, Instant},
};

static STOP: AtomicBool = AtomicBool::new(false);
#[cfg(unix)]
extern "C" fn stop(_: libc::c_int) {
    STOP.store(true, Ordering::Relaxed);
}

fn setting(name: &str, default: u64, max: u64) -> Result<u64, String> {
    match env::var(name) {
        Ok(s) => s
            .parse()
            .ok()
            .filter(|v| (1..=max).contains(v))
            .ok_or_else(|| format!("invalid {name}")),
        Err(_) => Ok(default),
    }
}

fn exchange(program: &[String], request: &Value, timeout: u64) -> Result<Value, String> {
    let mut command = Command::new(&program[0]);
    command
        .args(&program[1..])
        .env_clear()
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::null());
    #[cfg(windows)]
    if let Some(root) = env::var_os("SystemRoot") {
        command.env("SystemRoot", root);
    }
    for key in env::var("RSI_ADAPTER_ENV")
        .unwrap_or_default()
        .split(',')
        .filter(|s| !s.is_empty())
    {
        if key.to_ascii_uppercase().starts_with("RSI_")
            || !key.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_')
        {
            return Err("invalid adapter environment allowlist".into());
        }
        if let Some(value) = env::var_os(key) {
            command.env(key, value);
        }
    }
    #[cfg(unix)]
    {
        use std::os::unix::process::CommandExt;
        command.process_group(0);
    }
    let mut child = command.spawn().map_err(|e| e.to_string())?;
    let mut input = child.stdin.take().unwrap();
    let output = child.stdout.take().unwrap();
    let line = request.to_string();
    let sender = thread::spawn(move || writeln!(input, "{line}"));
    let reader = thread::spawn(move || super::bounded(output));
    let deadline = Instant::now() + Duration::from_secs(timeout);
    loop {
        let status = child.try_wait().map_err(|e| e.to_string())?;
        let failed = status.is_some_and(|s| !s.success());
        if failed || Instant::now() >= deadline || STOP.load(Ordering::Relaxed) {
            #[cfg(unix)]
            // SAFETY: this adapter was started as the leader of a new process group.
            unsafe {
                libc::killpg(child.id() as libc::pid_t, libc::SIGKILL);
            }
            let _ = child.kill();
            let _ = child.wait();
            return Err(if failed {
                "host adapter exited unsuccessfully"
            } else {
                "host timeout or shutdown, awaiting reconciliation"
            }
            .into());
        }
        if status.is_some() && sender.is_finished() && reader.is_finished() {
            break;
        }
        thread::sleep(Duration::from_millis(10));
    }
    sender
        .join()
        .map_err(|_| "adapter input failed")?
        .map_err(|e| e.to_string())?;
    parse(&reader.join().map_err(|_| "adapter output failed")??)
}

pub fn run(args: &[String]) -> Result<u8, String> {
    let once = args.first().is_some_and(|s| s == "--once");
    let args = &args[usize::from(once)..];
    let [path, tenant, project, profile, program @ ..] = args else {
        return Err(super::HELP.into());
    };
    if program.is_empty()
        || !Path::new(&program[0]).is_absolute()
        || !Path::new(&program[0]).is_file()
    {
        return Err("expected absolute path to adapter executable".into());
    }
    let credential = env::var("RSI_TOKEN").map_err(|_| "missing RSI_TOKEN")?;
    let timeout = setting("RSI_ADAPTER_TIMEOUT", 20, 3500)?;
    let poll = setting("RSI_POLL_MS", 1000, 60000)?;
    let mut worker = if project == "--legacy" {
        Worker::legacy(path, &credential, tenant, profile)?
    } else {
        Worker::new(path, &credential, tenant, project, profile)?
    };
    worker.set_lease_seconds(timeout + 10)?;
    #[cfg(unix)]
    // SAFETY: the process-wide handler only sets a lock-free atomic flag.
    unsafe {
        for sig in [libc::SIGINT, libc::SIGTERM] {
            libc::signal(sig, stop as *const () as libc::sighandler_t);
        }
    }
    let mut failures = 0u32;
    while !STOP.load(Ordering::Relaxed) {
        let delay = match worker.step(|request| exchange(program, request, timeout)) {
            Ok(result) => {
                failures = 0;
                let state = &result["state"];
                if once || state["phase"] == "stopped" || state["escalated"] == true {
                    println!(
                        "{}",
                        json!({"phase":state["phase"],"reason":state["reason"],"next":result["next"]})
                    );
                    return Ok(if state["escalated"] == true { 5 } else { 0 });
                }
                if result["next"] == "tick" && state["phase"] != "observe" {
                    continue;
                }
                poll
            }
            Err(error) if once => return Err(error),
            Err(error) => {
                failures = (failures + 1).min(6);
                let mut b = [0u8; 1];
                let _ = getrandom::getrandom(&mut b);
                let delay = (poll * (1 << failures)).min(60000) + b[0] as u64;
                eprintln!("{}", json!({"error":error,"retry_ms":delay}));
                delay
            }
        };
        let until = Instant::now() + Duration::from_millis(delay);
        while Instant::now() < until && !STOP.load(Ordering::Relaxed) {
            thread::sleep(
                until
                    .saturating_duration_since(Instant::now())
                    .min(Duration::from_millis(100)),
            );
        }
    }
    Ok(0)
}
