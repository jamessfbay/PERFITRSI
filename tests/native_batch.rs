use perfit_rsi::{ReadOrder, SearchError, SearchPlan, SearchSession, Split};
use serde_json::Value;
use std::collections::HashSet;

const CONTEXT: &str = "frozen-host/v1";
const SIZES: [usize; 2] = [73, 37];
const CANDIDATES: [&str; 4] = ["no-primary", "no-control", "good", "later"];

fn score(version: &str, split: Split, index: usize) -> bool {
    let group = usize::from(split == Split::Control);
    assert!(index < SIZES[group]);
    match version {
        "baseline" => index % 5 < 3,
        "no-primary" => split == Split::Control,
        "no-control" => split == Split::Required,
        "good" | "later" => true,
        _ => panic!("unexpected version {version}"),
    }
}

fn plan<'a>(candidates: &'a [&'a str], budget: usize, order: ReadOrder) -> SearchPlan<'a> {
    SearchPlan {
        candidates,
        sizes: SIZES,
        minimum_deltas: [1, 0],
        budget,
        order,
    }
}

struct Hosts {
    scalar: SearchSession,
    batched: SearchSession,
    paid: HashSet<(String, &'static str, usize)>,
}

impl Hosts {
    fn new() -> Self {
        Self {
            scalar: SearchSession::new(CONTEXT, SIZES).unwrap(),
            batched: SearchSession::new(CONTEXT, SIZES).unwrap(),
            paid: HashSet::new(),
        }
    }

    fn compare(&mut self, parent: &str, plan: &SearchPlan<'_>, width: usize) -> Value {
        let mut expected = Vec::new();
        let scalar_report = self
            .scalar
            .search(CONTEXT, parent, plan, |id, split, i| {
                expected.push((id.to_owned(), split.name(), i));
                Ok(score(id, split, i))
            })
            .unwrap();

        let mut actual = Vec::new();
        let mut calls = 0;
        let mut report = self
            .batched
            .search_batched(CONTEXT, parent, plan, width, |id, split, indices| {
                calls += 1;
                assert!((1..=width).contains(&indices.len()));
                let mut scores = Vec::new();
                for &i in indices {
                    let position = (id.to_owned(), split.name(), i);
                    assert!(
                        self.paid.insert(position.clone()),
                        "repeat charge {position:?}"
                    );
                    actual.push(position);
                    scores.push(score(id, split, i));
                }
                Ok(scores)
            })
            .unwrap();
        let reported_calls = report
            .as_object_mut()
            .unwrap()
            .remove("host_calls")
            .unwrap();
        assert_eq!(reported_calls, calls);
        assert_eq!(report, scalar_report);
        assert_eq!(
            actual, expected,
            "paid reads differ at budget {}",
            plan.budget
        );
        assert_eq!(report["cells_read"], actual.len());
        assert!(actual.len() <= plan.budget);
        if width == 1 {
            assert_eq!(calls, actual.len())
        }
        report
    }
}

#[test]
fn first_winner_and_all_rejected_paths_match_for_partial_and_full_budgets() {
    for width in [1, 32] {
        for order in [
            ReadOrder::Parent,
            ReadOrder::History,
            ReadOrder::SessionHistory,
        ] {
            for budget in [
                0, 1, 31, 32, 33, 72, 73, 74, 99, 111, 147, 180, 200, 240, 275, 320, 600,
            ] {
                let mut hosts = Hosts::new();
                let report = hosts.compare("baseline", &plan(&CANDIDATES, budget, order), width);
                assert!(!hosts.paid.iter().any(|(id, _, _)| id == "later"));
                if budget < SIZES[0] {
                    assert_eq!(report["terminal"], "budget_exhausted");
                    assert_eq!(report["cells_read"], budget);
                }
                if budget == 600 {
                    assert_eq!(report["candidate"], "good");
                    assert_eq!(report["terminal"], "qualified");
                    assert!(!hosts
                        .paid
                        .iter()
                        .any(|(id, split, _)| id == "no-primary" && *split == "control"));
                    let mut all_fail = Hosts::new();
                    let result =
                        all_fail.compare("baseline", &plan(&CANDIDATES[..2], budget, order), width);
                    assert_eq!(result["terminal"], "none_qualified");
                }
            }
        }
    }
}

#[test]
fn partial_receipts_and_changing_parent_preserve_every_new_paid_position() {
    for width in [1, 32] {
        let mut hosts = Hosts::new();
        let mut p = plan(&CANDIDATES, 84, ReadOrder::SessionHistory);
        assert_eq!(
            hosts.compare("baseline", &p, width)["terminal"],
            "budget_exhausted"
        );
        p.budget = 7;
        let continued = hosts.compare("baseline", &p, width);
        assert_eq!(continued["cells_read"], 7);
        assert!(continued["cache_hits"].as_u64().unwrap() >= 73);
        p.budget = 600;
        assert_eq!(hosts.compare("baseline", &p, width)["candidate"], "good");

        // The earlier candidate becomes the new parent. Swap candidate order and
        // request just a few as-yet unseen scores before completing this round.
        let mut changed = plan(
            &["no-control", "baseline", "good"],
            3,
            ReadOrder::SessionHistory,
        );
        changed.minimum_deltas = [1, -10];
        assert_eq!(
            hosts.compare("no-primary", &changed, width)["cells_read"],
            3
        );
        changed.budget = 600;
        assert_eq!(
            hosts.compare("no-primary", &changed, width)["candidate"],
            "good"
        );

        // This fixed ordering permits a complete decision on a repeated plan
        // using only cached scores, even when no further read is allowed.
        let mut fixed = plan(&CANDIDATES, 600, ReadOrder::Parent);
        assert_eq!(
            hosts.compare("baseline", &fixed, width)["candidate"],
            "good"
        );
        fixed.budget = 0;
        let hot = hosts.compare("baseline", &fixed, width);
        assert_eq!(hot["terminal"], "qualified");
        assert_eq!(hot["cells_read"], 0);
    }
}

#[test]
fn bad_batch_receipt_is_atomic_and_prior_valid_batch_survives_retry() {
    let p = plan(&CANDIDATES, 600, ReadOrder::Parent);
    for bad_length in [Some(31), Some(33), None] {
        let mut session = SearchSession::new(CONTEXT, SIZES).unwrap();
        let mut calls = 0;
        let mut rejected_indices = Vec::new();
        let failed = session.search_batched(CONTEXT, "baseline", &p, 32, |id, split, indices| {
            calls += 1;
            assert_eq!(indices.len(), 32);
            if calls == 2 {
                rejected_indices = indices.to_vec();
                return bad_length
                    .map(|n| vec![true; n])
                    .ok_or_else(|| "scorer unavailable".into());
            }
            Ok(indices.iter().map(|&i| score(id, split, i)).collect())
        });
        assert!(matches!(failed, Err(SearchError::Scorer(_))));
        assert_eq!(calls, 2);

        let mut retry_reads = Vec::new();
        let report = session
            .search_batched(CONTEXT, "baseline", &p, 32, |id, split, indices| {
                retry_reads.extend(indices.iter().map(|&i| (id.to_owned(), split.name(), i)));
                Ok(indices.iter().map(|&i| score(id, split, i)).collect())
            })
            .unwrap();
        let first_retry: Vec<_> = rejected_indices
            .iter()
            .map(|&i| ("baseline".to_string(), "required", i))
            .collect();
        assert_eq!(&retry_reads[..32], &first_retry);
        assert!(!retry_reads
            .iter()
            .any(|(id, split, i)| id == "baseline" && *split == "required" && *i < 32));
        assert_eq!(report["candidate"], "good");
    }
}
