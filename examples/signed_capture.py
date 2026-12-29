"""Exercise the Rust verifier with two disposable, external OpenSSL signers."""
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from native_rsi import verified_native
from runtime_host import call


def openssl(*args):
    return subprocess.check_output(["openssl", *args])


def generate(path):
    openssl("genpkey", "-algorithm", "Ed25519", "-out", path)
    der = openssl("pkey", "-in", path, "-pubout", "-outform", "DER")
    # SubjectPublicKeyInfo for an Ed25519 public key without parameters.
    if len(der) != 44 or der[:-32].hex() != "302a300506032b6570032100":
        raise ValueError("unexpected public key format")
    return der[-32:].hex()


def sign(key, message):
    data = key.with_suffix(".message")
    data.write_bytes(message.encode("utf-8"))
    return openssl("pkeyutl", "-sign", "-rawin", "-inkey", key, "-in", data).hex()


def exercise(binary, temp):
    source, adapter = temp / "source.pem", temp / "adapter.pem"
    cfg = json.loads((ROOT / "examples/support-runtime.json").read_text())
    cfg["trust"] = dict(source_key=generate(source), receipt_key=generate(adapter))
    scope = {k: cfg[k] for k in ("tenant", "profile", "project")}
    owner, host, reviewer = (secrets.token_hex(32) for _ in range(3))
    db = temp / "runtime.db"
    with patch.dict(os.environ, RSI_HOST_TOKEN=host, RSI_REVIEW_TOKEN=reviewer):
        call(binary, db, scope, cfg.pop("op"), owner, **cfg)

    def send(op, **fields):
        return call(binary, db, scope, op, host, **fields)

    send("bind", simulated=True, active=cfg["baseline"], epoch="test", canary=None)
    send("signal", signal=dict(event_id="1", case_id="1", evidence_id="1",
                               version=cfg["baseline"], kind="misrouted_ticket"))
    job = send("tick")["dispatch"]
    body = {k: job[k] for k in (*scope, "epoch", "action", "job_id", "simulated", "round")}
    body.update(version=job["candidate"]["version"], active=cfg["baseline"], canary=None,
                snapshot="frozen", units=0)

    raw = json.dumps(body, indent=2) + "\n"
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    source_sig = sign(source, f"perfit-rsi/source/v1\n{digest}")
    # The example simulates both services. In production the adapter must
    # independently reconcile the capture with its own execution before signing.
    receipt_sig = sign(adapter, f"perfit-rsi/receipt/v1\n{digest}\n{source_sig}")
    proof = dict(raw=raw, source_signature=source_sig, receipt_signature=receipt_sig)
    signed = dict(body, proof=proof)
    for altered, error in [(dict(signed, snapshot="changed"), "differs from source"),
                           (dict(signed, proof=dict(proof, raw=raw.strip())), "invalid source signature"),
                           (dict(signed, proof=dict(proof, receipt_signature=source_sig)), "invalid receipt signature")]:
        try:
            send("receipt", receipt=altered)
        except ValueError as exc:
            if error not in str(exc):
                raise
        else:
            raise RuntimeError("tampered receipt accepted")
    send("receipt", receipt=signed)
    if send("tick")["dispatch"]["action"] != "replay":
        raise RuntimeError("failed to resume from a verified capture")
    return dict(simulated=True, rejected_mutations=3, accepted_original=True, next_action="replay")


if __name__ == "__main__":
    with tempfile.TemporaryDirectory() as folder:
        print(json.dumps(exercise(verified_native(sys.argv[1]), Path(folder))))
