//! Continuous host adapter driver. Transport failures leave the durable job pending.
use perfit_rsi::{parse, runtime::Worker};
use serde_json::{json, Value};
use std::{
    env,
    io::{Read, Write},
    path::Path,
    process::{Command, Stdio},
    thread,
    time::{Duration, Instant},
};

fn exchange(program: &[String], request: &Value) -> Result<Value, String> {
    let mut child = Command::new(&program[0])
        .args(&program[1..])
        .env_remove("RSI_TOKEN")
        .env_remove("RSI_HOST_TOKEN")
        .env_remove("RSI_REVIEW_TOKEN")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .map_err(|e| e.to_string())?;
    let mut input = child.stdin.take().unwrap();
    let mut output = child.stdout.take().unwrap();
    let line = request.to_string();
    let sender = thread::spawn(move || writeln!(input, "{line}"));
    let reader = thread::spawn(move || {
        let mut body = String::new();
        output.read_to_string(&mut body).map(|_| body)
    });
    let deadline = Instant::now() + Duration::from_secs(20);
    loop {
        if let Some(status) = child.try_wait().map_err(|e| e.to_string())? {
            if !status.success() {
                return Err(format!("host adapter exited with {status}"));
            }
            if sender.is_finished() && reader.is_finished() {
                break;
            }
        }
        if Instant::now() >= deadline {
            let _ = child.kill();
            let _ = child.wait();
            return Err("host timeout; awaiting reconciliation".into());
        }
        thread::sleep(Duration::from_millis(10));
    }
    sender
        .join()
        .map_err(|_| "adapter input failed")?
        .map_err(|e| e.to_string())?;
    let body = reader
        .join()
        .map_err(|_| "adapter output failed")?
        .map_err(|e| e.to_string())?;
    parse(&body)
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
    let mut worker = Worker::new(path, &credential, tenant, project, profile)?;
    loop {
        match worker.step(|request| exchange(program, request)) {
            Ok(result) => {
                let state = &result["state"];
                if once || state["phase"] == "stopped" {
                    println!(
                        "{}",
                        json!({"phase":state["phase"],"reason":state["reason"],"next":result["next"]})
                    );
                    return Ok(0);
                }
                if result["next"] == "tick" && state["phase"] != "observe" {
                    continue;
                }
            }
            Err(error) if once => return Err(error),
            Err(error) => eprintln!("{}", json!({"error":error})),
        }
        thread::sleep(Duration::from_secs(1));
    }
}
