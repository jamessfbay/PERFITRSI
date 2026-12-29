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
    routing: Option<Routing>,
}

/// Frozen before execution. A segment may use a cheaper or shorter path.
/// Refinement only challenges strong, unsaturated results from the first stage.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Routing {
    #[serde(default)]
    segments: BTreeMap<String, String>,
    #[serde(default)]
    paths: BTreeMap<String, Vec<String>>,
    floors: Option<BTreeMap<String, Floor>>,
    #[serde(default)]
    direct_on_near_miss: bool,
    refine_from_level: Option<u8>,
    #[serde(default)]
    preserve_both: bool,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Floor {
    level: u8,
    score_ppm: u32,
}

impl Routing {
    fn validate(&self, tasks: &BTreeSet<&str>, stages: &BTreeSet<&str>) -> Result<(), String> {
        if self
            .refine_from_level
            .is_some_and(|l| l > 4 || !self.preserve_both)
        {
            return Err("refinement requires a level in 0..4 and preserve_both".into());
        }
        if self.direct_on_near_miss
            && (self.floors.is_none() || self.refine_from_level.is_some() || self.preserve_both)
        {
            return Err("near-miss routing requires frozen floors without refinement or incumbent selection".into());
        }
        if let Some(floors) = &self.floors {
            if floors.len() != tasks.len()
                || floors.iter().any(|(key, f)| {
                    !tasks.contains(key.as_str()) || f.level > 4 || f.score_ppm > MAX_SCORE
                })
            {
                return Err("expected one valid score and level floor for each task".into());
            }
        }
        if self.segments.is_empty() && self.paths.is_empty() {
            return Ok(());
        }
        if self.segments.len() != tasks.len()
            || self
                .segments
                .iter()
                .any(|(k, v)| !tasks.contains(k.as_str()) || !self.paths.contains_key(v))
        {
            return Err("every task needs exactly one declared segment".into());
        }
        for (segment, path) in &self.paths {
            if !valid_id(segment) || !ids(path)?.is_subset(stages) {
                return Err("invalid route or undeclared stage".into());
            }
        }
        Ok(())
    }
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
    run(doc, None)
}

fn run(doc: &Value, mut consumed: Option<&mut BTreeSet<String>>) -> Result<Value, String> {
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
    let mut binding = json!([
        plan.schema,
        plan.session_id,
        tasks,
        plan.stages,
        plan.target_level,
        plan.min_score_ppm
    ]);
    if let Some(routes) = &plan.routing {
        routes.validate(&tasks, &stages)?;
        binding.as_array_mut().unwrap().push(doc["routing"].clone());
    }
    let policy = crate::protocol::digest(&binding)?;
    let preserve = plan.routing.as_ref().is_some_and(|r| r.preserve_both);
    let refine = plan.routing.as_ref().and_then(|r| r.refine_from_level);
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
        let floor = plan
            .routing
            .as_ref()
            .and_then(|r| r.floors.as_ref())
            .map(|floors| &floors[task]);
        let target = plan.target_level.max(floor.map_or(0, |f| f.level));
        let minimum = plan.min_score_ppm.max(floor.map_or(0, |f| f.score_ppm));
        let mut hit = false;
        let mut waiting = false;
        let path = plan
            .routing
            .as_ref()
            .and_then(|r| {
                r.segments
                    .get(task)
                    .and_then(|segment| r.paths.get(segment))
            })
            .unwrap_or(&plan.stages);
        let mut jump_to_final = false;
        for (step, stage) in path.iter().enumerate() {
            if jump_to_final && step + 1 < path.len() {
                continue;
            }
            let Some(&obs) = index.get(&(task, stage)) else {
                let key =
                    crate::protocol::digest(&json!(["cascade-request/v1", policy, task, stage]))?;
                next.push(json!({"task":task,"stage":stage,"request_id":key}));
                waiting = true;
                break;
            };
            if let Some(ids) = consumed.as_mut() {
                ids.insert(obs.evidence_id.clone());
            }
            calls += 1;
            *by_stage.entry(stage).or_default() += 1;
            cost = cost.checked_add(obs.cost_micros).ok_or("cost overflow")?;
            let qualifies = |o: &Observation| o.level >= target as i8 && o.score_ppm >= minimum;
            if best.is_none_or(|b| {
                let better = (obs.level, obs.score_ppm) > (b.level, b.score_ppm);
                if preserve {
                    better && obs.level >= b.level && obs.score_ppm >= b.score_ppm
                } else {
                    qualifies(obs) || better
                }
            }) {
                best = Some(obs);
            }
            hit = best.is_some_and(qualifies);
            // For a near miss against an unsaturated reference, the host can
            // bypass speculative retries and request the final specialist.
            if step == 0
                && plan.routing.as_ref().is_some_and(|r| r.direct_on_near_miss)
                && minimum < MAX_SCORE
                && obs.level >= 0
                && obs.level + 1 == target as i8
            {
                jump_to_final = true;
            }
            if hit || (step == 0 && refine.is_some_and(|floor| obs.level < floor as i8)) {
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
            "plan mode requires a contiguous prefix ending at or before the stopping point".into(),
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

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Panel {
    schema: String,
    session_id: String,
    execution_sha256: String,
    sampling: String,
    tasks: Vec<String>,
    reference: String,
    policies: BTreeMap<String, Value>,
    results: Vec<Receipt>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Receipt {
    request_id: String,
    observation: Value,
}

/// Compare policies on one shared draw per (task, stage). Shared evidence is
/// correlated. Never share execution across different prompts, states or seeds.
pub fn cascade_panel(doc: &Value) -> Result<Value, String> {
    use crate::protocol::digest;
    let panel: Panel = serde_json::from_value(doc.clone()).map_err(|e| e.to_string())?;
    let tasks = ids(&panel.tasks)?;
    if panel.schema != "perfit-rsi-cascade-panel/v1"
        || !valid_id(&panel.session_id)
        || panel.sampling != "shared_draw"
        || panel.execution_sha256.len() != 64
        || !panel
            .execution_sha256
            .bytes()
            .all(|b| b.is_ascii_hexdigit() && !b.is_ascii_uppercase())
        || !(2..=32).contains(&panel.policies.len())
        || !panel.policies.contains_key(&panel.reference)
        || panel.policies.keys().any(|k| !valid_id(k))
    {
        return Err("invalid panel, sampling, execution binding or reference".into());
    }
    let binding = digest(&json!([
        panel.schema,
        panel.session_id,
        panel.execution_sha256,
        panel.sampling,
        tasks,
        panel.reference,
        panel.policies
    ]))?;
    let key = |task: &str, stage: &str| digest(&json!(["panel-request/v1", binding, task, stage]));
    let mut evidence = BTreeSet::new();
    let mut cost = 0u64;
    let mut rows = BTreeMap::new();
    for receipt in &panel.results {
        let row: Observation =
            serde_json::from_value(receipt.observation.clone()).map_err(|e| e.to_string())?;
        if key(&row.task, &row.stage)? != receipt.request_id
            || !evidence.insert(row.evidence_id)
            || rows
                .insert((row.task, row.stage), &receipt.observation)
                .is_some()
        {
            return Err("duplicate evidence, duplicate work or mismatched panel request".into());
        }
        cost = cost.checked_add(row.cost_micros).ok_or("cost overflow")?;
    }

    let mut consumed = BTreeSet::new();
    let mut reports = BTreeMap::new();
    let mut next = BTreeMap::new();
    let mut separate_cost = 0u64;
    let mut separate_calls = 0u64;
    for (name, spec) in &panel.policies {
        let mut policy = spec.clone();
        let fields = policy.as_object_mut().ok_or("expected policy object")?;
        if fields.keys().any(|k| {
            !matches!(
                k.as_str(),
                "stages" | "routing" | "target_level" | "min_score_ppm"
            )
        }) {
            return Err("panel policies may only specify stages, routing and thresholds".into());
        }
        let stages = fields
            .get("stages")
            .and_then(Value::as_array)
            .ok_or("missing stages")?;
        let results = rows
            .iter()
            .filter(|((_, stage), _)| stages.iter().any(|s| s == stage))
            .map(|(_, v)| (*v).clone())
            .collect();
        policy["results"] = Value::Array(results);
        policy["mode"] = json!("replay");
        policy["schema"] = json!("perfit-rsi-cascade/v1");
        policy["tasks"] = json!(panel.tasks);
        policy["session_id"] = json!(panel.session_id);
        let mut report = run(&policy, Some(&mut consumed))?;
        separate_cost = separate_cost
            .checked_add(report["cost_micros"].as_u64().unwrap())
            .ok_or("cost overflow")?;
        separate_calls += report["calls"].as_u64().unwrap();
        for request in report["next"].as_array().unwrap() {
            let task = request["task"].as_str().unwrap();
            let stage = request["stage"].as_str().unwrap();
            next.entry((task.to_owned(), stage.to_owned()))
                .or_insert(json!({"task":task,"stage":stage,"request_id":key(task,stage)?}));
        }
        // A single dispatch list prevents accidentally sending nested requests.
        report.as_object_mut().unwrap().remove("next");
        reports.insert(name, report);
    }
    if consumed != evidence {
        return Err("panel contains observations outside all requested prefixes".into());
    }
    let complete = next.is_empty();
    let mut comparisons = BTreeMap::new();
    if complete {
        let reference = &reports[&panel.reference];
        let price = reference["cost_micros"].as_u64().unwrap();
        for (name, report) in &reports {
            if **name == panel.reference {
                continue;
            }
            let mut losses = Vec::new();
            let mut invalid = Vec::new();
            for (a, b) in reference["outcomes"]
                .as_array()
                .unwrap()
                .iter()
                .zip(report["outcomes"].as_array().unwrap())
            {
                let level = |r: &Value| r["level"].as_i64().unwrap();
                if level(a) < 0 || level(b) < 0 {
                    invalid.push(&a["task"]);
                }
                if level(b) < level(a) || b["score_ppm"].as_u64() < a["score_ppm"].as_u64() {
                    losses.push(&a["task"]);
                }
            }
            comparisons.insert(
                *name,
                json!({"lost_tasks":losses,"invalid_tasks":invalid,
                "observed_half_cost_without_loss":price>0 && invalid.is_empty() && losses.is_empty()
                    && report["cost_micros"].as_u64().unwrap() <= price/2}),
            );
        }
    }
    Ok(
        json!({"schema":"perfit-rsi-cascade-panel-report/v1","role":"planning_only",
        "panel_sha256":binding,"complete":complete,"next":next.into_values().collect::<Vec<_>>(),
        "calls":rows.len(),"cost_micros":cost,"separate_calls":separate_calls,
        "separate_cost_micros":separate_cost,
        "shared_saves_half":complete.then_some(separate_cost>0 && cost<=separate_cost/2),
        "policies":reports,"reference":panel.reference,"comparisons":comparisons}),
    )
}
