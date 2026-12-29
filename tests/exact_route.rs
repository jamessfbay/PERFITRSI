use perfit_rsi::{exact_route_document, parse};
use serde_json::{json, Value};

fn example() -> Value {
    parse(include_str!("../examples/exact-route.json")).unwrap()
}

fn answer(contract: &str, input: &str) -> Option<String> {
    let mut doc = example();
    doc["tasks"] = json!({"case":{"contract":contract,"input":input}});
    let report = exact_route_document(&doc).unwrap();
    assert_eq!(
        report["local_count"].as_u64().unwrap() + report["model_count"].as_u64().unwrap(),
        1
    );
    report["answered"][0]["answer"].as_str().map(str::to_owned)
}

#[test]
fn mixed_workload_dispatched_only_once_per_unresolved_input() {
    let d = example();
    let report = exact_route_document(&d).unwrap();
    assert_eq!(report["local_count"], 4);
    assert_eq!(report["model_count"], 1);
    assert_eq!(report["next"][0]["task"], "reply");
    assert!(report["next"][0].get("input").is_none());
    assert_eq!(report, exact_route_document(&d).unwrap());
    for (pointer, val) in [
        ("/session_id", json!("another-project")),
        ("/fallback_sha256", json!("b".repeat(64))),
        ("/tasks/reply/input", json!("revised prompt")),
        ("/tasks/reply/contract", json!("another/v1")),
    ] {
        let mut updated = d.clone();
        *updated.pointer_mut(pointer).unwrap() = val;
        let other = exact_route_document(&updated).unwrap();
        assert_ne!(other["plan_sha256"], report["plan_sha256"]);
        assert_ne!(other["next"], report["next"]);
    }
}

#[test]
fn precedence_associativity_negation_and_duplicates() {
    for (contract, input, expected) in [
        ("integer/v1", "4*(3--5) - 2*--6 - 7 =", "13"),
        ("integer/v1", "-9 - -2 * (-1 + 3)", "-5"),
        ("boolean/v1", "True or False and False is", "True"),
        (
            "boolean/v1",
            "not (False or not not True) and True",
            "False",
        ),
        ("brackets/v1", "< [ { } (", ") ] >"),
        ("brackets/v1", "[ ]", ""),
        ("ascii-sort/v1", "b ab b  a", "a ab b b"),
    ] {
        assert_eq!(answer(contract, input).unwrap(), expected);
    }
}

#[test]
fn ambiguous_unsafe_or_incomplete_inputs_defer_without_partial_answers() {
    for (contract, input) in [
        ("general/v1", "4 * 5"),
        ("boolean/v1", "True or unknown"),
        ("boolean/v1", "False and missing"),
        ("boolean/v1", "notFalse"),
        ("integer/v1", "1 = 1"),
        ("integer/v1", "1 / 0"),
        ("integer/v1", "(1 + 3"),
        ("integer/v1", "1 + 3)"),
        ("integer/v1", "1; alert()"),
        ("integer/v1", "170141183460469231731687303715884105727+1"),
        ("ascii-sort/v1", "ä a b"),
        ("brackets/v1", "[)"),
        ("brackets/v1", ">"),
        ("brackets/v1", ""),
    ] {
        assert_eq!(answer(contract, input), None);
    }
    assert_eq!(answer("integer/v1", &format!("{}1", "-".repeat(200))), None);
    assert_eq!(answer("ascii-sort/v1", &"a".repeat(4097)), None);
}

#[test]
fn disallow_labels_and_history_in_the_planner() {
    for extra in [
        "answer",
        "correct",
        "history",
        "grade",
        "target",
        "floor",
        "score_ppm",
    ] {
        let mut d = example();
        d["tasks"]["total"][extra] = json!("untrusted");
        assert!(exact_route_document(&d).is_err());
    }
    for (field, value) in [
        ("fallback_sha256", json!("invalid")),
        ("tasks", json!({})),
        ("results", json!([])),
    ] {
        let mut d = example();
        d[field] = value;
        assert!(exact_route_document(&d).is_err());
    }
}
