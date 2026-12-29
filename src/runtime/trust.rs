//! The adapter and independent capture service sign different domains.
//! Private keys never enter runtime commands, state, or the adapter environment.
use super::*;
use ed25519_dalek::{Signature, VerifyingKey};
use sha2::{Digest, Sha256};

#[derive(Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub(super) struct Trust {
    receipt_key: String,
    source_key: String,
}

fn decode<const N: usize>(s: &str) -> Result<[u8; N]> {
    if s.len() != 2 * N || !s.bytes().all(|b| b.is_ascii_hexdigit()) {
        return Err("invalid hex key or signature".into());
    }
    let mut bytes = [0; N];
    for (i, b) in bytes.iter_mut().enumerate() {
        *b = u8::from_str_radix(&s[2 * i..2 * i + 2], 16).map_err(|_| "invalid hex encoding")?;
    }
    Ok(bytes)
}
fn public(s: &str) -> Result<VerifyingKey> {
    let key = VerifyingKey::from_bytes(&decode(s)?).map_err(|_| "invalid verification key")?;
    if key.is_weak() {
        return Err("invalid verification key".into());
    }
    Ok(key)
}

impl Trust {
    pub(super) fn parse(doc: &Value) -> Result<Option<Self>> {
        let Some(value) = doc.get("trust") else {
            if doc.get("project").is_some() && doc["simulated"] == false {
                return Err("live project requires receipt and capture verification keys".into());
            }
            return Ok(None);
        };
        let trust: Self = serde_json::from_value(value.clone()).map_err(|e| e.to_string())?;
        if public(&trust.receipt_key)? == public(&trust.source_key)? {
            return Err("independent verification keys required".into());
        }
        Ok(Some(trust))
    }

    pub(super) fn verify(&self, ledger: &Ledger, doc: &Value) -> Result<Value> {
        let monitor = doc["op"] == "monitor";
        let message = if monitor { doc } else { &doc["receipt"] };
        let proof = &message["proof"];
        let mut body = message.clone();
        body.as_object_mut()
            .ok_or("invalid signed message")?
            .remove("proof");
        let raw = proof["raw"].as_str().ok_or("missing raw source capture")?;
        let capture = crate::parse(raw)?;
        if capture != body {
            return Err("receipt differs from source capture".into());
        }
        // For a monitor, the complete scoped command is signed. Receipts also
        // carry tenant, project, epoch, version and job, verified on ingestion.
        let source_sig = Signature::from_bytes(&decode(id(proof, "source_signature")?)?);
        let host_sig = Signature::from_bytes(&decode(id(proof, "receipt_signature")?)?);
        let source_hash = format!("{:x}", Sha256::digest(raw.as_bytes()));
        let source_message = format!("perfit-rsi/source/v1\n{source_hash}");
        public(&self.source_key)?
            .verify_strict(source_message.as_bytes(), &source_sig)
            .map_err(|_| "invalid source signature")?;
        let receipt_message = format!(
            "perfit-rsi/receipt/v1\n{source_hash}\n{}",
            id(proof, "source_signature")?
        );
        public(&self.receipt_key)?
            .verify_strict(receipt_message.as_bytes(), &host_sig)
            .map_err(|_| "invalid receipt signature")?;
        // Each arm must have its own source-log identity. The scope-wide
        // claims survive restarts, including when a host renames a case.
        if let Some(pairs) = body["pairs"].as_array() {
            for pair in pairs {
                for arm in ["baseline", "candidate"] {
                    let record = &pair[arm];
                    let raw_id = id(record, "source_record_id")?;
                    let is_live = monitor || body["action"] == "observed";
                    let identity = if is_live {
                        json!(["online", body["version"], pair["execution_id"]])
                    } else {
                        json!(["batch", body["job_id"]])
                    };
                    ledger.claim(
                        "source_record",
                        raw_id,
                        &json!([identity, arm, pair["case_id"], record]),
                    )?;
                }
            }
        }
        let key = if monitor {
            id(&body, "look_id")?
        } else {
            id(&body, "job_id")?
        };
        ledger.claim(
            if monitor {
                "look_capture"
            } else {
                "job_capture"
            },
            key,
            &json!(source_hash),
        )?;
        Ok(
            json!({"source_sha256":source_hash,"receipt_signature":proof["receipt_signature"],
                  "source_signature":proof["source_signature"]}),
        )
    }
}
