"""Local, pre-registration Form D structure checks. See docs/replication-preflight.md."""
from datetime import date, timedelta
from hashlib import sha256
from itertools import groupby
import json
import os
from pathlib import Path
import stat

from . import meta_gate, replication
from .replication import digest, pin, positive


ARCHIVE = "b41e49d0dd3ef0bfa34286c9c31023bae132e1bf2e1c8d5766a14850d1b3cff6"
SOURCE = ("https://huggingface.co/datasets/weio-ops/sec-form-d/resolve/"
          "4c185803226e8adb1891935e8fa452e1a6d06357/data/offerings.csv.gz")
PUBLIC_SIZE = 2222
PUBLIC_SHA256 = "b9f1e0a583c0f39a28d676a74258092f32b58d4e7cb3838c73d890cb4f8bdcb9"
ORIGINS = ("root", "objective", "evaluator", "start_model", "learner", "cost_meter", "gate")
WEEKS = 13


class _Hold(Exception):
    """Only fixed reason codes may leave this module."""


def _require(ok, reason):
    if not ok:
        raise _Hold(reason)


def _fields(obj, names, reason):
    _require(type(obj) is dict and all(type(k) is str for k in obj)
             and obj.keys() == set(names), reason)


def _ids(values, reason):
    _require(type(values) is list and values and all(map(digest, values))
             and len(set(values)) == len(values), reason)


def _inventory(data):
    _fields(data, ("archive", "source", "historical", "issuers", "panels",
                   "outcome_scoring", "production_authorized", "l5_verified"), "inventory_schema")
    _require(digest(data["archive"]) and data["archive"] == ARCHIVE
             and type(data["source"]) is str and data["source"] == SOURCE
             and data["historical"] is True and data["outcome_scoring"] is False
             and data["production_authorized"] is False and data["l5_verified"] is False,
             "inventory_scope")
    panels = data["panels"]
    _require(type(panels) is list and len(panels) == 6 and positive(data["issuers"]),
             "inventory_schema")
    previous, total = date.min, 0
    for i, item in enumerate(panels):
        _fields(item, ("year", "stage", "start", "close", "settled", "weeks",
                       "smallest_week", "issuers", "issuer_order"), "inventory_schema")
        year = 2020 + i // 2
        stage = ("primary", "replication")[i % 2]
        start = date(year, 1, 1) + timedelta(weeks=26 * (i % 2))
        close = start + timedelta(days=7 * WEEKS - 1)
        settled = close + timedelta(days=90)
        _require(positive(item["year"]) and item["year"] == year
                 and positive(item["weeks"]) and item["weeks"] == WEEKS
                 and type(item["stage"]) is str and item["stage"] == stage
                 and all(type(item[k]) is str and item[k] == day.isoformat()
                         for k, day in (("start", start), ("close", close), ("settled", settled)))
                 and previous < start, "inventory_calendar")
        _require(positive(item["issuers"]) and positive(item["smallest_week"])
                 and item["issuers"] >= meta_gate.MIN_CASES
                 and item["smallest_week"] >= meta_gate.MIN_GROUP_CASES
                 and WEEKS * item["smallest_week"] <= item["issuers"], "inventory_support")
        previous = settled
        total += item["issuers"]
    _ids([p["issuer_order"] for p in panels], "inventory_order")
    _require(total == data["issuers"], "inventory_total")


def _plan(plan, required_gate):
    # validate() enforces the protocol, identities and evaluation clock. Also
    # close its extensible mappings and require ordinary JSON lists here.
    _fields(plan, (*ORIGINS, "stopping", "budget", "registered_at", "seeds", "families"),
            "plan_schema")
    _require(digest(plan["gate"]) and type(plan["stopping"]) is str
             and type(plan["seeds"]) is list and all(map(positive, plan["seeds"]))
             and type(plan["families"]) is list and len(plan["families"]) == 3, "plan_schema")
    for family in plan["families"]:
        _fields(family, ("train", "settled", "panels"), "plan_schema")
        _require(type(family["panels"]) is list and len(family["panels"]) == 2, "plan_schema")
        for panel in family["panels"]:
            _fields(panel, ("id", "opens", "closes", "reviewer", "rows"), "plan_schema")
    try:
        if required_gate is None:
            replication.validate(plan)
        else:
            replication._validate(plan, required_gate)
    except ValueError:
        raise _Hold("invalid_plan") from None


def _claim(used, values):
    """One namespace, including derived commitments. No set union before checking."""
    for value in values:
        _require(value not in used, "identity_alias")
        used.add(value)


def _reserve(used, panel, summary):
    rows = panel["rows"]
    _require(len(rows) == summary["issuers"], "panel_count")
    sources = [r[2] for r in rows]
    _require(pin(sources) == summary["issuer_order"] and all(s[0] < "8" for s in sources),
             "panel_order")
    _claim(used, (panel["id"], pin(panel), pin(rows), pin(summary), summary["issuer_order"]))
    sizes = []
    for group, block in groupby(rows, key=lambda r: r[1]):
        # The producer concatenates lexically sorted weeks. A group may
        # repeat inside one block only. Its opaque ID carries no date.
        _claim(used, [group])
        previous, size = "", 0
        for row in block:
            case, _, source = row
            _claim(used, (case, source, pin(row)))
            _require(previous < source, "week_order")
            previous = source
            size += 1
        sizes.append(size)
    _require(len(sizes) == WEEKS and min(sizes) == summary["smallest_week"], "week_support")


def _development(used, training, observations):
    # A training row or manifest may recur unchanged in later generations.
    # Reusing just a case or source with different peers is ambiguous.
    groups, known_rows, manifests = set(), set(), set()
    sources = set()
    for index, rows in enumerate([*training, observations]):
        manifest = pin(rows)
        if manifest not in manifests:
            _claim(used, [manifest])
            manifests.add(manifest)
        for row in rows:
            case, group, source = row
            key = pin(row)
            if key in known_rows:
                _require(index < len(training), "prior_not_additional")
                continue
            if group not in groups:
                _claim(used, [group])
                groups.add(group)
            _claim(used, (case, source, key))
            sources.add(source)
            known_rows.add(key)
    return manifests, sources


def _reserved(plan, inventory):
    reserved = set()
    _claim(reserved, (ARCHIVE, pin(inventory), pin(inventory["panels"]),
                      pin(plan), pin(plan["families"])))
    for i, family in enumerate(plan["families"]):
        _claim(reserved, (pin(family), pin(family["panels"])))
        for j, panel in enumerate(family["panels"]):
            _reserve(reserved, panel, inventory["panels"][i * 2 + j])
    return reserved


def _evidence(plan, reserved, prior):
    _fields(prior, ("training", "observations", "roots", "dependencies"), "prior_schema")
    training = [family["train"] for family in plan["families"]]
    _require(type(prior["training"]) is list and all(map(digest, prior["training"]))
             and prior["training"] == list(map(pin, training)), "training_coverage")
    try:
        replication.identities(prior["observations"])
    except ValueError:
        raise _Hold("prior_observations") from None

    used = reserved.copy()
    _claim(used, (plan[k] for k in ORIGINS))
    _claim(used, {p["reviewer"] for f in plan["families"] for p in f["panels"]})
    manifests, sources = _development(used, training, prior["observations"])

    _ids(prior["roots"], "dependency_roots")
    roots = set(prior["roots"])
    allowed = manifests | sources | {plan[k] for k in ("root", "start_model", "objective")}
    _require(manifests <= roots <= allowed, "dependency_roots")
    nodes = prior["dependencies"]
    _require(type(nodes) is list and nodes, "dependency_graph")
    # Requiring earlier definitions rules out cycles. A single sink ensures
    # every declared leaf and intermediate contributes to the final summary.
    known, consumed = roots.copy(), set()
    # The same list can describe both the roots and a node's inputs. None
    # of these derived commitments may masquerade as an opaque identity.
    derived = {pin(value) for value in (prior["training"], prior["roots"], nodes, prior)}
    for node in nodes:
        _fields(node, ("id", "inputs"), "dependency_graph")
        _require(digest(node["id"]), "dependency_graph")
        _claim(used, [node["id"]])
        inputs = node["inputs"]
        _ids(inputs, "dependency_inputs")
        _require(known.issuperset(inputs), "dependency_inputs")
        derived.update((pin(inputs), pin(node)))
        known.add(node["id"])
        consumed.update(inputs)
    _require(known - consumed == {nodes[-1]["id"]}, "dependency_coverage")
    _claim(used, derived)
    return used


def _report(**fields):
    return dict(registration_authorized=False, outcome_scoring=False, custody_verified=False,
                production_authorized=False, l5_verified=False, **fields)


def _checked(plan, inventory, prior, expected, required_gate=None):
    """Return the binding and identity sets only after checking all three documents."""
    _fields(expected, ("plan", "inventory", "prior"), "missing_commitments")
    _require(all(map(digest, expected.values())), "invalid_commitments")
    _inventory(inventory)
    _plan(plan, required_gate)
    reserved = _reserved(plan, inventory)
    used = _evidence(plan, reserved, prior)
    for name, value in (("plan", plan), ("inventory", inventory), ("prior", prior)):
        _require(pin(value) == expected[name], name + "_drift")
    return pin(["formd-preflight/v1", expected]), reserved, used


def preflight(plan=None, inventory=None, prior=None, *, expected=None):
    """Check in-memory documents against three externally retained canonical pins."""
    try:
        binding, _, _ = _checked(plan, inventory, prior, expected)
        return _report(decision="local_structure_only", binding=binding)
    except _Hold as error:
        return _report(decision="hold", reason=error.args[0])
    except (ValueError, TypeError, KeyError, IndexError, OverflowError, RecursionError, OSError):
        return _report(decision="hold", reason="malformed_or_unavailable")


def _public_bytes():
    # Fixed sibling only. Walk from / with no-follow on *each* component.
    parent = Path(__file__).absolute().parents[2]
    directory = parent / "CTOLoopRust" / "tests" / "fixtures"
    name = "formd-reserve-v1.json"
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open("/", flags | os.O_DIRECTORY)
    try:
        for part in directory.parts[1:]:
            child = os.open(part, flags | os.O_DIRECTORY, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.stat(name, dir_fd=fd, follow_symlinks=False)
        _require(stat.S_ISREG(info.st_mode) and info.st_size == PUBLIC_SIZE, "fixture_unavailable")
        with os.fdopen(os.open(name, flags, dir_fd=fd), "rb") as stream:
            current = os.fstat(stream.fileno())
            _require(os.path.samestat(info, current) and current.st_size == PUBLIC_SIZE,
                     "fixture_unavailable")
            return stream.read(PUBLIC_SIZE + 1)
    finally:
        os.close(fd)


def aggregate_readiness():
    """Aggregate only. No plan, evidence or file arguments. Always holds."""
    blockers = ["missing_bound_plan", "missing_row_manifests", "missing_prior_exposure",
                "missing_dependencies", "missing_custodian_evidence"]
    try:
        raw = _public_bytes()
        _require(len(raw) == PUBLIC_SIZE and sha256(raw).hexdigest() == PUBLIC_SHA256,
                 "fixture_drift")
        data = json.loads(raw)
        _inventory(data)
        return _report(decision="hold", aggregate_checked=True, panels=len(data["panels"]),
                       issuers=data["issuers"], inventory_pin=pin(data), blockers=blockers)
    except _Hold as error:
        blockers.insert(0, error.args[0])
    except (OSError, ValueError, AttributeError, NotImplementedError):
        blockers.insert(0, "fixture_unavailable")
    return _report(decision="hold", aggregate_checked=False, blockers=blockers)


if __name__ == "__main__":
    print(json.dumps(aggregate_readiness(), sort_keys=True))
