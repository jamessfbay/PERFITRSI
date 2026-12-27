//! Exact retrospective screening of complete, position-aligned binary score tables.
use crate::protocol::identifier;
use serde_json::{json, Map, Value};
use std::collections::HashSet;

const SCHEMA: &str = "perfit-rsi-score-tables/v1";

/// Each round supplies an integer minimum net change on each of two task sets.
/// All candidates share the same parent and task order within that round.
/// This descriptive operation reads the full input and does not recommend adoption.
pub fn screen_tables(doc: &Value) -> Result<Value, String> {
    let results = map_score_rounds(doc, |round| {
        let [required_min, control_min] = round.thresholds;
        let mut candidates = Map::new();
        let mut qualifying = Vec::new();
        for (id, [required_delta, control_delta]) in round.candidates {
            let qualifies = required_delta >= required_min && control_delta >= control_min;
            if qualifies {
                qualifying.push(Value::String(id.to_owned()));
            }
            candidates.insert(
                id.to_owned(),
                json!({"required_delta":required_delta,
                "control_delta":control_delta, "qualifies":qualifies}),
            );
        }
        Ok(Value::Object(Map::from_iter([
            ("id".into(), round.id.into()),
            ("candidates".into(), Value::Object(candidates)),
            ("qualifying".into(), Value::Array(qualifying)),
        ])))
    })?;
    Ok(Value::Object(Map::from_iter([
        ("role".into(), "descriptive_only".into()),
        ("rounds".into(), Value::Array(results)),
    ])))
}

pub(crate) struct ScoreRound<'a> {
    pub(crate) id: &'a str,
    pub(crate) thresholds: [i64; 2],
    pub(crate) candidates: Vec<(&'a str, [i64; 2])>,
}

/// Validate each round and immediately pass its exact net counts to the consumer.
pub(crate) fn map_score_rounds<'a, T>(
    doc: &'a Value,
    mut convert: impl FnMut(ScoreRound<'a>) -> Result<T, String>,
) -> Result<Vec<T>, String> {
    if doc["schema"] != SCHEMA || doc.as_object().map(Map::len) != Some(2) {
        return Err(format!("expected {SCHEMA} with a rounds array"));
    }
    let rounds = doc["rounds"]
        .as_array()
        .filter(|rows| !rows.is_empty())
        .ok_or("expected at least one round")?;
    let mut round_ids = HashSet::with_capacity(rounds.len());
    let mut results = Vec::with_capacity(rounds.len());
    for round in rounds {
        let id = identifier(round, "id")?;
        if !round_ids.insert(id) {
            return Err(format!("duplicate round: {id}"));
        }
        let scores = score_round(round, id).map_err(|error| format!("{id}: {error}"))?;
        results.push(convert(scores)?);
    }
    Ok(results)
}

fn score_round<'a>(round: &'a Value, id: &'a str) -> Result<ScoreRound<'a>, String> {
    let requirements = &round["requirements"];
    if round.as_object().map(Map::len) != Some(3)
        || requirements.as_object().map(Map::len) != Some(2)
    {
        return Err("expected id, requirements (required and control), and table".into());
    }
    let threshold = |key: &str| {
        requirements[key]
            .as_i64()
            .ok_or_else(|| format!("requirements.{key}: expected signed integer"))
    };
    let required_min = threshold("required")?;
    let control_min = threshold("control")?;
    let table = round["table"].as_object().ok_or("expected table object")?;
    let baseline = table.get("parent").ok_or("expected a parent score table")?;
    if table.len() < 2 {
        return Err("expected at least one candidate".into());
    }
    let (required_parent, control_parent) = scores(baseline, "parent")?;
    let mut candidates = Vec::with_capacity(table.len() - 1);
    for (name, values) in table {
        if name == "parent" {
            continue;
        }
        if name.trim() != name || name.is_empty() {
            return Err("expected nonempty candidate name without surrounding whitespace".into());
        }
        let (required, control) = scores(values, name)?;
        if required.len != required_parent.len || control.len != control_parent.len {
            return Err(format!(
                "{name}: candidate and parent task set lengths differ"
            ));
        }
        let required_delta = required.successes - required_parent.successes;
        let control_delta = control.successes - control_parent.successes;
        candidates.push((name.as_str(), [required_delta, control_delta]));
    }
    Ok(ScoreRound {
        id,
        thresholds: [required_min, control_min],
        candidates,
    })
}

struct Score {
    len: usize,
    successes: i64,
}

fn scores(row: &Value, name: &str) -> Result<(Score, Score), String> {
    if row.as_object().map(Map::len) != Some(2) {
        return Err(format!(
            "{name}: expected required and control score strings"
        ));
    }
    let group = |key: &str| {
        let raw = row[key]
            .as_str()
            .filter(|s| !s.is_empty())
            .ok_or_else(|| format!("{name}.{key}: expected nonempty binary string"))?;
        let successes = binary_count(raw)
            .ok_or_else(|| format!("{name}.{key}: scores must be ASCII 0 or 1"))?;
        Ok::<_, String>(Score {
            len: raw.len(),
            successes,
        })
    };
    Ok((group("required")?, group("control")?))
}

fn binary_count(raw: &str) -> Option<i64> {
    // ASCII '0' and '1' differ only in the least significant bit.
    // Validate and count eight cells at a time on either byte order.
    const LOW_BITS: u64 = 0x0101_0101_0101_0101;
    const ZEROS: u64 = 0x3030_3030_3030_3030;
    let chunks = raw.as_bytes().chunks_exact(8);
    let tail = chunks.remainder();
    let mut count = 0;
    let mut invalid = 0;
    for chunk in chunks {
        let word = u64::from_ne_bytes(chunk.try_into().unwrap());
        invalid |= (word ^ ZEROS) & !LOW_BITS;
        count += i64::from((word & LOW_BITS).count_ones());
    }
    if invalid != 0 {
        return None;
    }
    for byte in tail {
        if byte & !1 != b'0' {
            return None;
        }
        count += i64::from(byte & 1);
    }
    Some(count)
}

#[cfg(test)]
mod tests {
    use super::*;

    fn batch() -> Value {
        json!({"schema":SCHEMA,"rounds":[{"id":"round-1",
            "requirements":{"required":1,"control":-1},
            "table":{"parent":{"required":"100","control":"11"},
                     "gain":{"required":"011","control":"10"},
                     "unsafe":{"required":"111","control":"00"},
                     "flat":{"required":"010","control":"11"}}}]})
    }

    #[test]
    fn checks_both_absolute_count_boundaries() {
        let result = screen_tables(&batch()).unwrap();
        assert_eq!(result["role"], "descriptive_only");
        let round = &result["rounds"][0];
        assert_eq!(round["qualifying"], json!(["gain"]));
        assert_eq!(
            round["candidates"]["gain"],
            json!({"required_delta":1,"control_delta":-1,"qualifies":true})
        );
        assert_eq!(round["candidates"]["flat"]["qualifies"], false);
        assert_eq!(round["candidates"]["unsafe"]["qualifies"], false);
    }

    #[test]
    fn rejects_ambiguous_or_invalid_inputs() {
        for (path, value) in [
            ("/schema", json!("unknown")),
            ("/rounds/0/id", json!(" ")),
            ("/rounds/0/requirements/control", json!(-0.5)),
            ("/rounds/0/table/gain/control", json!("")),
            ("/rounds/0/table/gain/control", json!("1")),
            ("/rounds/0/table/gain/control", json!("x1")),
        ] {
            let mut doc = batch();
            *doc.pointer_mut(path).unwrap() = value;
            assert!(screen_tables(&doc).is_err(), "{path}");
        }
        let mut doc = batch();
        let duplicate = doc["rounds"][0].clone();
        doc["rounds"].as_array_mut().unwrap().push(duplicate);
        assert!(screen_tables(&doc).is_err());
    }

    #[test]
    fn validates_every_byte_and_counts_aligned_and_trailing_cells() {
        for size in 1..40 {
            let raw: String = (0..size)
                .map(|i| if i % 3 == 0 { '1' } else { '0' })
                .collect();
            assert_eq!(
                binary_count(&raw),
                Some(raw.bytes().filter(|&b| b == b'1').count() as i64)
            );
            for at in 0..size {
                let mut invalid = raw.clone();
                invalid.replace_range(at..at + 1, "3");
                assert!(binary_count(&invalid).is_none());
            }
        }
    }
}
