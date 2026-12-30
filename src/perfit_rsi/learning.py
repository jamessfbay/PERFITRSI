"""Bounded, full-feedback heuristic induction. No model calls or execution authority."""
import hashlib
import itertools
import json
from collections import defaultdict


def fingerprint(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return hashlib.sha256(raw.encode()).hexdigest()


def _check(rows, actions):
    if not rows:
        raise ValueError("Empty cohort")
    for r in rows:
        if set(r) != {"id", "block", "features", "scores", "costs"}:
            raise ValueError("Expected paired, settled observations")
        if any(not isinstance(r[k], str) or not r[k].strip() for k in ("id", "block")):
            raise ValueError("Invalid observation identity")
        f = r["features"]
        if (not isinstance(f, dict) or len(f) > 32 or
                any(not isinstance(v, str) or not v or len(v) > 96 for v in (*f, *f.values()))):
            raise ValueError("Expected bounded categorical features")
        for key in ("scores", "costs"):
            values = r[key]
            if (not isinstance(values, dict) or set(values) != set(actions) or
                    any(type(v) is not int or not 0 <= v <= 10**9 for v in values.values())):
                raise ValueError("Incomplete counterfactuals or invalid units")


def route(policy, features, allowed):
    """Return a suggested action ID only. A missing feature falls back to the incumbent."""
    if (policy.get("schema") != "rsi-shadow/v1" or policy.get("production_authorized") is not False
            or set(policy["actions"]) != set(allowed) or policy["baseline"] not in allowed):
        raise ValueError("Invalid policy or action set")
    for rule in policy["rules"]:
        if rule["action"] not in allowed:
            raise ValueError("Unavailable action")
        if rule["when"].items() <= features.items():
            return rule["action"]
    return policy["baseline"]


def _planes(values):
    # Precompute one bitmap per significant bit. Binary rewards need just one.
    result = defaultdict(int)
    for i, v in enumerate(values):
        while v:
            bit = v & -v
            result[bit] |= 1 << i
            v ^= bit
    return result


def _sum(planes, mask):
    return sum(bit * (bits & mask).bit_count() for bit, bits in planes.items())


class Search:
    """Compile the cohort once; each generation scores only unassigned examples."""
    def __init__(self, rows, actions, baseline, support):
        self.remaining = (1 << len(rows)) - 1
        self.support = support
        by_value = defaultdict(int)
        for i, r in enumerate(rows):
            for item in r["features"].items():
                by_value[item] |= 1 << i
        singles = [(item, m) for item, m in sorted(by_value.items()) if m.bit_count() >= support]
        if len(singles) > 256:
            raise ValueError("Bucket high cardinality features before training")
        self.conditions = [((), self.remaining)] + [((item,), mask) for item, mask in singles]
        for (a, x), (b, y) in itertools.combinations(singles, 2):
            if a[0] != b[0] and (x & y).bit_count() >= support:
                self.conditions.append(((a, b), x & y))
        self.arms = {}
        for action in sorted(set(actions) - {baseline}):
            gains = [r["scores"][action] - r["scores"][baseline] for r in rows]
            savings = [r["costs"][baseline] - r["costs"][action] for r in rows]
            invalid = sum(1 << i for i, (g, s) in enumerate(zip(gains, savings)) if min(g, s) < 0)
            self.arms[action] = (invalid, _planes([max(g, 0) for g in gains]),
                                _planes([max(s, 0) for s in savings]))

    def propose(self, rejected=frozenset()):
        best = None
        rank = (0,)
        for when, mask in self.conditions:
            matched = mask & self.remaining
            count = matched.bit_count()
            if count < self.support:
                continue
            for action, (invalid, gains, savings) in self.arms.items():
                if invalid & matched or (action, matched) in rejected:
                    continue
                gain = _sum(gains, matched)
                if not gain:
                    continue
                key = gain, _sum(savings, matched), -len(when), count
                if key > rank:
                    rank = key
                    best = (dict(action=action, when=dict(when)), matched, gain)
        return best


def compare(rows, parent, child):
    actions = parent["actions"]
    _check(rows, actions)
    result = dict(n=len(rows), changed=0, fixed=0, lost=0, gain=0,
                  baseline=0, candidate=0, cost_overruns=0)
    for r in rows:
        a, b = (route(p, r["features"], actions) for p in (parent, child))
        x, y = r["scores"][a], r["scores"][b]
        result["changed"] += a != b
        result["baseline"] += x
        result["candidate"] += y
        result["gain"] += y-x
        result["fixed"] += y > x
        result["lost"] += y < x
        result["cost_overruns"] += r["costs"][b] > r["costs"][a]
    return result


def learn(domain, train, validation, *, baseline, actions, support=12, rounds=5):
    """Validate each proposed rule against its parent; never inspect a final test here."""
    if (not isinstance(domain, str) or not domain.strip() or type(rounds) is not int
            or type(support) is not int or not 1 <= rounds <= 5 or support < 2
            or not 2 <= len(actions) <= 32 or len(set(actions)) != len(actions)
            or any(not isinstance(a, str) or not a.strip() for a in actions) or baseline not in actions):
        raise ValueError("Invalid learning contract")
    _check(train, actions)
    _check(validation, actions)
    if (len({r["id"] for r in train + validation}) != len(train) + len(validation)
            or {r["block"] for r in train} & {r["block"] for r in validation}):
        raise ValueError("Duplicate example or shared validation block")
    policy = dict(schema="rsi-shadow/v1", domain=domain, baseline=baseline, actions=sorted(actions),
                  rules=[], production_authorized=False)
    engine = Search(train, actions, baseline, support)
    history, rejected = [], set()
    stop = "round_limit"
    for step in range(1, rounds+1):
        proposal = engine.propose(rejected)
        if proposal is None:
            stop = "validation_hold" if rejected else "no_safe_gain"
            break
        rule, mask, gain = proposal
        child = dict(policy, rules=[*policy["rules"], rule])
        check = compare(validation, policy, child)
        inherit = check["gain"] > 0 and not check["lost"] and not check["cost_overruns"]
        history.append(dict(step=step, parent=fingerprint(policy), candidate=fingerprint(child),
                            rule=rule, support=mask.bit_count(), training_gain=gain,
                            validation=check, inherited=inherit))
        if not inherit:
            # A rejection cannot change the parent or the examples available to it.
            rejected.add((rule["action"], mask))
            continue
        policy = child
        engine.remaining &= ~mask
    return dict(policy=policy, history=history, stopped=stop, status="shadow",
                cohort=fingerprint([train, validation]), production_authorized=False)


if __name__ == "__main__":
    import sys
    print(json.dumps(learn(**json.load(sys.stdin)), sort_keys=True, allow_nan=False))
