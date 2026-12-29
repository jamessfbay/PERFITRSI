//! Durable strategy orchestration and offline paired policy evaluation.
//!
//! ```
//! let document = perfit_rsi::parse(include_str!("../examples/cto.json"))?;
//! let report = perfit_rsi::evaluate(&document, None)?;
//! assert_eq!(report["verdict"], "insufficient_evidence");
//! # Ok::<(), String>(())
//! ```
mod cascade;
pub use cascade::{cascade_document, cascade_panel};
mod exact_route;
pub use exact_route::exact_route_document;
mod engine;
mod measurement;
pub use measurement::Measurement;
mod ensemble;
pub use ensemble::ensemble_document;
mod error_target;
pub use error_target::evaluate_error_target;
mod gate;
pub use engine::GatePolicy;
pub use gate::{review_gate, review_gate_with_policy};
mod heldout;
pub use heldout::heldout_document;
mod interval;
mod protocol;
pub mod runtime;
mod scoped_route;
pub use scoped_route::scoped_route_document;
mod score_table;
mod search;
mod study;
mod sweep;
pub use score_table::screen_tables;
pub use search::{search_with, ReadOrder, SearchError, SearchPlan, SearchSession, Split};
pub use sweep::{sweep_document, SweepIndex};

pub use engine::{evaluate, evaluate_detailed};
pub use protocol::{parse, MAX_INPUT};
pub use study::{confirmation_digest, confirmation_units_digest, evaluate_study};

/// Describe a fixed iid sample of binary pairs from aggregate transition counts.
/// This summary alone cannot establish eligibility for strategy review.
pub fn interval_report(
    n: usize,
    improved: usize,
    regressed: usize,
) -> Result<serde_json::Value, String> {
    if n == 0 || improved > n || regressed > n - improved {
        return Err("expected n > 0 and improved + regressed <= n".into());
    }
    if n as u128 > (1_u128 << 53) {
        return Err("sample size exceeds the supported exact integer range (2^53)".into());
    }
    let (lower, upper) = interval::paired_interval(improved, regressed, n);
    Ok(
        serde_json::json!({"role":"descriptive_only", "method":interval::method(n),
        "n":n, "improved":improved, "regressed":regressed,
        "absolute_gain":(improved as f64-regressed as f64)/n as f64, "lower":lower, "upper":upper}),
    )
}

/// Conditional power for the one-sided sign test at a planned number of
/// discordant pairs. This does not model the separate effect and safety gates.
pub fn sign_power(n: usize, fix_share: f64, alpha: f64) -> Result<serde_json::Value, String> {
    if !((1..=1_000_000).contains(&n)
        && fix_share > 0.5
        && fix_share < 1.
        && (1e-12..=0.05).contains(&alpha))
    {
        return Err(
            "expected 1..1000000 discordant pairs, 0.5 < fix share < 1 and 1e-12 <= alpha <= 0.05"
                .into(),
        );
    }
    let (mut lo, mut hi) = (1, n + 1);
    while lo < hi {
        let m = (lo + hi) / 2;
        if interval::upper_tail(m, n, 0.5) + 1e-18 <= alpha {
            hi = m;
        } else {
            lo = m + 1;
        }
    }
    Ok(
        serde_json::json!({"method":"conditional_sign_power/v1","discordant":n,
        "fix_share":fix_share,"alpha":alpha,"required_fixes":(lo<=n).then_some(lo),
        "power":interval::upper_tail(lo,n,fix_share)}),
    )
}
