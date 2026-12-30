mod search_io;
mod selftest;
mod sweep_session;
mod worker_cli;

use perfit_rsi::{confirmation_units_digest, evaluate, evaluate_study, interval_report, parse};
use serde_json::{json, Value};
use std::{
    env, fs,
    io::{self, Read},
    process::ExitCode,
};

const HELP: &str = "rsi runtime DATABASE < command.json\nrsi runtime-session DATABASE\nrsi cascade-session\nrsi backup SOURCE NEW_FILE\nrsi restore BACKUP NEW_DATABASE\nrsi worker [--once] DATABASE TENANT PROJECT PROFILE /absolute/adapter [args...]\nrsi evaluate FILE|- [--profiles FILE]\nrsi review FILE|- [--profiles FILE] [--policy FILE]\nrsi review-gate FILE|- [--profiles FILE] [--policy FILE]\nrsi study FILE|- [--profiles FILE]\nrsi roster FILE|-\nrsi error-target FILE|-\nrsi error-target-session\nrsi ensemble FILE|-\nrsi screen FILE|-\nrsi sweep FILE|-\nrsi sweep-session\nrsi cascade FILE|-\nrsi cascade-panel FILE|-\nrsi exact-route FILE|-\nrsi heldout FILE|-\nrsi scoped-route FILE|-\nrsi search\nrsi search-session\nrsi search-session-batch\nrsi power DISCORDANT FIX_SHARE ALPHA\nrsi interval N IMPROVED REGRESSED\nrsi self-test\nrsi --version";

fn bounded(reader: impl Read) -> Result<String, String> {
    let mut data = String::new();
    reader
        .take(perfit_rsi::MAX_INPUT as u64 + 1)
        .read_to_string(&mut data)
        .map_err(|e| e.to_string())?;
    if data.len() > perfit_rsi::MAX_INPUT {
        return Err("JSON exceeds 32 MiB".into());
    }
    Ok(data)
}

fn read_line(reader: &mut impl io::BufRead, buf: &mut String) -> io::Result<usize> {
    use io::BufRead;
    let n = reader
        .take(perfit_rsi::MAX_INPUT as u64 + 1)
        .read_line(buf)?;
    if n > perfit_rsi::MAX_INPUT {
        return Err(io::Error::new(
            io::ErrorKind::InvalidData,
            "JSON line exceeds 32 MiB",
        ));
    }
    Ok(n)
}

fn file(path: &str) -> Result<Value, String> {
    parse(&bounded(
        fs::File::open(path).map_err(|error| format!("{path}: {error}"))?,
    )?)
}

fn stream(mut process: impl FnMut(&Value) -> Result<Value, String>) -> Result<u8, String> {
    use std::io::Write;
    let mut reader = io::stdin().lock();
    let mut writer = io::stdout().lock();
    let mut line = String::new();
    loop {
        line.clear();
        if read_line(&mut reader, &mut line).map_err(|e| e.to_string())? == 0 {
            return Ok(0);
        }
        let result = match parse(&line).and_then(|doc| process(&doc)) {
            Ok(value) => value,
            Err(error) => json!({"error":error,"code":classify(&error).0}),
        };
        writeln!(writer, "{result}")
            .and_then(|()| writer.flush())
            .map_err(|e| e.to_string())?;
    }
}

fn run(args: &[String]) -> Result<u8, String> {
    let mut iter = args.iter().map(String::as_str);
    let action = iter.next().ok_or(HELP)?;
    match action {
        "--help" | "-h" => {
            println!("{HELP}");
            return Ok(0);
        }
        "--version" | "-V" => {
            println!("rsi {}", env!("CARGO_PKG_VERSION"));
            return Ok(0);
        }
        "self-test" if args.len() == 1 => {
            let report = selftest::run();
            println!("{report}");
            return Ok(u8::from(report["passed"] != report["total"]));
        }
        "power" if args.len() == 4 => {
            let n = args[1]
                .parse()
                .map_err(|_| "expected discordant pair count")?;
            let share = args[2]
                .parse()
                .map_err(|_| "expected alternative fix share")?;
            let alpha = args[3].parse().map_err(|_| "expected alpha")?;
            println!("{}", perfit_rsi::sign_power(n, share, alpha)?);
            return Ok(0);
        }
        "interval" if args.len() == 4 => {
            let count = |s: &str| {
                s.parse::<usize>()
                    .map_err(|_| "expected nonnegative integer counts")
            };
            println!(
                "{}",
                interval_report(count(&args[1])?, count(&args[2])?, count(&args[3])?)?
            );
            return Ok(0);
        }
        "backup" | "restore" if args.len() == 3 => {
            perfit_rsi::runtime::backup(&args[1], &args[2])?;
            println!("{}", json!({"operation":action,"integrity":"ok"}));
            return Ok(0);
        }
        "worker" => return worker_cli::run(&args[1..]),
        "cascade-session" if args.len() == 1 => return stream(perfit_rsi::cascade_document),
        "error-target-session" if args.len() == 1 => return stream(perfit_rsi::evaluate_error_target),
        "runtime-session" if args.len() == 2 => {
            let auth = env::var("RSI_TOKEN").map_err(|_| "missing RSI_TOKEN")?;
            let mut session = perfit_rsi::runtime::Session::open(&args[1])?;
            return stream(|doc| session.execute(doc, &auth));
        }
        "runtime" if args.len() == 2 => {
            let data = bounded(io::stdin())?;
            println!(
                "{}",
                perfit_rsi::runtime::command(&args[1], &parse(&data)?)?
            );
            return Ok(0);
        }
        "sweep-session" if args.len() == 1 => return sweep_session::run(),
        "search" if args.len() == 1 => return search_io::run(false, false),
        "search-session" if args.len() == 1 => return search_io::run(true, false),
        "search-session-batch" if args.len() == 1 => return search_io::run(true, true),
        "evaluate" | "review" | "review-gate" | "study" | "roster" | "screen" | "sweep"
        | "ensemble" | "error-target" | "heldout" | "cascade" | "cascade-panel" | "exact-route"
        | "scoped-route" => (),
        _ => return Err(HELP.to_string()),
    }
    let mut path = None;
    let mut manifest = None;
    let mut policy = None;
    while let Some(arg) = iter.next() {
        match arg {
            "--help" | "-h" => {
                println!("{HELP}");
                return Ok(0);
            }
            "--policy" if matches!(action, "review" | "review-gate") && policy.is_none() => {
                policy = Some(
                    serde_json::from_value(file(iter.next().ok_or("--policy needs a file")?)?)
                        .map_err(|e| e.to_string())?,
                );
            }
            "--profiles" if manifest.is_none() => {
                manifest = Some(file(iter.next().ok_or("--profiles needs a file")?)?);
            }
            "--" if path.is_none() => {
                path = iter.next();
                if iter.next().is_some() {
                    return Err("expected one input file".into());
                }
                break;
            }
            _ if arg.starts_with("--profiles=") && manifest.is_none() => {
                manifest = Some(file(&arg["--profiles=".len()..])?);
            }
            _ if path.is_none() && (!arg.starts_with('-') || arg == "-") => path = Some(arg),
            _ => return Err(format!("unexpected argument: {arg}")),
        }
    }
    let doc = match path.ok_or("expected JSON file or -")? {
        "-" => {
            let data = bounded(io::stdin())?;
            parse(&data)?
        }
        name => file(name)?,
    };
    if matches!(action, "review" | "review-gate") {
        let (ready, report) = perfit_rsi::review_gate_with_policy(
            &doc,
            manifest.as_ref(),
            &policy.unwrap_or_default(),
            None,
        )?;
        if action == "review" {
            println!("{}", report["review"]);
            return Ok(0);
        }
        println!("{report}");
        return Ok(u8::from(!ready));
    }
    if matches!(action, "cascade" | "cascade-panel" | "exact-route") {
        if manifest.is_some() {
            return Err("cascade does not take a profile".into());
        }
        let report = if action == "exact-route" {
            perfit_rsi::exact_route_document(&doc)?
        } else if action == "cascade-panel" {
            perfit_rsi::cascade_panel(&doc)?
        } else {
            perfit_rsi::cascade_document(&doc)?
        };
        println!("{report}");
        return Ok(0);
    }
    if action == "scoped-route" {
        if manifest.is_some() {
            return Err("scoped-route does not take a profile".into());
        }
        println!("{}", perfit_rsi::scoped_route_document(&doc)?);
        return Ok(0);
    }
    if action == "heldout" {
        if manifest.is_some() {
            return Err("heldout does not take a profile".into());
        }
        println!("{}", perfit_rsi::heldout_document(&doc)?);
        return Ok(0);
    }
    if action == "ensemble" {
        if manifest.is_some() {
            return Err("ensemble does not take a profile".into());
        }
        println!("{}", perfit_rsi::ensemble_document(&doc)?);
        return Ok(0);
    }
    if action == "error-target" {
        if manifest.is_some() {
            return Err("error-target does not take a profile".into());
        }
        println!("{}", perfit_rsi::evaluate_error_target(&doc)?);
        return Ok(0);
    }
    if action == "sweep" {
        if manifest.is_some() {
            return Err("sweep takes a frozen score table and thresholds".into());
        }
        println!("{}", perfit_rsi::sweep_document(&doc)?);
        return Ok(0);
    }
    if action == "screen" {
        if manifest.is_some() {
            return Err("screen takes a frozen score table".into());
        }
        println!("{}", perfit_rsi::screen_tables(&doc)?);
        return Ok(0);
    }
    if action == "roster" {
        if manifest.is_some() {
            return Err("roster only accepts a case list".into());
        }
        let cases = doc.as_array().ok_or("expected a case list")?;
        println!(
            "{}",
            json!({"sample_size":cases.len(), "confirmation_cases_sha256":confirmation_units_digest(cases)?})
        );
        return Ok(0);
    }
    let evaluate_action = match action {
        "study" => evaluate_study,
        _ => evaluate,
    };
    println!("{}", evaluate_action(&doc, manifest.as_ref())?);
    Ok(0)
}

fn main() -> ExitCode {
    match run(&env::args().skip(1).collect::<Vec<_>>()) {
        Ok(code) => ExitCode::from(code),
        Err(error) => {
            let (code, status) = classify(&error);
            eprintln!("{}", json!({"error":error,"code":code}));
            ExitCode::from(status)
        }
    }
}

fn classify(error: &str) -> (&'static str, u8) {
    if error.starts_with("database:") {
        ("storage", 3)
    } else if error.contains("credential") || error.starts_with("role cannot") {
        ("authentication", 4)
    } else if error.starts_with("worker lease") {
        ("lease_conflict", 6)
    } else {
        ("invalid_request", 2)
    }
}
