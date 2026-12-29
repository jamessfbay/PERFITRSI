//! Input-only routing. Only explicit, bounded contracts admit a local answer.
//! Parsing failures always defer. No answer key, prior model grade or execution.
use crate::protocol::digest;
use serde::Deserialize;
use serde_json::{json, Value};
use std::collections::BTreeMap;

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Request {
    schema: String,
    session_id: String,
    fallback_sha256: String,
    tasks: BTreeMap<String, Task>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Task {
    contract: String,
    input: String,
}

struct Parser<'a> {
    rest: &'a str,
}

impl Parser<'_> {
    fn take(&mut self, token: &str) -> bool {
        let Some(rest) = self.rest.trim_start().strip_prefix(token) else {
            return false;
        };
        if token.as_bytes()[0].is_ascii_alphabetic()
            && rest.starts_with(|c: char| c.is_ascii_alphanumeric() || c == '_')
        {
            return false;
        }
        self.rest = rest;
        true
    }

    fn integer(&mut self, precedence: u8, depth: usize) -> Option<i128> {
        if depth > 64 {
            return None;
        }
        let mut n = if self.take("(") {
            let value = self.integer(0, depth + 1)?;
            self.take(")").then_some(value)?
        } else if self.take("-") {
            self.integer(3, depth + 1)?.checked_neg()?
        } else {
            let rest = self.rest.trim_start();
            let count = rest.bytes().take_while(u8::is_ascii_digit).count();
            let (digits, tail) = rest.split_at(count);
            self.rest = tail;
            digits.parse::<i128>().ok()?
        };
        loop {
            if precedence <= 2 && self.take("*") {
                n = n.checked_mul(self.integer(3, depth + 1)?)?;
            } else if precedence <= 1 && self.take("+") {
                n = n.checked_add(self.integer(2, depth + 1)?)?;
            } else if precedence <= 1 && self.take("-") {
                n = n.checked_sub(self.integer(2, depth + 1)?)?;
            } else {
                return Some(n);
            }
        }
    }

    fn boolean(&mut self, precedence: u8, depth: usize) -> Option<bool> {
        if depth > 64 {
            return None;
        }
        let mut b = if self.take("(") {
            let value = self.boolean(0, depth + 1)?;
            self.take(")").then_some(value)?
        } else if self.take("not") {
            !self.boolean(3, depth + 1)?
        } else if self.take("True") {
            true
        } else {
            self.take("False").then_some(false)?
        };
        // Parse both operands even when evaluation could short-circuit.
        loop {
            if precedence <= 2 && self.take("and") {
                b &= self.boolean(3, depth + 1)?;
            } else if precedence <= 1 && self.take("or") {
                b |= self.boolean(2, depth + 1)?;
            } else {
                return Some(b);
            }
        }
    }
}

fn solve(task: &Task) -> Option<String> {
    let input = task.input.trim();
    if input.is_empty() || input.len() > 4096 || !input.is_ascii() {
        return None;
    }
    let mut p = Parser { rest: input };
    match task.contract.as_str() {
        "integer/v1" => {
            let n = p.integer(0, 0)?;
            let _ = p.take("=");
            p.rest.trim().is_empty().then(|| n.to_string())
        }
        "boolean/v1" => {
            let b = p.boolean(0, 0)?;
            let _ = p.take("is");
            p.rest
                .trim()
                .is_empty()
                .then(|| if b { "True" } else { "False" }.to_owned())
        }
        "brackets/v1" => {
            let mut stack = Vec::new();
            for c in input.bytes() {
                match c {
                    b'(' => stack.push(")"),
                    b'[' => stack.push("]"),
                    b'<' => stack.push(">"),
                    b'{' => stack.push("}"),
                    b')' | b']' | b'>' | b'}' if stack.pop()?.as_bytes()[0] == c => (),
                    c if c.is_ascii_whitespace() => (),
                    _ => return None,
                }
            }
            stack.reverse();
            Some(stack.join(" "))
        }
        "ascii-sort/v1" => {
            let mut items: Vec<_> = input.split_ascii_whitespace().collect();
            if items.iter().any(|s| {
                !s.bytes()
                    .all(|c| c.is_ascii_lowercase() || b"&'-".contains(&c))
            }) {
                return None;
            }
            items.sort_unstable();
            Some(items.join(" "))
        }
        _ => None,
    }
}

/// Freeze the host manifest per session. The host supplies trusted task types,
/// persists accepted results and dispatches only the unresolved request IDs.
pub fn exact_route_document(doc: &Value) -> Result<Value, String> {
    let req: Request = serde_json::from_value(doc.clone()).map_err(|e| e.to_string())?;
    let valid = |s: &str| !s.is_empty() && s.trim() == s && s.len() <= 256;
    if req.schema != "perfit-rsi-exact-route/v1"
        || !valid(&req.session_id)
        || req.fallback_sha256.len() != 64
        || !req
            .fallback_sha256
            .bytes()
            .all(|c| c.is_ascii_hexdigit() && !c.is_ascii_uppercase())
        || !(1..=10000).contains(&req.tasks.len())
    {
        return Err("invalid exact route or missing fallback binding".into());
    }
    let mut answered = Vec::new();
    let mut next = Vec::new();
    for (id, task) in req.tasks {
        if !valid(&id) || !valid(&task.contract) {
            return Err("invalid task identity or contract".into());
        }
        let key = digest(&json!([
            req.schema,
            req.session_id,
            req.fallback_sha256,
            id,
            task.contract,
            task.input
        ]))?;
        if let Some(answer) = solve(&task) {
            answered
                .push(json!({"task":id,"contract":task.contract,"answer":answer,"request_id":key}));
        } else {
            next.push(json!({"task":id,"request_id":key}));
        }
    }
    Ok(
        json!({"schema":"perfit-rsi-exact-route-report/v1","role":"planning_only",
        "plan_sha256":digest(doc)?,"local_count":answered.len(),"model_count":next.len(),
        "answered":answered,"next":next}),
    )
}
