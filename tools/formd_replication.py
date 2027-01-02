"""Bound, local-only Form D journal. See docs/replication-preflight.md."""
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import stat

from . import replication as paired, replication_preflight as guard
from .replication import digest, encode, pin
from .replication_preflight import _Hold, _claim, _fields, _ids, _require

PROTOCOL = "formd-paired/v1"
_TERMINAL = {"paired_gate", "campaign_significance", "efficiency", "seed_efficiency"}


def gate_id():
    """Bind the paired rules, preflight and this journal implementation."""
    return pin([PROTOCOL, paired.gate_id(),
                sha256(Path(guard.__file__).read_bytes()).hexdigest(),
                sha256(Path(__file__).read_bytes()).hexdigest()])


def _snapshot(value):
    # Never validate one representation and persist another (e.g. tuple -> list).
    if type(value) is dict and all(type(k) is str for k in value):
        return {k: _snapshot(v) for k, v in value.items()}
    if type(value) is list:
        return [_snapshot(v) for v in value]
    if type(value) in (str, int, bool):
        return value
    raise _Hold("invalid_document")


def _freeze(event, used, derived):
    reads = event["reads"]
    _require(type(reads) is list and reads, "missing_reads")
    outputs, consumed = set(), set()
    for node in reads:
        _fields(node, ("id", "inputs"), "read_schema")
        _require(digest(node["id"]), "read_schema")
        _ids(node["inputs"], "read_inputs")
        _claim(used, [node["id"]])
        derived.update((pin(node), pin(node["inputs"])))
        outputs.add(node["id"])
        consumed.update(node["inputs"])
    # paired.check_reads also enforces topological order, the exact permitted
    # roots for this generation and direct parent/training edges at the sink.
    _require(outputs - consumed == {event["child"]}, "disconnected_reads")
    derived.add(pin(reads))


def _score(event, used, derived):
    for role in ("parent", "child"):
        arm = event[role]
        _fields(arm, ("algorithm", "train", "start_model", "evaluator", "objective",
                      "cost_meter", "budget", "runs"), "arm_schema")
        _require(type(arm["runs"]) is list, "arm_schema")
        derived.update((pin(arm), pin(arm["runs"])))
        for trial in arm["runs"]:
            _fields(trial, ("seed", "fit", "evaluation", "search", "retries", "fit_id",
                            "evaluation_id", "hits", "receipt"), "trial_schema")
            # A scope-specific content receipt alone cannot detect a re-labelled fit.
            ids = [trial[k] for k in ("fit_id", "evaluation_id", "receipt")]
            _require(all(map(digest, ids)), "meter_identity")
            _claim(used, ids)
            hits = trial["hits"]
            _require(type(hits) is list and all(
                type(pair) is list and len(pair) == 2 and type(pair[1]) is int
                and pair[1] in (0, 1) for pair in hits), "invalid_hits")
            derived.update((pin(trial), pin(hits)))
            derived.update(map(pin, hits))


def _history(events, binding, used):
    _require(len(events) <= 9, "look_limit")
    _claim(used, [binding, *(pin([binding, i]) for i in range(3))])
    # Input lists and hit vectors can recur. Their commitments must never
    # serve as read outputs or fresh meter IDs, even in later families.
    derived = set()
    common = ("kind", "binding", "previous", "family", "at", "parent", "child")
    for index, event in enumerate(events):
        freeze = index % 3 == 0
        extra = ("reads", "reads_sha256") if freeze else ("panel", "reviewer")
        _fields(event, common + extra, "event_schema")
        _require(event["binding"] == binding, "binding_drift")
        _claim(used, [pin(event)])
        if freeze:
            _freeze(event, used, derived)
        else:
            _score(event, used, derived)
    _claim(used, derived)


def _report(**fields):
    return guard._report(protocol=PROTOCOL, independent_confirmations=0, **fields)


def _open_journal(path, flags):
    return os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK)


def _journal(path, header, plan, reserved, used, expected_head, submission):
    binding = pin(header)
    writing = submission is not None
    with open(os.fspath(path), "r+b" if writing else "rb", opener=_open_journal) as stream:
        _require(stat.S_ISREG(os.fstat(stream.fileno()).st_mode), "invalid_journal")
        fcntl.flock(stream, fcntl.LOCK_EX if writing else fcntl.LOCK_SH)
        events = paired._read(stream, header)
        _require(digest(expected_head) and
                 expected_head == (pin(events[-1]) if events else binding), "custody_mismatch")
        count = len(events)
        if writing:
            events.append(_snapshot(submission))
        _history(events, binding, used)
        state = paired._initial(binding, diagnostics=False)
        accepted = 0

        def accept(index):
            nonlocal accepted
            if index == count:
                paired._append(stream, encode(events[index]))
            accepted += 1

        try:
            paired._replay(state, plan, events, binding, reserved, accept)
        except ValueError as error:
            # Only a fully checked, consumed look can end in a statistical hold.
            # A suffix after a hold is damage, even under a matching last hash.
            if accepted != len(events) or str(error) not in _TERMINAL:
                raise _Hold("invalid_history") from None
            return _report(decision="hold", reason=str(error), binding=binding, head=state["head"])
        return _status(binding, state)


def _status(binding, state):
    return _report(decision="local_structure_only", binding=binding, head=state["head"],
                   completed_families=state["completed"],
                   next_event=None if state["decision"] == "offline_replicated" else state["decision"])


def _run(path, plan, inventory, prior, expected, *, operation, expected_head=None, event=None):
    try:
        plan, inventory, prior, expected = _snapshot([plan, inventory, prior, expected])
        gate = gate_id()
        proof, reserved, used = guard._checked(plan, inventory, prior, expected, gate)
        header = dict(protocol=PROTOCOL, gate=gate, expected=expected, preflight=proof)
        _claim(used, [proof, pin(expected)])
        if operation in ("preflight", "register"):
            binding = pin(header)
            _history([], binding, used)
            state = paired._initial(binding, diagnostics=False)
            paired._replay(state, plan, [], binding, reserved)
            if operation == "preflight":
                return _report(decision="local_structure_only", binding=binding, preflight=proof)
            paired._create(path, header)
            return _status(binding, state)
        _require(operation == "audit" or (operation == "record" and event is not None), "event_schema")
        return _journal(path, header, plan, reserved, used, expected_head, event)
    except _Hold as error:
        return _report(decision="hold", reason=error.args[0])
    except FileExistsError:
        return _report(decision="hold", reason="already_registered")
    except (ValueError, TypeError, IndexError, KeyError, OSError, OverflowError, RecursionError):
        return _report(decision="hold", reason="invalid_or_unavailable")


def preflight(plan, inventory, prior, *, expected):
    """Preview the exact genesis commitment without opening a journal."""
    return _run(None, plan, inventory, prior, expected, operation="preflight")


def register(path, plan, inventory, prior, *, expected):
    """Create one exclusive journal only after validating the retained commitments."""
    return _run(path, plan, inventory, prior, expected, operation="register")


def record(path, plan, inventory, prior, event, *, expected, expected_head):
    """Submit a freeze or score under the independently retained current head."""
    return _run(path, plan, inventory, prior, expected, operation="record",
                expected_head=expected_head, event=event)


def audit(path, plan, inventory, prior, *, expected, expected_head):
    """Read-only replay. A plan-only journal can never supply this header."""
    return _run(path, plan, inventory, prior, expected, operation="audit", expected_head=expected_head)
