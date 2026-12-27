use serde_json::Value;
use std::io::Write;
use std::process::{Command, Stdio};

#[test]
fn standalone_binary_passes_its_known_answers() {
    let out = Command::new(env!("CARGO_BIN_EXE_rsi"))
        .arg("self-test")
        .env_clear()
        .output()
        .unwrap();
    assert!(out.status.success());
    let result: Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(result["total"], 28);
    assert_eq!(result["passed"], result["total"]);
}

#[test]
fn interval_requires_valid_counts_and_reports_only_diagnostics() {
    for args in [
        ["0", "0", "0"],
        ["30", "20", "11"],
        ["9007199254740993", "0", "0"],
    ] {
        let out = Command::new(env!("CARGO_BIN_EXE_rsi"))
            .arg("interval")
            .args(args)
            .output()
            .unwrap();
        assert_eq!(out.status.code(), Some(2));
    }
    let out = Command::new(env!("CARGO_BIN_EXE_rsi"))
        .args(["interval", "500", "44", "16"])
        .output()
        .unwrap();
    assert!(out.status.success());
    let r: Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(r["role"], "descriptive_only");
    assert!(r["lower"].as_f64().unwrap() > 0.0);
    assert!(r.get("verdict").is_none());
}

#[test]
fn invalid_stdin_has_json_diagnostic_and_no_verdict() {
    let mut child = Command::new(env!("CARGO_BIN_EXE_rsi"))
        .args(["evaluate", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(br#"{"key":1,"key":2}"#)
        .unwrap();
    let out = child.wait_with_output().unwrap();
    assert_eq!(out.status.code(), Some(2));
    assert!(out.stdout.is_empty());
    let message: Value = serde_json::from_slice(&out.stderr).unwrap();
    assert!(message["error"].as_str().unwrap().contains("duplicate"));
}
