//! Compare reusable Rust screening paths on a synthetic large candidate roster.
use perfit_rsi::SweepIndex;
use serde_json::{json, Value};
use std::{hint::black_box, time::Instant};

const N: usize = 2048;
const COUNTS: [usize; 3] = [1, 256, 16384];

fn table() -> Value {
    let bits = |k| "1".repeat(k) + &"0".repeat(N - k);
    let mut table = serde_json::Map::new();
    table.insert(
        "parent".into(),
        json!({"required":bits(N/2), "control":bits(N/2)}),
    );
    for i in 0..N {
        let x = (i * 613) % N;
        let y = (i * 659 + 131) % N;
        table.insert(
            format!("c{i:04}"),
            json!({"required":bits(x), "control":bits(y)}),
        );
    }
    json!({"schema":"perfit-rsi-score-tables/v1","rounds":[{"id":"large",
        "requirements":{"required":0,"control":0},"table":table}]})
}

fn scan_points(tables: &Value) -> Vec<[i64; 2]> {
    let rows = tables["rounds"][0]["table"].as_object().unwrap();
    let total = |row: &Value, key: &str| {
        row[key]
            .as_str()
            .unwrap()
            .bytes()
            .filter(|&c| c == b'1')
            .count() as i64
    };
    let parent = &rows["parent"];
    let base = [total(parent, "required"), total(parent, "control")];
    rows.iter()
        .filter(|(id, _)| *id != "parent")
        .map(|(_, v)| {
            [
                total(v, "required") - base[0],
                total(v, "control") - base[1],
            ]
        })
        .collect()
}

fn first(points: &[[i64; 2]], q: [i64; 2]) -> i32 {
    points
        .iter()
        .position(|p| p[0] >= q[0] && p[1] >= q[1])
        .map_or(-1, |i| i as i32)
}

fn measure<T>(f: impl FnOnce() -> T) -> (T, f64) {
    let start = Instant::now();
    let result = black_box(f());
    (result, start.elapsed().as_secs_f64() * 1000.0)
}

fn main() {
    let tables = table();
    let queries: Vec<_> = (0..16384)
        .map(|i| {
            let j = (i * 8377 + 4973) % 16384;
            [(j / 128) * 2048 / 127 - 1024, (j % 128) * 2048 / 127 - 1024]
        })
        .collect();
    let (points, scan_build) = measure(|| scan_points(black_box(&tables)));
    let (index, index_build) = measure(|| SweepIndex::from_tables(black_box(&tables)).unwrap());
    let mut times = Vec::new();
    for count in COUNTS {
        let queries = &queries[..count];
        let (expected, scan_ms) = measure(|| {
            queries
                .iter()
                .map(|&q| first(black_box(&points), q))
                .collect::<Vec<_>>()
        });
        let (observed, index_ms) = measure(|| {
            queries
                .iter()
                .map(|&q| black_box(&index).firsts(&[q]).unwrap()[0])
                .collect::<Vec<_>>()
        });
        assert_eq!(observed, expected);
        times.push(
            json!({"count":count, "index_ms":index_ms, "scan_ms":scan_ms,
            "index_total_ms":index_build+index_ms,"scan_total_ms":scan_build+scan_ms}),
        );
    }
    println!(
        "{}",
        json!({"index_build_ms":index_build, "scan_build_ms":scan_build, "requests":times})
    );
}
