//! A streaming adapter for repeated threshold queries on one frozen score table.
use perfit_rsi::{parse, SweepIndex};
use serde_json::{json, Value};
use std::io::{self, BufRead, Write};

fn respond(output: &mut impl Write, message: &Value) -> Result<(), String> {
    writeln!(output, "{message}")
        .and_then(|_| output.flush())
        .map_err(|e| e.to_string())
}

fn serve(input: impl BufRead, mut output: impl Write) -> Result<(), String> {
    let mut input = input;
    let mut lines = std::iter::from_fn(|| {
        let mut buf = String::new();
        match super::read_line(&mut input, &mut buf) {
            Ok(0) => None,
            other => Some(other.map(|_| buf)),
        }
    });
    let first = lines
        .next()
        .ok_or("expected frozen sweep session")?
        .map_err(|e| e.to_string())?;
    let init = parse(&first)?;
    let fields = 3 + usize::from(init.get("priorities").is_some());
    if init["schema"] != "perfit-rsi-sweep-session/v1"
        || init.as_object().map(|v| v.len()) != Some(fields)
    {
        return Err("expected session schema, context_id, tables and optional priorities".into());
    }
    let context = init["context_id"]
        .as_str()
        .filter(|s| !s.trim().is_empty())
        .ok_or("expected nonempty context_id")?
        .to_owned();
    let index = SweepIndex::from_document(&init["tables"], init.get("priorities"))?;
    drop(init);
    drop(first);
    respond(
        &mut output,
        &json!({"ready":context, "rounds":index.round_manifest()}),
    )?;
    for line in lines {
        let query = parse(&line.map_err(|e| e.to_string())?)?;
        if query["context_id"].as_str() != Some(&context)
            || query.as_object().map(|x| x.len()) != Some(2)
        {
            return Err("query must supply the frozen context_id and thresholds".into());
        }
        let winners = index.winners_json(&query["thresholds"])?;
        respond(
            &mut output,
            &json!({"role":"descriptive_only", "context_id":context, "winners":winners}),
        )?;
    }
    Ok(())
}

pub fn run() -> Result<u8, String> {
    serve(io::stdin().lock(), io::stdout().lock())?;
    Ok(0)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn binds_context_and_priority_and_keeps_empty_queries_round_major() {
        let original = parse(include_str!("../examples/sweep.json")).unwrap();
        let init = json!({"schema":"perfit-rsi-sweep-session/v1","context_id":"sample",
            "tables":original["tables"],"priorities":{"issue-repair":["b","a"]}});
        let mut lines = format!("{init}\n");
        let mut expected = Vec::new();
        for thresholds in [json!([]), json!([[1, 0], [0, -1], [2, -1], [2, 0], [1, 0]])] {
            lines += &format!(
                "{}\n",
                json!({"context_id":"sample","thresholds":thresholds})
            );
            let mut one_shot = original.clone();
            one_shot["priorities"] = init["priorities"].clone();
            one_shot["thresholds"] = thresholds;
            expected.push(perfit_rsi::sweep_document(&one_shot).unwrap()["winners"].clone());
        }
        let mut out = Vec::new();
        serve(lines.as_bytes(), &mut out).unwrap();
        let reports: Vec<_> = std::str::from_utf8(&out)
            .unwrap()
            .lines()
            .map(|l| parse(l).unwrap())
            .collect();
        assert_eq!(reports[0]["rounds"][0]["candidates"], json!(["b", "a"]));
        assert_eq!(reports[1]["winners"], expected[0]);
        assert_eq!(reports[2]["winners"], expected[1]);
        for invalid in [
            json!({"context_id":"different","thresholds":[]}),
            json!({"context_id":"sample","thresholds":[[0,false]]}),
            init.clone(),
        ] {
            assert!(serve(format!("{init}\n{invalid}\n").as_bytes(), Vec::new()).is_err());
        }
    }
}
