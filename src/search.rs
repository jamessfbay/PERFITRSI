//! Exact, budgeted search over a frozen binary task table with a lazy host scorer.
use serde_json::{json, Value};
use std::{
    collections::{HashMap, HashSet},
    fmt,
};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Split {
    Required,
    Control,
}

impl Split {
    pub fn name(self) -> &'static str {
        match self {
            Self::Required => "required",
            Self::Control => "control",
        }
    }
}

/// Choose the order of reads. All policies certify the same decisions.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum ReadOrder {
    Parent,
    History,
    SessionHistory,
}

pub struct SearchPlan<'a> {
    /// Frozen candidate priority. The reserved scorer ID "parent" identifies the baseline.
    pub candidates: &'a [&'a str],
    /// Counts and minimum candidate-minus-parent totals in required, control order.
    pub sizes: [usize; 2],
    pub minimum_deltas: [i64; 2],
    pub budget: usize,
    pub order: ReadOrder,
}

#[derive(Debug)]
pub enum SearchError {
    InvalidPlan(String),
    Scorer(String),
}

impl fmt::Display for SearchError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::InvalidPlan(s) => write!(f, "invalid search plan: {s}"),
            Self::Scorer(s) => write!(f, "scorer error: {s}"),
        }
    }
}

impl std::error::Error for SearchError {}

struct Panel {
    // Counts include the parent and only candidate cells previously queried.
    observations: Vec<(u64, u64)>, // failures, observations
    parent_sum: i128,
}

trait Scores {
    fn width(&self) -> usize {
        1
    }
    fn prefetch(
        &mut self,
        _id: &str,
        _split: Split,
        _indices: &[usize],
    ) -> Result<(), SearchError> {
        Ok(())
    }

    fn read(&mut self, id: &str, split: Split, index: usize) -> Result<Option<bool>, SearchError>;
    fn history(&self, _id: &str, _split: Split, _size: usize) -> Option<Vec<(u64, u64)>> {
        None
    }
}

impl<F> Scores for F
where
    F: FnMut(&str, Split, usize) -> Result<Option<bool>, SearchError>,
{
    fn read(&mut self, id: &str, split: Split, index: usize) -> Result<Option<bool>, SearchError> {
        self(id, split, index)
    }
}

impl Panel {
    fn read_parent(
        n: usize,
        split: Split,
        read: &mut dyn Scores,
    ) -> Result<Option<Self>, SearchError> {
        let mut panel = Self {
            observations: Vec::new(),
            parent_sum: 0,
        };
        let width = read.width();
        for i in 0..n {
            if width > 1 && i % width == 0 {
                let indices: Vec<_> = (i..n.min(i.saturating_add(width))).collect();
                read.prefetch("parent", split, &indices)?;
            }
            let Some(value) = read.read("parent", split, i)? else {
                return Ok(None);
            };
            panel.observations.push((u64::from(!value), 1));
            panel.parent_sum += i128::from(value);
        }
        Ok(Some(panel))
    }

    fn qualifies(
        &mut self,
        id: &str,
        split: Split,
        min_delta: i64,
        order: ReadOrder,
        read: &mut dyn Scores,
    ) -> Result<Option<bool>, SearchError> {
        let target = self.parent_sum + i128::from(min_delta);
        let n = self.observations.len();
        let mut successes = 0i128;
        let mut remaining = n as i128;
        if target <= 0 || target > remaining {
            return Ok(Some(target <= 0));
        }
        let mut indices: Vec<_> = (0..n).collect();
        // Stable sort resolves ties by the frozen task index. Cross-multiplication
        // avoids rounding when two estimates coincide.
        let prior = if order == ReadOrder::SessionHistory {
            read.history(id, split, n)
        } else {
            None
        };
        let counts = prior.as_deref().unwrap_or(&self.observations);
        indices.sort_by(|&i, &j| {
            let (a, b) = counts[i];
            let (c, d) = counts[j];
            let cmp = ((1 + u128::from(a)) * (2 + u128::from(d)))
                .cmp(&((1 + u128::from(c)) * (2 + u128::from(b))));
            if split == Split::Required {
                cmp.reverse()
            } else {
                cmp
            }
        });
        let width = read.width();
        let mut next_batch = 0;
        for (pos, &i) in indices.iter().enumerate() {
            if width > 1 && pos == next_batch {
                // Even if every next result is a success (or a failure), the
                // decision cannot be known before both of these distances allow it.
                let until_pass = target - successes;
                let until_fail = successes + remaining - target + 1;
                let count = until_pass.min(until_fail).min(width as i128) as usize;
                next_batch = pos + count;
                read.prefetch(id, split, &indices[pos..next_batch])?;
            }
            let Some(value) = read.read(id, split, i)? else {
                return Ok(None);
            };
            if order != ReadOrder::Parent {
                self.observations[i].0 += u64::from(!value);
                self.observations[i].1 += 1;
            }
            successes += i128::from(value);
            remaining -= 1;
            if successes >= target {
                return Ok(Some(true));
            }
            if successes + remaining < target {
                return Ok(Some(false));
            }
        }
        unreachable!("a complete binary row has a definite decision")
    }
}

/// Find the first candidate satisfying both thresholds, reading each requested
/// cell once. A host must keep task IDs, versions and binary outcomes fixed
/// throughout one call. An exhausted budget yields an explicit undecided result.
pub fn search_with<F>(plan: &SearchPlan<'_>, mut score: F) -> Result<Value, SearchError>
where
    F: FnMut(&str, Split, usize) -> Result<bool, String>,
{
    let mut cells = 0;
    let mut read = |id: &str, split: Split, i: usize| {
        if cells == plan.budget {
            return Ok(None);
        }
        cells += 1;
        score(id, split, i).map(Some).map_err(SearchError::Scorer)
    };
    let mut report = decide(plan, &mut read)?;
    report["cells_read"] = json!(cells);
    Ok(report)
}

/// An in-memory cache scoped to one immutable scorer, task order and environment.
/// Version IDs must identify deterministic outputs in that context.
/// Drop the session whenever any of those inputs changes.
pub struct SearchSession {
    context: String,
    sizes: [usize; 2],
    totals: [HashMap<usize, (u64, u64)>; 2],
    versions: HashMap<String, [HashMap<usize, bool>; 2]>,
}

impl SearchSession {
    pub fn new(context: &str, sizes: [usize; 2]) -> Result<Self, SearchError> {
        if context.trim().is_empty() || sizes.contains(&0) {
            return Err(SearchError::InvalidPlan(
                "expected a frozen context ID and positive sizes".into(),
            ));
        }
        Ok(Self {
            context: context.to_owned(),
            sizes,
            versions: HashMap::new(),
            totals: Default::default(),
        })
    }

    /// Charge the round budget only on cache misses. Scorer errors never populate a cell.
    pub fn search<F>(
        &mut self,
        context: &str,
        parent_version: &str,
        plan: &SearchPlan<'_>,
        mut score: F,
    ) -> Result<Value, SearchError>
    where
        F: FnMut(&str, Split, usize) -> Result<bool, String>,
    {
        self.run(context, parent_version, plan, Host::Scalar(&mut score))
    }

    /// Request only cells that the scalar policy must read before its earliest
    /// possible stopping point. The callback returns one boolean per input index
    /// in the same order. Hits are never dispatched to the host.
    pub fn search_batched<F>(
        &mut self,
        context: &str,
        parent_version: &str,
        plan: &SearchPlan<'_>,
        width: usize,
        mut score: F,
    ) -> Result<Value, SearchError>
    where
        F: FnMut(&str, Split, &[usize]) -> Result<Vec<bool>, String>,
    {
        if !(1..=4096).contains(&width) {
            return Err(SearchError::InvalidPlan(
                "batch size must be between 1 and 4096".into(),
            ));
        }
        self.run(
            context,
            parent_version,
            plan,
            Host::Batch {
                width,
                query: &mut score,
            },
        )
    }

    fn run(
        &mut self,
        context: &str,
        parent_version: &str,
        plan: &SearchPlan<'_>,
        host: Host<'_>,
    ) -> Result<Value, SearchError> {
        if self.context != context
            || self.sizes != plan.sizes
            || parent_version.trim().is_empty()
            || plan.candidates.contains(&parent_version)
        {
            return Err(SearchError::InvalidPlan(
                "context, task counts or parent version inconsistent with round".into(),
            ));
        }
        let mut reader = SessionReader {
            session: self,
            parent: parent_version,
            host,
            budget: plan.budget,
            charged: 0,
            visited: 0,
            calls: 0,
        };
        let mut report = decide(plan, &mut reader)?;
        report["cells_read"] = json!(reader.charged);
        report["cache_hits"] = json!(reader.visited - reader.charged);
        if matches!(reader.host, Host::Batch { .. }) {
            report["host_calls"] = json!(reader.calls);
        }
        Ok(report)
    }
}

type ScalarFn<'a> = dyn FnMut(&str, Split, usize) -> Result<bool, String> + 'a;
type BatchFn<'a> = dyn FnMut(&str, Split, &[usize]) -> Result<Vec<bool>, String> + 'a;
enum Host<'a> {
    Scalar(&'a mut ScalarFn<'a>),
    Batch {
        width: usize,
        query: &'a mut BatchFn<'a>,
    },
}

struct SessionReader<'a, 'b> {
    session: &'a mut SearchSession,
    parent: &'a str,
    host: Host<'b>,
    budget: usize,
    charged: usize,
    visited: usize,
    calls: usize,
}

impl SessionReader<'_, '_> {
    fn cached(&self, version: &str, group: usize, i: usize) -> Option<bool> {
        self.session
            .versions
            .get(version)?
            .get(group)?
            .get(&i)
            .copied()
    }

    fn record(&mut self, version: &str, group: usize, indices: &[usize], values: &[bool]) {
        if !self.session.versions.contains_key(version) {
            self.session
                .versions
                .insert(version.to_owned(), Default::default());
        }
        let row = &mut self.session.versions.get_mut(version).unwrap()[group];
        for (&i, &value) in indices.iter().zip(values) {
            row.insert(i, value);
            let count = self.session.totals[group].entry(i).or_default();
            count.0 += u64::from(!value);
            count.1 += 1;
        }
        self.charged += indices.len();
        self.calls += 1;
    }
}

impl Scores for SessionReader<'_, '_> {
    fn width(&self) -> usize {
        match self.host {
            Host::Scalar(_) => 1,
            Host::Batch { width, .. } => width,
        }
    }

    fn prefetch(&mut self, arm: &str, split: Split, indices: &[usize]) -> Result<(), SearchError> {
        let version = if arm == "parent" { self.parent } else { arm };
        let group = usize::from(split == Split::Control);
        let missing: Vec<_> = indices
            .iter()
            .copied()
            .filter(|&i| self.cached(version, group, i).is_none())
            .take(self.budget - self.charged)
            .collect();
        if missing.is_empty() {
            return Ok(());
        }
        let Host::Batch { query, .. } = &mut self.host else {
            unreachable!()
        };
        let values = query(version, split, &missing).map_err(SearchError::Scorer)?;
        if values.len() != missing.len() {
            return Err(SearchError::Scorer(
                "batch response length differs from requested indices".into(),
            ));
        }
        self.record(version, group, &missing, &values);
        Ok(())
    }

    fn read(&mut self, arm: &str, split: Split, i: usize) -> Result<Option<bool>, SearchError> {
        let version = if arm == "parent" { self.parent } else { arm };
        let group = usize::from(split == Split::Control);
        if let Some(value) = self.cached(version, group, i) {
            self.visited += 1;
            return Ok(Some(value));
        }
        if self.charged == self.budget {
            return Ok(None);
        }
        let value = match &mut self.host {
            Host::Scalar(query) => {
                let value = query(version, split, i).map_err(SearchError::Scorer)?;
                self.record(version, group, &[i], &[value]);
                value
            }
            Host::Batch { .. } => {
                self.prefetch(arm, split, &[i])?;
                self.cached(version, group, i).unwrap()
            }
        };
        self.visited += 1;
        Ok(Some(value))
    }

    fn history(&self, id: &str, split: Split, n: usize) -> Option<Vec<(u64, u64)>> {
        // The parent has already been read and contributes exactly once. Exclude
        // this candidate's cached cells when predicting its order of reads.
        let group = usize::from(split == Split::Control);
        let own = self.session.versions.get(id).map(|v| &v[group]);
        Some(
            (0..n)
                .map(|i| {
                    let (f, t) = self.session.totals[group][&i];
                    match own.and_then(|row| row.get(&i)) {
                        Some(v) => (f - u64::from(!*v), t - 1),
                        None => (f, t),
                    }
                })
                .collect(),
        )
    }
}

fn decide(plan: &SearchPlan<'_>, read: &mut dyn Scores) -> Result<Value, SearchError> {
    let mut seen = HashSet::new();
    if plan.candidates.is_empty()
        || plan.sizes.contains(&0)
        || plan
            .candidates
            .iter()
            .any(|id| id.trim().is_empty() || *id == "parent" || !seen.insert(*id))
    {
        return Err(SearchError::InvalidPlan(
            "expected positive task counts and unique, nonempty candidate IDs distinct from parent"
                .into(),
        ));
    }
    let mut panels: [Option<Panel>; 2] = [None, None];
    let mut terminal = "none_qualified";
    let mut accepted = None;
    'candidates: for id in plan.candidates {
        for (p, split) in [Split::Required, Split::Control].into_iter().enumerate() {
            let delta = plan.minimum_deltas[p] as i128;
            let n = plan.sizes[p] as i128;
            if delta <= -n {
                continue;
            }
            if delta > n {
                continue 'candidates;
            }
            if panels[p].is_none() {
                panels[p] = Panel::read_parent(plan.sizes[p], split, read)?;
            }
            let decision = match &mut panels[p] {
                Some(panel) => {
                    panel.qualifies(id, split, plan.minimum_deltas[p], plan.order, read)?
                }
                None => None,
            };
            match decision {
                None => {
                    terminal = "budget_exhausted";
                    break 'candidates;
                }
                Some(false) => continue 'candidates,
                Some(true) => (),
            }
        }
        accepted = Some(*id);
        terminal = "qualified";
        break;
    }
    Ok(json!({"role":"finite_table_screen_only","terminal":terminal,"candidate":accepted}))
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn cache_binds_context_preserves_zero_budget_and_skips_failed_reads() {
        let mut s = SearchSession::new("fixture:a", [2, 1]).unwrap();
        let mut p = SearchPlan {
            candidates: &["b"],
            sizes: [2, 1],
            minimum_deltas: [1, 0],
            budget: 1,
            order: ReadOrder::SessionHistory,
        };
        let err = s
            .search("fixture:a", "a", &p, |_, _, _| Err("interrupted".into()))
            .unwrap_err();
        assert!(matches!(err, SearchError::Scorer(_)));
        let score = |id: &str, _: Split, _: usize| Ok(id == "b");
        let part = s.search("fixture:a", "a", &p, score).unwrap();
        assert_eq!(part["terminal"], "budget_exhausted");
        assert_eq!(part["cells_read"], 1);
        assert_eq!(part["cache_hits"], 0);
        p.budget = 10;
        let done = s.search("fixture:a", "a", &p, score).unwrap();
        assert_eq!(done["candidate"], "b");
        assert_eq!(done["cache_hits"], 1);
        p.budget = 0;
        let repeated = s
            .search("fixture:a", "a", &p, |_, _, _| panic!("unexpected charge"))
            .unwrap();
        assert_eq!(repeated["cells_read"], 0);
        assert_eq!(repeated["candidate"], "b");
        assert!(s.search("fixture:b", "a", &p, score).is_err());
        assert!(s.search("fixture:a", "b", &p, score).is_err());
        p.sizes[1] += 1;
        assert!(s.search("fixture:a", "a", &p, score).is_err());
    }

    #[test]
    fn exact_over_all_small_tables_and_budgets() {
        for mask in 0..4096u32 {
            let cell = |id: &str, s: Split, i: usize| {
                let arm = match id {
                    "parent" => 0,
                    "a" => 1,
                    _ => 2,
                };
                mask & (1 << (arm * 4 + usize::from(s == Split::Control) * 2 + i)) != 0
            };
            let sum = |id, s| (0..2).filter(|i| cell(id, s, *i)).count() as i64;
            let expected = ["a", "b"].into_iter().find(|id| {
                sum(id, Split::Required) > sum("parent", Split::Required)
                    && sum(id, Split::Control) >= sum("parent", Split::Control)
            });
            for order in [ReadOrder::Parent, ReadOrder::History] {
                for budget in [3, 12] {
                    let p = SearchPlan {
                        candidates: &["a", "b"],
                        sizes: [2, 2],
                        minimum_deltas: [1, 0],
                        budget,
                        order,
                    };
                    let mut seen = HashSet::new();
                    let r = search_with(&p, |id, s, i| {
                        assert!(seen.insert((id.to_string(), s.name(), i)));
                        Ok(cell(id, s, i))
                    })
                    .unwrap();
                    assert_eq!(seen.len(), r["cells_read"].as_u64().unwrap() as usize);
                    if r["terminal"] == "budget_exhausted" {
                        assert!(budget < 12);
                        assert_eq!(budget, seen.len())
                    } else {
                        assert_eq!(r["candidate"].as_str(), expected);
                    }
                }
            }
        }
    }
}
