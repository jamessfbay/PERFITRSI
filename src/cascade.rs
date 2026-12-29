//! Plan a fixed, ordered sequence of independent checker calls for each task.
//! Only a consumed prefix can influence the decision or its attributed cost.
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::{BTreeMap, BTreeSet};

const MAX_SCORE: u32 = 1_000_000;

#[derive(Deserialize, PartialEq)]
#[serde(rename_all = "snake_case")]
enum Mode {
    Plan,
    Replay,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Input {
    schema: String,
    session_id: String,
    mode: Mode,
    tasks: Vec<String>,
    stages: Vec<String>,
    target_level: u8,
    min_score_ppm: u32,
    results: Vec<Observation>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Observation {
    task: String,
    stage: String,
    evidence_id: String,
    level: i8,
    score_ppm: u32,
    cost_micros: u64,
}

fn valid_id(s: &str) -> bool {
    !s.is_empty() && s.trim() == s && s.len() <= 256
}

fn ids(values: &[String]) -> Result<BTreeSet<&str>, String> {
    let unique: BTreeSet<_> = values.iter().map(String::as_str).collect();
    if unique.is_empty() || unique.len() != values.len() || !unique.iter().all(|s| valid_id(s)) {
        return Err("expected nonempty, unique task and stage identifiers".into());
    }
    Ok(unique)
}

/// Return at most one next request per unfinished task. The caller supplies
/// adjudicated observations and owns execution, idempotency and authorization.
pub fn cascade_document(doc: &Value) -> Result<Value, String> {
    let plan: Input = serde_json::from_value(doc.clone()).map_err(|e| e.to_string())?;
    if plan.schema != "perfit-rsi-cascade/v1"
        || !valid_id(&plan.session_id)
        || plan.target_level > 4
        || plan.min_score_ppm > MAX_SCORE
        || plan.stages.len() > 64
    {
        return Err("invalid cascade schema, threshold or stage count".into());
    }
    let tasks = ids(&plan.tasks)?;
    let stages = ids(&plan.stages)?;
    let policy = crate::protocol::digest(&json!([
        plan.schema,
        plan.session_id,
        tasks,
        plan.stages,
        plan.target_level,
        plan.min_score_ppm
    ]))?;
    let mut index = BTreeMap::new();
    let mut seen = BTreeSet::new();
    for obs in &plan.results {
        if !tasks.contains(obs.task.as_str())
            || !stages.contains(obs.stage.as_str())
            || !valid_id(&obs.evidence_id)
            || !seen.insert(&obs.evidence_id)
            || index.insert((&obs.task, &obs.stage), obs).is_some()
        {
            return Err(
                "unknown task or stage, invalid or reused evidence, or duplicate result".into(),
            );
        }
        if !(-1..=4).contains(&obs.level)
            || obs.score_ppm > MAX_SCORE
            || (obs.level == -1 && obs.score_ppm != 0)
        {
            return Err(
                "expected level -1..4 and score 0..1000000, invalid results must score zero".into(),
            );
        }
    }
    let mut next = Vec::new();
    let mut outcomes = Vec::new();
    let mut calls = 0usize;
    let mut cost = 0u64;
    let mut score = 0u64;
    let mut hits = 0usize;
    let mut by_stage = BTreeMap::<&str, usize>::new();
    for task in &plan.tasks {
        let mut best: Option<&Observation> = None;
        let mut hit = false;
        let mut waiting = false;
        for stage in &plan.stages {
            let Some(&obs) = index.get(&(task, stage)) else {
                let key =
                    crate::protocol::digest(&json!(["cascade-request/v1", policy, task, stage]))?;
                next.push(json!({"task":task,"stage":stage,"request_id":key}));
                waiting = true;
                break;
            };
            calls += 1;
            *by_stage.entry(stage).or_default() += 1;
            cost = cost.checked_add(obs.cost_micros).ok_or("cost overflow")?;
            hit = obs.level >= plan.target_level as i8 && obs.score_ppm >= plan.min_score_ppm;
            if hit || best.is_none_or(|b| (obs.level, obs.score_ppm) > (b.level, b.score_ppm)) {
                best = Some(obs);
            }
            if hit {
                break;
            }
        }
        if !waiting {
            let selected = best.ok_or("no result for completed task")?;
            hits += usize::from(hit);
            score += u64::from(selected.score_ppm);
            outcomes.push(
                json!({"task":task,"stage":selected.stage,"evidence_id":selected.evidence_id,
                "level":selected.level,"score_ppm":selected.score_ppm,"reached":hit}),
            );
        }
    }
    if plan.mode == Mode::Plan && calls != plan.results.len() {
        return Err(
            "plan mode requires a contiguous prefix ending at or before the first success".into(),
        );
    }
    let complete = next.is_empty();
    Ok(json!({
        "schema":"perfit-rsi-cascade-report/v1", "role":"planning_only", "complete":complete,
        "policy_sha256":policy,"mode":doc["mode"],
        "task_count":tasks.len(),"completed_tasks":outcomes.len(),
        "reached":complete.then_some(hits),
        "mean_score_ppm":complete.then_some(score as f64 / tasks.len() as f64),
        "calls":calls,"calls_by_stage":by_stage,"cost_micros":cost,
        "unused_results":plan.results.len()-calls,"next":next,"outcomes":outcomes
    }))
}
