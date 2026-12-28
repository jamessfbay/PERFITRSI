use perfit_rsi::{parse, search_with, ReadOrder, SearchPlan, SearchSession, Split};
use serde_json::{json, Value};
use std::io::{self, BufRead, Write};

fn line(input: &mut impl BufRead, buf: &mut String) -> Result<(), String> {
    buf.clear();
    match super::read_line(input, buf) {
        Ok(0) => Err("unexpected end of search input".into()),
        Ok(_) => Ok(()),
        Err(err) => Err(err.to_string()),
    }
}

fn count(value: &Value, field: &str) -> Result<usize, String> {
    value[field]
        .as_u64()
        .and_then(|n| usize::try_from(n).ok())
        .ok_or_else(|| format!("expected nonnegative integer {field}"))
}

pub fn run(session_mode: bool, batch_mode: bool) -> Result<u8, String> {
    let mut input = io::stdin().lock();
    let mut output = io::stdout().lock();
    let mut buf = String::new();
    let mut session = None;
    loop {
        buf.clear();
        if super::read_line(&mut input, &mut buf).map_err(|e| e.to_string())? == 0 {
            return if session_mode {
                Ok(0)
            } else {
                Err("expected a search plan".into())
            };
        }
        let doc = parse(&buf)?;
        if doc["schema"] != "perfit-rsi-search/v1" {
            return Err("unsupported search schema".into());
        }
        let candidates: Vec<_> = doc["candidates"]
            .as_array()
            .ok_or("expected candidates list")?
            .iter()
            .map(|v| v.as_str().ok_or("expected candidate ID"))
            .collect::<Result<_, _>>()?;
        let delta = |s: &str| {
            doc["requirements"][s]
                .as_i64()
                .ok_or_else(|| format!("invalid {s} minimum delta"))
        };
        let order = match doc.get("order").and_then(Value::as_str) {
            Some("parent") => ReadOrder::Parent,
            Some("history") => ReadOrder::History,
            Some("session_history") if session_mode => ReadOrder::SessionHistory,
            None if doc.get("order").is_none() && session_mode => ReadOrder::SessionHistory,
            None if doc.get("order").is_none() => ReadOrder::History,
            _ => return Err("unsupported read order for this command".into()),
        };
        let plan = SearchPlan {
            candidates: &candidates,
            sizes: [
                count(&doc["sizes"], "required")?,
                count(&doc["sizes"], "control")?,
            ],
            minimum_deltas: [delta("required")?, delta("control")?],
            budget: count(&doc, "budget")?,
            order,
        };
        let mut exchange = |request: Value| -> Result<Value, String> {
            writeln!(output, "{request}")
                .and_then(|_| output.flush())
                .map_err(|e| e.to_string())?;
            line(&mut input, &mut buf)?;
            parse(&buf)
        };
        let mut scalar = |arm: &str, split: Split, index: usize| {
            exchange(json!({"read":{"arm":arm,"split":split.name(),"index":index}}))?
                .as_bool()
                .ok_or_else(|| "expected one JSON boolean per read".into())
        };
        let result = if session_mode {
            let context = doc["context_id"].as_str().ok_or("expected context_id")?;
            let parent = doc["parent_version"]
                .as_str()
                .ok_or("expected parent_version")?;
            if session.is_none() {
                session = Some(SearchSession::new(context, plan.sizes).map_err(|e| e.to_string())?)
            }
            let session = session.as_mut().unwrap();
            if batch_mode {
                let width = if doc.get("batch_size").is_some() {
                    count(&doc, "batch_size")?
                } else {
                    32
                };
                session.search_batched(context, parent, &plan, width, |arm, split, indices| {
                    let response = exchange(
                        json!({"read_batch":{"arm":arm,"split":split.name(),"indices":indices}}),
                    )?;
                    response
                        .as_array()
                        .ok_or("expected an array of booleans")?
                        .iter()
                        .map(|v| {
                            v.as_bool()
                                .ok_or_else(|| "expected a boolean for each requested cell".into())
                        })
                        .collect()
                })
            } else {
                session.search(context, parent, &plan, &mut scalar)
            }
        } else {
            search_with(&plan, scalar)
        }
        .map_err(|e| e.to_string())?;
        writeln!(output, "{}", json!({"result":result})).map_err(|e| e.to_string())?;
        output.flush().map_err(|e| e.to_string())?;
        if !session_mode {
            return Ok(0);
        }
    }
}
