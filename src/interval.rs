//! Fixed-sample confidence bounds for the population mean paired binary difference.
//! See Clopper & Pearson (1934), https://doi.org/10.1093/biomet/26.4.404.

pub const METHOD: &str = "paired_discordance_clopper_pearson_bonferroni_fixed_n";
const CP_LIMIT: usize = 1_000_000;
const HOEFFDING: &str = "paired_hoeffding_fixed_n";

pub fn method(n: usize) -> &'static str {
    if n <= CP_LIMIT {
        METHOD
    } else {
        HOEFFDING
    }
}

// Scale the binomial mass at its mode to one and accumulate downwards and
// upwards by the adjacent-mass ratios. This avoids computing factorials or
// underflowing a seed probability when both tails are far from zero.
pub(crate) fn upper_tail(k: usize, n: usize, p: f64) -> f64 {
    let mode = (((n + 1) as f64 * p).floor() as usize).min(n);
    let mut total = 1.0;
    let mut tail = if mode >= k { 1.0 } else { 0.0 };
    let odds = p / (1.0 - p);
    let mut mass = 1.0;
    for i in (1..=mode).rev() {
        mass *= i as f64 / (n - i + 1) as f64 / odds;
        total += mass;
        if i > k {
            tail += mass;
        }
        if mass < 1e-24 {
            break;
        }
    }
    mass = 1.0;
    for i in mode..n {
        mass *= (n - i) as f64 / (i + 1) as f64 * odds;
        total += mass;
        if i + 1 >= k {
            tail += mass;
        }
        if mass < 1e-24 {
            break;
        }
    }
    tail / total
}

// Invert P_p[X >= k] at the supplied tail probability for a lower CP endpoint.
// Stay on the outer side of the root, with a small outward numerical margin.
fn cp_lower(k: usize, n: usize, alpha: f64) -> f64 {
    let tail = alpha * (1.0 - 1e-12);
    if k == 0 {
        return 0.0;
    }
    if k == n {
        return (tail.ln() / n as f64).exp();
    }
    let mut lo = 0.0;
    let mut hi = k as f64 / n as f64;
    for _ in 0..64 {
        let mid = (lo + hi) * 0.5;
        if mid == lo || mid == hi {
            break;
        }
        if upper_tail(k, n, mid) < tail {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    lo
}

fn cp(k: usize, n: usize) -> (f64, f64) {
    (cp_lower(k, n, 0.0125), 1.0 - cp_lower(n - k, n, 0.0125))
}

/// Marginal one-sided 97.5% bounds cover both arms simultaneously with
/// probability >= 95% by the union bound, even within dependent pairs.
pub(crate) fn error_ratio_upper(
    candidate: usize,
    reference: usize,
    n: usize,
) -> (Option<f64>, &'static str) {
    let (upper, lower, method) = if n <= CP_LIMIT {
        (
            1.0 - cp_lower(n - candidate, n, 0.025),
            cp_lower(reference, n, 0.025),
            "marginal_clopper_pearson_bonferroni",
        )
    } else {
        let radius = (40_f64.ln() / (2.0 * n as f64)).sqrt();
        (
            (candidate as f64 / n as f64 + radius).min(1.0),
            (reference as f64 / n as f64 - radius).max(0.0),
            "marginal_hoeffding_bonferroni",
        )
    };
    ((lower > 0.0).then(|| upper / lower), method)
}

/// Let D count disagreements, W count candidate-only successes, and n count
/// independent, identically distributed pairs fixed before examining results.
/// D ~ Bin(n,p), W | D ~ Bin(D,q); the target difference is p*(2*q-1).
/// Two equal-tailed 97.5% CP intervals cover p and q jointly with at least
/// 95% probability by the union bound, also when D=0 (q interval [0,1]).
/// Project their rectangle onto the target. Large cohorts use a predeclared
/// bounded-runtime Hoeffding alternative selected only from the planned n.
pub fn paired_interval(improved: usize, regressed: usize, n: usize) -> (f64, f64) {
    if n == 0 || improved > n || regressed > n - improved {
        return (-1.0, 1.0);
    }
    if n > CP_LIMIT {
        let effect = (improved as f64 - regressed as f64) / n as f64;
        let radius = (2.0 * 40_f64.ln() / n as f64).sqrt();
        return ((effect - radius).max(-1.0), (effect + radius).min(1.0));
    }
    let disagreements = improved + regressed;
    let (p_lo, p_hi) = cp(disagreements, n);
    let (q_lo, q_hi) = cp(improved, disagreements);
    let low_sign = 2.0 * q_lo - 1.0;
    let high_sign = 2.0 * q_hi - 1.0;
    (
        (p_lo * low_sign).min(p_hi * low_sign),
        (p_lo * high_sign).max(p_hi * high_sign),
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn matches_independent_scipy_beta_quantiles() {
        for (w, l, n, expected_lo, expected_hi) in [
            (44, 16, 500, 0.01522685223194175, 0.1099403940916413),
            (78, 9, 500, 0.08252964294780857, 0.1968919942298927),
            (2, 1, 11, -0.5632245365969788, 0.6434742292475575),
            (0, 0, 500, -0.008725760901595842, 0.008725760901595842),
            (30, 0, 30, 0.6292359678858851, 1.0),
        ] {
            let (low, high) = paired_interval(w, l, n);
            assert!((low - expected_lo).abs() < 2e-12, "{low} vs {expected_lo}");
            assert!(
                (high - expected_hi).abs() < 2e-12,
                "{high} vs {expected_hi}"
            );
            let swapped = paired_interval(l, w, n);
            assert!((swapped.1 + low).abs() < 2e-12);
        }
    }

    #[test]
    fn handles_empty_and_large_inputs() {
        assert_eq!(paired_interval(0, 0, 0), (-1.0, 1.0));
        assert_eq!(method(CP_LIMIT), METHOD);
        assert_eq!(method(CP_LIMIT + 1), HOEFFDING);
        let (lo, hi) = paired_interval(500_000, 500_000, CP_LIMIT + 1);
        assert!(lo < 0.0 && hi > 0.0 && lo == -hi);
        let rare = paired_interval(1, 0, CP_LIMIT);
        assert!(rare.0 < 0.0 && rare.1 > 0.0 && rare.1 < 0.0001);
    }

    #[test]
    fn finite_sample_coverage_on_a_multinomial_grid() {
        // Enumerate all observable tables at n=20. No Monte Carlo noise.
        let n: usize = 20;
        let factorial = |v: usize| (1..=v).fold(1.0, |a, k| a * k as f64);
        let mut tables = Vec::new();
        for w in 0..=n {
            for l in 0..=n - w {
                let ties = n - w - l;
                let ways = factorial(n) / (factorial(w) * factorial(l) * factorial(ties));
                tables.push((w, l, ties, ways, paired_interval(w, l, n)));
            }
        }
        for i in 0..=20 {
            for j in 0..=20 - i {
                let win = i as f64 / 20.0;
                let loss = j as f64 / 20.0;
                let tie = (20 - i - j) as f64 / 20.0;
                let truth = win - loss;
                let mut coverage = 0.0;
                for &(w, l, t, ways, (lower, upper)) in &tables {
                    if lower <= truth && truth <= upper {
                        coverage +=
                            ways * win.powi(w as i32) * loss.powi(l as i32) * tie.powi(t as i32);
                    }
                }
                assert!(coverage >= 0.95 - 1e-12, "{coverage} at ({i},{j})");
            }
        }
    }
}
