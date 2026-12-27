//! Repeated two-threshold queries over an immutable collection of scored rounds.
use crate::score_table::map_score_rounds;
use serde_json::{json, Value};
use std::collections::{BTreeMap, HashMap};

// Bound per-round auxiliary memory. Large or very sparse coordinate ranges use
// binary search and large two-dimensional grids fall back to a threshold sweep.
const DIRECT_AXIS_LIMIT: usize = 2048;
const GRID_LIMIT: usize = 16384;
const MISSING: i32 = i32::MAX;

struct Axis {
    values: Vec<i64>,
    first: i64,
    // Map consecutive integer thresholds to the first observed coordinate >= t.
    // The last entry is the sentinel for a threshold above all coordinates.
    direct: Vec<usize>,
}

impl Axis {
    fn new(mut values: Vec<i64>) -> Self {
        values.sort_unstable();
        values.dedup();
        let first = values[0];
        let span = i128::from(*values.last().unwrap()) - i128::from(first);
        let direct = if span < DIRECT_AXIS_LIMIT as i128 {
            let mut index = 0;
            let mut slots = Vec::with_capacity(span as usize + 2);
            for offset in 0..=span as i64 {
                let threshold = first + offset;
                while values[index] < threshold {
                    index += 1;
                }
                slots.push(index);
            }
            slots.push(values.len());
            slots
        } else {
            Vec::new()
        };
        Self {
            values,
            first,
            direct,
        }
    }

    #[inline]
    fn slot(&self, threshold: i64) -> usize {
        if self.direct.is_empty() {
            return self.values.partition_point(|&v| v < threshold);
        }
        let offset = threshold
            .saturating_sub(self.first)
            .clamp(0, self.direct.len() as i64 - 1);
        self.direct[offset as usize]
    }
}

struct Grid {
    required: Axis,
    control: Axis,
    stride: usize,
    first_candidate: Vec<i32>,
}

impl Grid {
    fn new(required: Axis, control: Axis, points: &[[i64; 2]]) -> Self {
        let stride = control.values.len() + 1;
        let mut grid = vec![MISSING; (required.values.len() + 1) * stride];
        for (priority, &[x, y]) in points.iter().enumerate() {
            let cell = required.slot(x) * stride + control.slot(y);
            grid[cell] = grid[cell].min(priority as i32);
        }
        // Each cell takes the earliest candidate over its upper-right rectangle.
        for x in (0..required.values.len()).rev() {
            for y in (0..control.values.len()).rev() {
                let cell = x * stride + y;
                grid[cell] = grid[cell].min(grid[cell + 1]).min(grid[cell + stride]);
            }
        }
        for slot in &mut grid {
            if *slot == MISSING {
                *slot = -1;
            }
        }
        Self {
            required,
            control,
            stride,
            first_candidate: grid,
        }
    }

    fn append_winners(&self, thresholds: &[[i64; 2]], output: &mut Vec<i32>) {
        output.extend(thresholds.iter().map(|&[x, y]| {
            self.first_candidate[self.required.slot(x) * self.stride + self.control.slot(y)]
        }));
    }
}

struct Sparse {
    // Sorted by decreasing required delta. The control coordinates are reversed
    // so all candidates satisfying a control threshold lie in a Fenwick prefix.
    by_required: Vec<(i64, usize, i32)>,
    control: Axis,
    // Fenwick nodes record changes in the earliest priority as the required
    // threshold falls. The optional index accelerates isolated queries.
    changes: Option<Vec<Vec<(i64, i32)>>>,
    // Four priority-ordered delta pairs fit in a 64-byte cache line.
    leading: Vec<[i64; 2]>,
}

impl Sparse {
    fn new(points: &[[i64; 2]], control: Axis) -> Self {
        let mut by_required: Vec<_> = points
            .iter()
            .enumerate()
            .map(|(i, &[x, y])| (x, control.values.len() - control.slot(y), i as i32))
            .collect();
        by_required.sort_unstable_by_key(|v| std::cmp::Reverse(v.0));
        let size = control.values.len();
        let changes = Self::breakpoints(&by_required, size);
        Self {
            by_required,
            control,
            changes,
            leading: points.iter().take(4).copied().collect(),
        }
    }

    fn breakpoints(points: &[(i64, usize, i32)], size: usize) -> Option<Vec<Vec<(i64, i32)>>> {
        // Limit auxiliary records to O(candidates), including adversarial rosters.
        let limit = points.len().saturating_mul(4);
        let mut entries = 0;
        let mut nodes: Vec<Vec<(i64, i32)>> = vec![Vec::new(); size + 1];
        for &(x, start, priority) in points {
            let mut node = start;
            while node <= size {
                let changes = &mut nodes[node];
                match changes.last_mut() {
                    Some((_, best)) if *best <= priority => (),
                    Some((last_x, best)) if *last_x == x => *best = priority,
                    _ => {
                        if entries == limit {
                            return None;
                        }
                        changes.push((x, priority));
                        entries += 1;
                    }
                }
                node += node & node.wrapping_neg();
            }
        }
        Some(nodes)
    }

    fn indexed_batch(&self, thresholds: &[[i64; 2]], output: &mut Vec<i32>) -> bool {
        let Some(changes) = self.changes.as_ref() else {
            return false;
        };
        // For large batches the sorted sweep amortizes its tree construction.
        if thresholds.len()
            > self.by_required.len() / self.by_required.len().ilog2().max(1) as usize
        {
            return false;
        }
        for &[x, y] in thresholds {
            if let Some(i) = self.leading.iter().position(|p| p[0] >= x && p[1] >= y) {
                output.push(i as i32);
                continue;
            }
            let mut node = self.control.values.len() - self.control.slot(y);
            let mut first = MISSING;
            while node > 0 {
                let records = &changes[node];
                let after = records.partition_point(|entry| entry.0 >= x);
                if after != 0 {
                    first = first.min(records[after - 1].1);
                }
                node &= node - 1;
            }
            output.push(if first == MISSING { -1 } else { first });
        }
        true
    }

    fn append_winners(&self, thresholds: &[[i64; 2]], order: &[usize], output: &mut Vec<i32>) {
        let start = output.len();
        output.resize(start + thresholds.len(), -1);
        let size = self.control.values.len();
        let mut tree = vec![MISSING; size + 1];
        let mut next = 0;
        for &idx in order {
            let [x, y] = thresholds[idx];
            while next < self.by_required.len() && self.by_required[next].0 >= x {
                let (_, mut node, priority) = self.by_required[next];
                while node <= size {
                    tree[node] = tree[node].min(priority);
                    node += node & node.wrapping_neg();
                }
                next += 1;
            }
            let mut first = MISSING;
            let mut node = size - self.control.slot(y);
            while node > 0 {
                first = first.min(tree[node]);
                node &= node - 1;
            }
            if first != MISSING {
                output[start + idx] = first;
            }
        }
    }
}

enum Lookup {
    Grid(Grid),
    Sparse(Sparse),
}

struct Round {
    id: String,
    candidates: Vec<String>,
    lookup: Lookup,
}

/// An exact retrospective index. Each round uses its frozen candidate priority
/// or, by default, lexicographic ID order. All queries use inclusive
/// integer minima on required and control candidate-minus-parent success counts.
pub struct SweepIndex {
    rounds: Vec<Round>,
}

impl SweepIndex {
    /// Accept the same frozen, fully validated table format as `screen_tables`.
    pub fn from_tables(tables: &Value) -> Result<Self, String> {
        Self::build(tables, None)
    }

    /// Build an index from a JSON table and optional JSON priority mapping.
    pub fn from_document(tables: &Value, priorities: Option<&Value>) -> Result<Self, String> {
        if let Some(raw) = priorities {
            let frozen: BTreeMap<String, Vec<String>> = serde::Deserialize::deserialize(raw)
                .map_err(|_| {
                    "expected priorities mapping round IDs to ordered candidate ID lists"
                })?;
            SweepIndex::from_tables_with_priorities(tables, &frozen)
        } else {
            SweepIndex::from_tables(tables)
        }
    }

    /// Apply the host's frozen candidate order. Every input round must have
    /// exactly one list containing each of its candidate IDs exactly once.
    pub fn from_tables_with_priorities(
        tables: &Value,
        priorities: &BTreeMap<String, Vec<String>>,
    ) -> Result<Self, String> {
        Self::build(tables, Some(priorities))
    }

    fn build(
        tables: &Value,
        priorities: Option<&BTreeMap<String, Vec<String>>>,
    ) -> Result<Self, String> {
        let rounds = map_score_rounds(tables, |row| {
            if row.candidates.len() > MISSING as usize {
                return Err("too many candidate IDs".into());
            }
            let (candidates, points): (Vec<String>, Vec<[i64; 2]>) =
                if let Some(mapping) = priorities {
                    let declared = mapping
                        .get(row.id)
                        .ok_or_else(|| format!("missing priorities for round {}", row.id))?;
                    let mut scores: HashMap<_, _> = row.candidates.into_iter().collect();
                    if declared.len() != scores.len() {
                        return Err(format!(
                            "{}: priorities must list every candidate exactly once",
                            row.id
                        ));
                    }
                    let points = declared
                        .iter()
                        .map(|id| {
                            scores.remove(id.as_str()).ok_or_else(|| {
                                format!("{}: invalid or repeated candidate {id}", row.id)
                            })
                        })
                        .collect::<Result<Vec<_>, _>>()?;
                    (declared.clone(), points)
                } else {
                    let mut scores = row.candidates;
                    scores.sort_unstable_by(|(a, _), (b, _)| a.cmp(b));
                    scores
                        .into_iter()
                        .map(|(id, deltas)| (id.to_owned(), deltas))
                        .unzip()
                };
            let required = Axis::new(points.iter().map(|p| p[0]).collect());
            let control = Axis::new(points.iter().map(|p| p[1]).collect());
            let cells = (required.values.len() + 1).saturating_mul(control.values.len() + 1);
            let lookup = if cells <= GRID_LIMIT {
                Lookup::Grid(Grid::new(required, control, &points))
            } else {
                Lookup::Sparse(Sparse::new(&points, control))
            };
            Ok(Round {
                id: row.id.to_owned(),
                candidates,
                lookup,
            })
        })?;
        if priorities.is_some_and(|mapping| mapping.len() != rounds.len()) {
            return Err("priorities must cover exactly the input rounds".into());
        }
        Ok(Self { rounds })
    }

    /// Return one zero-based candidate priority per (round, threshold), in
    /// round-major order, or -1 if no candidate satisfies both thresholds.
    pub fn firsts(&self, thresholds: &[[i64; 2]]) -> Result<Vec<i32>, String> {
        let size = self
            .rounds
            .len()
            .checked_mul(thresholds.len())
            .ok_or("sweep output too large")?;
        let mut result = Vec::new();
        result
            .try_reserve_exact(size)
            .map_err(|_| "sweep output too large")?;
        let mut order = None;
        for round in &self.rounds {
            match &round.lookup {
                Lookup::Grid(grid) => grid.append_winners(thresholds, &mut result),
                Lookup::Sparse(sparse) if sparse.indexed_batch(thresholds, &mut result) => (),
                Lookup::Sparse(sparse) => {
                    let sorted = order.get_or_insert_with(|| {
                        let mut idx: Vec<_> = (0..thresholds.len()).collect();
                        idx.sort_unstable_by_key(|&i| std::cmp::Reverse(thresholds[i][0]));
                        idx
                    });
                    sparse.append_winners(thresholds, sorted, &mut result);
                }
            }
        }
        Ok(result)
    }

    /// Serialize the frozen round and candidate order once for JSON clients.
    pub fn round_manifest(&self) -> Value {
        Value::Array(
            self.round_candidates()
                .map(|(id, candidates)| json!({"id": id, "candidates": candidates}))
                .collect(),
        )
    }

    /// Evaluate signed threshold pairs and return round-major JSON winner rows.
    pub fn winners_json(&self, thresholds: &Value) -> Result<Value, String> {
        let pairs = parse_thresholds(thresholds)?;
        let flat = self.firsts(&pairs)?;
        let width = pairs.len();
        Ok(Value::Array(
            (0..self.rounds.len())
                .map(|i| json!(&flat[i * width..(i + 1) * width]))
                .collect(),
        ))
    }

    /// Round ID and candidate IDs in the exact order used by `firsts`.
    pub fn round_candidates(&self) -> impl Iterator<Item = (&str, &[String])> {
        self.rounds
            .iter()
            .map(|r| (r.id.as_str(), r.candidates.as_slice()))
    }
}

/// Parse a JSON array of signed integer threshold pairs.
fn parse_thresholds(value: &Value) -> Result<Vec<[i64; 2]>, String> {
    let pairs = value.as_array().ok_or("expected array of thresholds")?;
    pairs
        .iter()
        .map(|p| {
            let v = p
                .as_array()
                .filter(|a| a.len() == 2)
                .ok_or("expected a pair of signed thresholds")?;
            Ok([
                v[0].as_i64().ok_or("expected signed required threshold")?,
                v[1].as_i64().ok_or("expected signed control threshold")?,
            ])
        })
        .collect()
}

/// JSON front end for the retrospective table sweep.
pub fn sweep_document(doc: &Value) -> Result<Value, String> {
    let priorities = doc.get("priorities");
    let fields = 3 + usize::from(priorities.is_some());
    if doc["schema"] != "perfit-rsi-sweep/v1" || doc.as_object().map(|v| v.len()) != Some(fields) {
        return Err("expected perfit-rsi-sweep/v1 with tables and thresholds".into());
    }
    let index = SweepIndex::from_document(&doc["tables"], priorities)?;
    Ok(
        json!({"role":"descriptive_only","rounds":index.round_manifest(),
        "winners":index.winners_json(&doc["thresholds"])?}),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn both_lookup_paths_match_exhaustive_inclusive_scan() {
        let points = vec![[1, -2], [3, 4], [1, -2], [0, 5], [-5, 1], [4, -1]];
        let thresholds: Vec<_> = (-7..=7)
            .flat_map(|x| (-7..=7).map(move |y| [x, y]))
            .chain([
                [i64::MIN, i64::MAX],
                [i64::MAX, i64::MIN],
                [i64::MIN, i64::MIN],
                [3, 4],
                [3, 4],
            ])
            .collect();
        let expected: Vec<_> = thresholds
            .iter()
            .map(|&[x, y]| {
                points
                    .iter()
                    .position(|v| v[0] >= x && v[1] >= y)
                    .map_or(-1, |i| i as i32)
            })
            .collect();
        let axis = |k: usize| Axis::new(points.iter().map(|p| p[k]).collect());
        let mut grid = vec![];
        Grid::new(axis(0), axis(1), &points).append_winners(&thresholds, &mut grid);
        assert_eq!(grid, expected);
        let mut ord: Vec<_> = (0..thresholds.len()).collect();
        ord.sort_unstable_by_key(|&i| std::cmp::Reverse(thresholds[i][0]));
        let mut sparse = vec![];
        Sparse::new(&points, axis(1)).append_winners(&thresholds, &ord, &mut sparse);
        assert_eq!(sparse, expected);
        let wide = Axis::new(vec![i64::MAX, i64::MIN, 0]);
        assert_eq!(wide.slot(i64::MAX), 2);
        assert_eq!(wide.slot(-1), 1);
    }

    #[test]
    fn sparse_breakpoints_match_scan_at_ties_and_boundaries() {
        let n = 512;
        let points: Vec<_> = (0..n)
            .map(|i| [((i * 83) % n) / 2, ((i * 137) % n) / 3])
            .collect();
        let sparse = Sparse::new(&points, Axis::new(points.iter().map(|p| p[1]).collect()));
        assert!(sparse.changes.is_some());
        for x in (-2..260).chain([i64::MIN, i64::MAX]) {
            for y in [-1, 0, 13, 79, 170, i64::MAX] {
                let mut result = Vec::new();
                assert!(sparse.indexed_batch(&[[x, y]], &mut result));
                let first = points.iter().position(|p| p[0] >= x && p[1] >= y);
                assert_eq!(result, vec![first.map_or(-1, |i| i as i32)]);
            }
        }

        let descending: Vec<_> = (0..n).map(|i| [i, i]).collect();
        let capped = Sparse::new(
            &descending,
            Axis::new(descending.iter().map(|p| p[1]).collect()),
        );
        assert!(capped.changes.is_none());
        assert!(!capped.indexed_batch(&[[5, 7]], &mut Vec::new()));
        let mut result = Vec::new();
        capped.append_winners(&[[5, 7]], &[0], &mut result);
        assert_eq!(result, vec![7]);
    }

    #[test]
    fn large_round_uses_sparse_path_and_keeps_round_major_output() {
        let mut table = serde_json::Map::new();
        let n = 130;
        let bits = |k: usize| "1".repeat(k) + &"0".repeat(n - k);
        table.insert(
            "parent".into(),
            json!({"required":bits(0),"control":bits(0)}),
        );
        for i in 0..=n {
            table.insert(
                format!("v{i:03}"),
                json!({"required":bits(i),"control":bits(n-i)}),
            );
        }
        let documents = json!({"schema":"perfit-rsi-score-tables/v1","rounds":[
            {"id":"large","requirements":{"required":1,"control":0},"table":table},
            {"id":"small","requirements":{"required":1,"control":0},
             "table":{"parent":{"required":"1","control":"0"},"v":{"required":"0","control":"1"}}}
        ]});
        let index = SweepIndex::from_tables(&documents).unwrap();
        assert!(matches!(index.rounds[0].lookup, Lookup::Sparse(_)));
        assert_eq!(
            index
                .firsts(&[[73, 57], [0, 130], [73, 58], [-1, 1]])
                .unwrap(),
            vec![73, 0, -1, 0, -1, -1, -1, 0]
        );
    }

    #[test]
    fn preserves_priority_and_rejects_invalid_scores_and_thresholds() {
        let doc = json!({"schema":"perfit-rsi-sweep/v1","tables":{"schema":"perfit-rsi-score-tables/v1",
            "rounds":[{"id":"r","table":{"z":{"required":"11","control":"10"},
                    "a":{"required":"11","control":"11"},"parent":{"required":"10","control":"11"}},
                "requirements":{"required":123,"control":-10}}]},
            "thresholds":[[1,-1],[2,0],[1,0],[1,-1]]});
        assert_eq!(
            sweep_document(&doc).unwrap(),
            json!({"role":"descriptive_only",
            "rounds":[{"id":"r","candidates":["a","z"]}],"winners":[[0,-1,0,0]]})
        );
        let mut reversed = doc.clone();
        reversed["priorities"] = json!({"r":["z","a"]});
        let report = sweep_document(&reversed).unwrap();
        assert_eq!(report["rounds"][0]["candidates"], json!(["z", "a"]));
        assert_eq!(report["winners"], json!([[0, -1, 1, 0]]));
        for invalid in [
            json!(null),
            json!({}),
            json!({"t":["a","z"]}),
            json!({"r":["z"]}),
            json!({"r":["z","z"]}),
            json!({"r":["parent","a"]}),
            json!({"r":["a","z"],"extra":[]}),
        ] {
            reversed["priorities"] = invalid;
            assert!(sweep_document(&reversed).is_err());
        }
        let mut bad = doc.clone();
        bad["thresholds"] = json!([[1, -1, 0]]);
        assert!(sweep_document(&bad).is_err());
        bad["thresholds"] = json!([]);
        assert_eq!(sweep_document(&bad).unwrap()["winners"], json!([[]]));
        bad["tables"]["rounds"][0]["table"]["z"]["control"] = json!("1x");
        assert!(sweep_document(&bad).is_err());
    }
}
