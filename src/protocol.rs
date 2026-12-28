//! Host metric definitions, strict JSON input, and Python-compatible fingerprints.
use serde::Deserialize;
use serde_json::{json, Map, Number, Value};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::fmt::Write;

pub(crate) fn identifier<'a>(obj: &'a Value, key: &str) -> Result<&'a str, String> {
    obj[key]
        .as_str()
        .filter(|s| {
            !s.is_empty()
                && s.trim_matches(|c: char| {
                    c.is_whitespace() || ('\u{001c}'..='\u{001f}').contains(&c)
                }) == *s
        })
        .ok_or_else(|| {
            format!("{key}: expected nonempty identifier without surrounding whitespace")
        })
}

#[derive(Debug)]
pub struct Profile {
    pub primary: String,
    pub protected: BTreeMap<String, String>,
    pub fingerprint: String,
}

fn valid_name(name: &str, allow_dash: bool) -> bool {
    let mut chars = name.bytes();
    chars.next().is_some_and(|c| c.is_ascii_lowercase())
        && chars.all(|c| {
            c.is_ascii_lowercase() || c.is_ascii_digit() || c == b'_' || (allow_dash && c == b'-')
        })
}

fn metric(name: &str) -> Result<(), String> {
    if !valid_name(name, false)
        || matches!(
            name,
            "strategy_version" | "evidence_id" | "contract_passed" | "policy_violations" | "cost"
        )
    {
        return Err(format!("invalid or reserved metric name: {name}"));
    }
    Ok(())
}

const BI: &str = "bi-handoff/v1";
const CTO: &str = "ctoloop-repair/v1";
const SCHEMA: &str = "perfit-rsi-profiles/v1";

pub fn profile(name: &str, manifest: Option<&Value>) -> Result<Profile, String> {
    let mut selected = match name {
        BI => Some(json!({"primary":"correct_handoff", "protected":{"missed_research":"lower"}})),
        CTO => Some(
            json!({"primary":"accepted", "protected":{"elapsed_ms":"lower", "repair_attempts":"lower"}}),
        ),
        _ => None,
    };
    if let Some(manifest) = manifest {
        let profiles = manifest
            .get("profiles")
            .and_then(Value::as_object)
            .filter(|_| {
                manifest.as_object().is_some_and(|m| m.len() == 2) && manifest["schema"] == SCHEMA
            })
            .ok_or("expected perfit-rsi-profiles/v1 manifest with a profiles object")?;
        for (id, spec) in profiles {
            let valid = id.split_once("/v").is_some_and(|(stem, version)| {
                valid_name(stem, true)
                    && !version.is_empty()
                    && !version.starts_with('0')
                    && version.bytes().all(|c| c.is_ascii_digit())
            });
            if !valid {
                return Err(format!("expected versioned profile name: {id}"));
            }
            if id == BI || id == CTO {
                return Err(format!("built-in profile cannot be replaced: {id}"));
            }
            if spec.as_object().map(Map::len) != Some(2) {
                return Err(format!("{id}: expected primary and protected fields"));
            }
            let primary = spec["primary"]
                .as_str()
                .ok_or("expected primary metric name")?;
            metric(primary)?;
            let protected = spec["protected"]
                .as_object()
                .ok_or("expected protected metric mapping")?;
            for (key, direction) in protected {
                metric(key)?;
                if key == primary {
                    return Err(format!("{id}: primary metric also listed as protected"));
                }
                if !matches!(direction.as_str(), Some("higher" | "lower")) {
                    return Err(format!("{id}.{key}: expected lower or higher"));
                }
            }
            if id == name {
                selected = Some(spec.clone());
            }
        }
    }
    let spec = selected.ok_or("unknown profile")?;
    let fingerprint = digest(&json!({"schema":SCHEMA,"profiles":{(name): &spec}}))?;
    let protected = spec["protected"]
        .as_object()
        .unwrap()
        .iter()
        .map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned()))
        .collect();
    Ok(Profile {
        primary: spec["primary"].as_str().unwrap().to_owned(),
        protected,
        fingerprint,
    })
}

/// Format the shortest binary64 mantissa with Python's fixed/scientific cutoffs.
/// Integer tokens retain all digits; in particular 1 and 1.0 are distinct JSON inputs.
pub fn number_text(n: &Number) -> Result<String, String> {
    let token = n.to_string();
    if !token.contains(['.', 'e', 'E']) {
        return Ok(if token == "-0" { "0".into() } else { token });
    }
    let number: f64 = token.parse().map_err(|_| "invalid number")?;
    if !number.is_finite() {
        return Err("number outside finite floating-point range".into());
    }
    let sign = if number.is_sign_negative() { "-" } else { "" };
    if number == 0.0 {
        return Ok(format!("{sign}0.0"));
    }
    let mut buffer = ryu::Buffer::new();
    let shortest = buffer.format_finite(number.abs());
    let (mantissa, exponent) = shortest.split_once('e').unwrap_or((shortest, "0"));
    let exponent: i32 = exponent
        .parse()
        .map_err(|_| "invalid floating-point exponent")?;
    let point = mantissa.find('.').unwrap_or(mantissa.len()) as i32;
    let raw = mantissa.replace('.', "");
    let significant = raw.trim_start_matches('0');
    let exponent = exponent + point - (raw.len() - significant.len()) as i32 - 1;
    let digits = significant.trim_end_matches('0');
    if !(-4..16).contains(&exponent) {
        let (head, tail) = digits.split_at(1);
        let dot = if tail.is_empty() { "" } else { "." };
        Ok(format!("{sign}{head}{dot}{tail}e{exponent:+03}"))
    } else if exponent < 0 {
        Ok(format!(
            "{sign}0.{}{digits}",
            "0".repeat((-exponent - 1) as usize)
        ))
    } else {
        let point = exponent as usize + 1;
        if point >= digits.len() {
            Ok(format!(
                "{sign}{digits}{}.0",
                "0".repeat(point - digits.len())
            ))
        } else {
            Ok(format!("{sign}{}.{}", &digits[..point], &digits[point..]))
        }
    }
}

struct HashWriter(Sha256);
impl HashWriter {
    fn push(&mut self, c: char) {
        self.push_str(c.encode_utf8(&mut [0; 4]));
    }
    fn push_str(&mut self, text: &str) {
        self.0.update(text.as_bytes());
    }
}
impl Write for HashWriter {
    fn write_str(&mut self, text: &str) -> std::fmt::Result {
        self.push_str(text);
        Ok(())
    }
}

fn ascii_string(s: &str, out: &mut HashWriter) {
    out.push('"');
    for c in s.chars() {
        match c {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\x08' => out.push_str("\\b"),
            '\x0c' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            ' '..='~' => out.push(c),
            _ => {
                for u in c.encode_utf16(&mut [0u16; 2]) {
                    write!(out, "\\u{u:04x}").unwrap();
                }
            }
        }
    }
    out.push('"');
}

fn canonical(value: &Value, out: &mut HashWriter) -> Result<(), String> {
    match value {
        Value::Null => out.push_str("null"),
        Value::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Value::Number(n) => out.push_str(&number_text(n)?),
        Value::String(s) => ascii_string(s, out),
        Value::Array(items) => {
            out.push('[');
            for (i, item) in items.iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                canonical(item, out)?;
            }
            out.push(']');
        }
        Value::Object(fields) => {
            out.push('{');
            let sorted: BTreeMap<_, _> = fields.iter().collect();
            for (i, (key, v)) in sorted.into_iter().enumerate() {
                if i > 0 {
                    out.push(',');
                }
                ascii_string(key, out);
                out.push(':');
                canonical(v, out)?;
            }
            out.push('}');
        }
    }
    Ok(())
}

pub fn digest(value: &Value) -> Result<String, String> {
    let mut input = HashWriter(Sha256::new());
    canonical(value, &mut input)?;
    Ok(format!("{:x}", input.0.finalize()))
}

// serde_json's Value representation normally accepts duplicate object keys.
// Drive container parsing separately to retain the first occurrence and reject repeats.
struct Parser<'a>(&'a str);

impl Parser<'_> {
    fn peek(&mut self) -> Option<u8> {
        self.0 = self.0.trim_start_matches([' ', '\t', '\r', '\n']);
        self.0.as_bytes().first().copied()
    }

    fn take(&mut self, token: u8) -> bool {
        if self.peek() != Some(token) {
            return false;
        }
        self.0 = &self.0[1..];
        true
    }

    fn scalar<T: for<'de> Deserialize<'de>>(&mut self) -> Result<T, String> {
        let mut stream = serde_json::Deserializer::from_str(self.0).into_iter::<T>();
        let result = stream
            .next()
            .ok_or("unexpected end of input")?
            .map_err(|e| e.to_string())?;
        self.0 = &self.0[stream.byte_offset()..];
        Ok(result)
    }

    fn value(&mut self, depth: usize) -> Result<Value, String> {
        if depth > 128 {
            return Err("JSON nesting exceeds 128 levels".into());
        }
        if self.take(b'{') {
            let mut obj = Map::new();
            if self.take(b'}') {
                return Ok(Value::Object(obj));
            }
            loop {
                if self.peek() != Some(b'"') {
                    return Err("expected JSON object key".into());
                }
                if obj.len() >= 100_000 {
                    return Err("too many JSON fields".into());
                }
                let key: String = self.scalar()?;
                if obj.contains_key(&key) {
                    return Err(format!("duplicate JSON key: {key}"));
                }
                if !self.take(b':') {
                    return Err("expected ':'".into());
                }
                obj.insert(key, self.value(depth + 1)?);
                if self.take(b'}') {
                    return Ok(Value::Object(obj));
                }
                if !self.take(b',') {
                    return Err("expected ',' or '}'".into());
                }
            }
        }
        if self.take(b'[') {
            let mut values = Vec::new();
            if self.take(b']') {
                return Ok(Value::Array(values));
            }
            loop {
                if values.len() >= 1_000_000 {
                    return Err("too many array entries".into());
                }
                values.push(self.value(depth + 1)?);
                if self.take(b']') {
                    return Ok(Value::Array(values));
                }
                if !self.take(b',') {
                    return Err("expected ',' or ']'".into());
                }
            }
        }
        if matches!(self.peek(), Some(b'-' | b'0'..=b'9')) {
            if self
                .0
                .bytes()
                .take_while(|c| matches!(c, b'0'..=b'9' | b'-' | b'+' | b'.' | b'e' | b'E'))
                .take(257)
                .count()
                > 256
            {
                return Err("number exceeds 256 bytes".into());
            }
            let number: Number = self.scalar()?;
            return Ok(Value::Number(
                number_text(&number)?
                    .parse::<Number>()
                    .map_err(|e| e.to_string())?,
            ));
        }
        self.scalar::<Value>()
    }
}

pub const MAX_INPUT: usize = 32 * 1024 * 1024;

pub fn parse(input: &str) -> Result<Value, String> {
    if input.len() > MAX_INPUT {
        return Err("JSON exceeds 32 MiB".into());
    }
    let mut parser = Parser(input);
    let value = parser.value(0)?;
    if parser.peek().is_some() {
        return Err("trailing data after JSON value".into());
    }
    Ok(value)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_nested_duplicates_and_invalid_tokens() {
        for bad in [
            r#"{"a":[{"x":1,"\u0078":2}]}"#,
            "[1,]",
            "01",
            "1e500",
            "true false",
            r#"{"a" 1}"#,
        ] {
            assert!(parse(bad).is_err(), "accepted {bad}");
        }
        let v = parse(r#"{"$serde_json::private::Number":"kept","a":[null,true,false]}"#).unwrap();
        assert_eq!(v["$serde_json::private::Number"], "kept");
    }

    #[test]
    fn matches_python_unicode_and_numeric_fingerprint() {
        let doc = parse(r#"{"\u4e2d":"🫐\u007f\r\b\u000b","a":[1e-5,1e-4,1e15,1e16,1e20,-0.0,5e-324,100000000000000000000000000000000000000000000000000]}"#).unwrap();
        assert_eq!(
            digest(&doc).unwrap(),
            "d1e0d82e852653eed7b2c7db477a69f9e14dc9361e27929bb2e67d4d845c5efc"
        );
        let doc = parse("[1.234567890123456789,1e-999,-0,1,1.0]").unwrap();
        assert_eq!(
            digest(&doc).unwrap(),
            format!("{:x}", Sha256::digest(b"[1.2345678901234567,0.0,0,1,1.0]"))
        );
    }

    #[test]
    fn validates_all_host_definitions_and_fingerprints_selected_one() {
        let spec = json!({"primary":"accepted","protected":{"rework":"lower","coverage":"higher"}});
        let mut config = json!({"schema":SCHEMA, "profiles":{"delivery/v2":spec}});
        let p = profile("delivery/v2", Some(&config)).unwrap();
        assert_eq!(p.protected["coverage"], "higher");
        assert_eq!(
            profile(BI, Some(&config)).unwrap().fingerprint,
            "bc51dd8f09a1cab8281ad59e7370c39cffa7e6729d32e054e38c82f7c5c8eb3d"
        );
        config["profiles"]["delivery/v2"]["protected"]["cost"] = json!("lower");
        assert!(profile(BI, Some(&config)).is_err());
        assert!(profile(BI, Some(&json!({"schema":SCHEMA,"profiles":{(CTO):spec}}))).is_err());
    }
}
