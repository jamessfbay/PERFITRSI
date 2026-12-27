from .experiment import evaluate as _evaluate
from .profiles import compile_profiles, profile_fingerprint
from .study import evaluate_study


def evaluate(document: dict, *, profiles=None) -> dict:
    """Evaluate one cohort using built-ins and an optional trusted host profile manifest."""
    registry = compile_profiles(profiles)
    result = _evaluate(document, profiles=registry)
    name = result["profile"]
    result["profile_sha256"] = profile_fingerprint(name, registry[name])
    return result


__all__ = ["evaluate", "evaluate_study"]
