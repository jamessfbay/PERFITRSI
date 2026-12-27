//! Select a route for each disjoint development scope under one regression budget.
use crate::protocol::identifier;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashSet};

#[derive(Clone, Copy)]
struct OptionScore<'a> {
    id: &'a str,
    priority: usize,
    gain: u64,
    regressions: u64,
}

struct Scope<'a> {
    id: &'a str,
    cases: usize,
    // Increasing regression count and strictly increasing net gain.
    frontier: Vec<OptionScore<'a>>,
}

fn paired_counts(baseline: &[u8], scores: &str) -> Result<(u64, u64), String> {
    let candidate = scores.as_bytes();
    if baseline.len() != candidate.len() {
        return Err("candidate and baseline lengths must agree".into());
    }
    let before = baseline.chunks_exact(8);
    let after = candidate.chunks_exact(8);
    let tail = before.remainder().iter().zip(after.remainder());
    let mut fixes = 0;
    let mut regressions = 0;
    let mut invalid = 0;
    for (base, cand) in before.zip(after) {
        let base = u64::from_ne_bytes(base.try_into().unwrap());
        let cand = u64::from_ne_bytes(cand.try_into().unwrap());
        invalid |= (cand ^ 0x3030_3030_3030_3030) & !0x0101_0101_0101_0101;
        fixes += u64::from((cand & !base).count_ones());
        regressions += u64::from((base & !cand).count_ones());
    }
    if invalid != 0 {
        return Err("scores must be ASCII 0 or 1".into());
    }
    for (&base, &cand) in tail {
        match (base, cand) {
            (b'0', b'1') => fixes += 1,
            (b'1', b'0') => regressions += 1,
            (_, b'0' | b'1') => (),
            _ => return Err("scores must be ASCII 0 or 1".into()),
        }
    }
    Ok((fixes, regressions))
}

fn read_scope<'a>(row: &'a Value, baseline_id: &'a str, cap: u64) -> Result<Scope<'a>, String> {
    if row.as_object().map(|m| m.len()) != Some(3) {
        return Err("expected scope id, baseline and candidates".into());
    }
    let id = identifier(row, "id")?;
    let baseline = row["baseline"]
        .as_str()
        .ok_or("expected baseline score string")?
        .as_bytes();
    if baseline.is_empty() || !baseline.iter().all(|b| matches!(b, b'0' | b'1')) {
        return Err(format!("{id}: expected nonempty binary baseline"));
    }
    let candidates = row["candidates"]
        .as_array()
        .ok_or("expected candidates array")?;
    let mut seen = HashSet::from([baseline_id]);
    let mut by_regressions = BTreeMap::from([(
        0,
        OptionScore {
            id: baseline_id,
            priority: 0,
            gain: 0,
            regressions: 0,
        },
    )]);
    for (i, candidate) in candidates.iter().enumerate() {
        if candidate.as_object().map(|m| m.len()) != Some(2) {
            return Err("expected candidate id and scores".into());
        }
        let name = identifier(candidate, "id")?;
        if !seen.insert(name) {
            return Err(format!("{id}: duplicate candidate or baseline ID {name}"));
        }
        let scores = candidate["scores"]
            .as_str()
            .ok_or("expected candidate scores")?;
        let (fixes, regressions) =
            paired_counts(baseline, scores).map_err(|e| format!("{id}/{name}: {e}"))?;
        if fixes <= regressions || regressions > cap {
            continue;
        }
        let option = OptionScore {
            id: name,
            priority: i + 1,
            gain: fixes - regressions,
            regressions,
        };
        let current = by_regressions.entry(regressions).or_insert(option);
        if option.gain > current.gain {
            *current = option;
        }
    }
    let mut frontier: Vec<OptionScore> = Vec::new();
    for option in by_regressions.into_values() {
        if frontier.last().is_none_or(|last| option.gain > last.gain) {
            frontier.push(option);
        }
    }
    Ok(Scope {
        id,
        cases: baseline.len(),
        frontier,
    })
}

#[derive(Clone, Copy, Default)]
struct State {
    regressions: u64,
    gain: u64,
    previous: usize,
    option: usize,
}

fn solve(scopes: &[Scope], budgets: &[u64]) -> Vec<Vec<usize>> {
    // With enough budget, the best route for every scope can be chosen independently.
    let best: Vec<_> = scopes.iter().map(|s| s.frontier.len() - 1).collect();
    let required: u64 = scopes
        .iter()
        .zip(&best)
        .map(|(s, &i)| s.frontier[i].regressions)
        .sum();
    let Some(cap) = budgets.iter().copied().filter(|&b| b < required).max() else {
        return vec![best; budgets.len()];
    };

    let mut layers = vec![vec![State::default()]];
    for scope in scopes {
        let mut at_cost = BTreeMap::<u64, State>::new();
        for (previous, prev) in layers.last().unwrap().iter().enumerate() {
            for (i, option) in scope.frontier.iter().enumerate() {
                let regressions = prev.regressions + option.regressions;
                if regressions > cap {
                    break;
                }
                let next = State {
                    regressions,
                    gain: prev.gain + option.gain,
                    previous,
                    option: i,
                };
                let current = at_cost.entry(regressions).or_insert(next);
                if next.gain > current.gain
                    || (next.gain == current.gain
                        && option.priority < scope.frontier[current.option].priority)
                {
                    *current = next;
                }
            }
        }
        let mut next: Vec<State> = Vec::new();
        for state in at_cost.into_values() {
            if next.last().is_none_or(|last| state.gain > last.gain) {
                next.push(state);
            }
        }
        layers.push(next);
    }
    budgets
        .iter()
        .map(|&budget| {
            if budget >= required {
                return best.clone();
            }
            let final_layer = layers.last().unwrap();
            let mut index = final_layer.partition_point(|s| s.regressions <= budget) - 1;
            let mut route = Vec::with_capacity(scopes.len());
            for layer in layers[1..].iter().rev() {
                let state = layer[index];
                route.push(state.option);
                index = state.previous;
            }
            route.reverse();
            route
        })
        .collect()
}

/// Fit a development-only map from disjoint, input-observable scopes to candidates.
/// Gains and regressions use the same fixed baseline within each scope. Among
/// equal total gains prefer fewer regressions, then candidate priority from the
/// last scope backwards. Use the baseline for unseen scopes in the host.
pub fn scoped_route_document(doc: &Value) -> Result<Value, String> {
    if doc.as_object().map(|m| m.len()) != Some(4) {
        return Err("expected schema, baseline_id, scopes and a regression budget field".into());
    }
    let baseline_id = identifier(doc, "baseline_id")?;
    let budget = |value: &Value| {
        value
            .as_u64()
            .ok_or("expected a nonnegative integer regression budget")
    };
    let sweep = doc["schema"] == "perfit-rsi-scoped-route-sweep/v1";
    let budgets: Vec<u64> = if sweep {
        doc["regression_budgets"]
            .as_array()
            .filter(|v| !v.is_empty())
            .ok_or("expected nonempty regression_budgets")?
            .iter()
            .map(budget)
            .collect::<Result<_, _>>()?
    } else if doc["schema"] == "perfit-rsi-scoped-route/v1" {
        vec![budget(&doc["max_regressions"])?]
    } else {
        return Err("unknown scoped-route schema".into());
    };
    let max_budget = *budgets.iter().max().unwrap();
    let rows = doc["scopes"]
        .as_array()
        .filter(|rows| !rows.is_empty())
        .ok_or("expected nonempty scopes array")?;
    let mut seen = HashSet::new();
    let mut scopes = Vec::with_capacity(rows.len());
    for row in rows {
        let scope = read_scope(row, baseline_id, max_budget)?;
        if !seen.insert(scope.id) {
            return Err(format!("duplicate scope: {}", scope.id));
        }
        scopes.push(scope);
    }
    let selected = solve(&scopes, &budgets);
    let mut results: Vec<_> = budgets
        .into_iter()
        .zip(selected)
        .map(|(cap, route)| report(&scopes, baseline_id, cap, route))
        .collect();
    if sweep {
        Ok(json!({"role":"development_selection_only","results":results}))
    } else {
        Ok(results.pop().unwrap())
    }
}

fn report(scopes: &[Scope], baseline_id: &str, cap: u64, selected: Vec<usize>) -> Value {
    let mut net_fixes = 0;
    let mut regressions = 0;
    let mut routes = Vec::with_capacity(scopes.len());
    for (scope, i) in scopes.iter().zip(selected) {
        let best = &scope.frontier[i];
        net_fixes += best.gain;
        regressions += best.regressions;
        routes.push(
            json!({"id":scope.id, "selected_id":best.id, "cases":scope.cases,
            "fixes":best.gain + best.regressions, "regressions":best.regressions}),
        );
    }
    json!({"role":"development_selection_only","baseline_id":baseline_id,
        "max_regressions":cap,"scopes":routes,"net_fixes":net_fixes,
        "fixes":net_fixes+regressions,"regressions":regressions})
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn allocates_the_regression_budget_across_scopes() {
        let mut doc: Value =
            serde_json::from_str(include_str!("../examples/scoped-route.json")).unwrap();
        let run = |input: &Value| {
            let out = scoped_route_document(input).unwrap();
            (
                out["scopes"][0]["selected_id"].clone(),
                out["scopes"][1]["selected_id"].clone(),
                out["net_fixes"].clone(),
                out["regressions"].clone(),
            )
        };
        assert_eq!(
            run(&doc),
            (json!("quick"), json!("specialist"), json!(4), json!(1))
        );
        doc["max_regressions"] = json!(0);
        assert_eq!(
            run(&doc),
            (json!("quick"), json!("default"), json!(1), json!(0))
        );
        doc["max_regressions"] = json!(u64::MAX);
        assert_eq!(
            run(&doc),
            (json!("specialist"), json!("specialist"), json!(5), json!(2))
        );
    }

    #[test]
    fn shared_frontier_matches_independent_budgets_in_user_order() {
        let mut doc: Value =
            serde_json::from_str(include_str!("../examples/scoped-route.json")).unwrap();
        let budgets = [u64::MAX, 0, 2, 1, 0, 3];
        let expected: Vec<_> = budgets
            .into_iter()
            .map(|b| {
                doc["max_regressions"] = json!(b);
                scoped_route_document(&doc).unwrap()
            })
            .collect();
        doc.as_object_mut().unwrap().remove("max_regressions");
        doc["schema"] = json!("perfit-rsi-scoped-route-sweep/v1");
        doc["regression_budgets"] = json!(budgets);
        assert_eq!(
            scoped_route_document(&doc).unwrap()["results"],
            json!(expected)
        );
        doc["regression_budgets"] = json!([]);
        assert!(scoped_route_document(&doc).is_err());
    }

    #[test]
    fn matches_exhaustive_routes_and_ties_across_budgets() {
        let mut rng = 938135u64;
        let mut binary = || {
            (0..17)
                .map(|_| {
                    rng = rng.wrapping_mul(6364136223846793005).wrapping_add(1);
                    if rng >> 63 == 0 {
                        '0'
                    } else {
                        '1'
                    }
                })
                .collect::<String>()
        };
        for _ in 0..25 {
            let mut rows = Vec::new();
            let mut choices = Vec::new();
            for scope in 0..4 {
                let base = binary();
                let mut options = vec![(0i64, 0i64)];
                let mut candidates = Vec::new();
                for i in 1..4 {
                    let bits = binary();
                    let mut gain = 0;
                    let mut lost = 0;
                    for (a, b) in base.bytes().zip(bits.bytes()) {
                        gain += i64::from(b) - i64::from(a);
                        lost += i64::from(a > b);
                    }
                    options.push((gain, lost));
                    candidates.push(json!({"id":i.to_string(),"scores":bits}));
                }
                choices.push(options);
                rows.push(json!({"id":scope.to_string(),"baseline":base,"candidates":candidates}));
            }
            for budget in [0, 1, 2, 4, 7, 16, 100] {
                // Earlier numeric codes prefer smaller priority at the latest differing scope.
                let mut best = (0, 0, 0usize);
                for code in 0..4usize.pow(4) {
                    let mut gain = 0;
                    let mut lost = 0;
                    for (d, options) in choices.iter().enumerate() {
                        let choice = options[(code >> (2 * d)) & 3];
                        gain += choice.0;
                        lost += choice.1;
                    }
                    if lost <= budget && (gain, -lost) > (best.0, best.1) {
                        best = (gain, -lost, code);
                    }
                }
                let doc = json!({"schema":"perfit-rsi-scoped-route/v1","baseline_id":"0",
                    "max_regressions":budget,"scopes":rows});
                let result = scoped_route_document(&doc).unwrap();
                assert_eq!(result["net_fixes"], json!(best.0));
                assert_eq!(result["regressions"], json!(-best.1));
                for (d, row) in result["scopes"].as_array().unwrap().iter().enumerate() {
                    assert_eq!(row["selected_id"], ((best.2 >> (2 * d)) & 3).to_string());
                }
            }
        }
    }

    #[test]
    fn validates_all_cells_and_ids_even_when_no_candidate_can_spend() {
        let mut doc = json!({"schema":"perfit-rsi-scoped-route/v1","baseline_id":"a",
            "max_regressions":0,"scopes":[{"id":"one","baseline":"101010101","candidates":[]}]});
        assert_eq!(
            scoped_route_document(&doc).unwrap()["scopes"][0]["selected_id"],
            "a"
        );
        for bits in ["000001x00", "00000000x", "00000000", "١0000000"] {
            doc["scopes"][0]["candidates"] = json!([{"id":"b","scores":bits}]);
            assert!(scoped_route_document(&doc).is_err());
        }
        doc["scopes"][0]["candidates"] = json!([{"id":"a","scores":"111111111"}]);
        assert!(scoped_route_document(&doc).is_err());
        doc["scopes"][0]["candidates"] = json!([]);
        let row = doc["scopes"][0].clone();
        doc["scopes"].as_array_mut().unwrap().push(row);
        assert!(scoped_route_document(&doc).is_err());
        doc["scopes"].as_array_mut().unwrap().pop();
        doc["max_regressions"] = json!(-1);
        assert!(scoped_route_document(&doc).is_err());
    }
}
