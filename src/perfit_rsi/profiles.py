"""Declarative metric profiles supplied by the host separately from experiment data."""
import hashlib
import json
import re

from .experiment import PROFILES


PROFILE_NAME = re.compile(r"[a-z][a-z0-9_-]*/v[1-9][0-9]*")
METRIC_NAME = re.compile(r"[a-z][a-z0-9_]*")
RECORD_FIELDS = {"strategy_version", "evidence_id", "contract_passed", "policy_violations", "cost"}


def _metric_name(name):
    if not isinstance(name, str) or not METRIC_NAME.fullmatch(name) or name in RECORD_FIELDS:
        raise ValueError(f"invalid or reserved metric name: {name!r}")
    return name


def compile_profiles(manifest):
    """Validate a host manifest and return a per-call registry including built-ins."""
    registry = dict(PROFILES)
    if manifest is None:
        return registry
    if (not isinstance(manifest, dict) or set(manifest) != {"schema", "profiles"}
            or manifest["schema"] != "perfit-rsi-profiles/v1"
            or not isinstance(manifest["profiles"], dict)):
        raise ValueError("expected perfit-rsi-profiles/v1 manifest with a profiles object")
    for name, spec in manifest["profiles"].items():
        if not isinstance(name, str) or not PROFILE_NAME.fullmatch(name):
            raise ValueError(f"expected versioned profile name, e.g. support-routing/v1: {name!r}")
        if name in PROFILES:
            raise ValueError(f"built-in profile cannot be replaced: {name}")
        if not isinstance(spec, dict) or set(spec) != {"primary", "protected"}:
            raise ValueError(f"{name}: expected primary and protected fields")
        primary = _metric_name(spec["primary"])
        protected = spec["protected"]
        if not isinstance(protected, dict):
            raise ValueError(f"{name}.protected: expected a mapping from metric name to direction")
        for metric, direction in protected.items():
            _metric_name(metric)
            if metric == primary:
                raise ValueError(f"{name}: primary metric also listed as protected")
            if direction not in ("lower", "higher"):
                raise ValueError(f"{name}.{metric}: expected lower or higher")
        ordered = tuple(sorted(protected))
        registry[name] = (primary, ordered, tuple(key for key in ordered if protected[key] == "lower"))
    return registry


def profile_fingerprint(name, definition):
    primary, protected, lower = definition
    manifest = {
        "schema": "perfit-rsi-profiles/v1",
        "profiles": {name: {
            "primary": primary,
            "protected": {key: "lower" if key in lower else "higher" for key in protected},
        }},
    }
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
