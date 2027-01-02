"""Synthetic lifecycle and negative controls. No reserve or historical results."""
from copy import deepcopy
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from tools import formd_replication as journal, replication as paired
from tools.replication import encode, pin, trial_receipt
from tools.test_replication_preflight import fixture, pins


def seal(event):
    for role in ("parent", "child"):
        for trial in event[role]["runs"]:
            trial["receipt"] = trial_receipt(event, role, trial)


def campaign(plan, binding):
    events = []
    parent = plan["root"]
    for g, family in enumerate(plan["families"]):
        scope = dict(family=pin([binding, g]), binding=binding)
        child, train = pin(["child", g]), pin(family["train"])
        summary = pin(["summary", g])
        reads = [dict(id=summary, inputs=[family["train"][0][2]]),
                 dict(id=child, inputs=[parent, train, summary])]
        events.append(dict(**scope, kind="freeze", at=family["panels"][0]["opens"]-2,
                           parent=parent, child=child, reads=reads, reads_sha256=pin(reads),
                           previous=pin(events[-1]) if events else binding))
        for panel in family["panels"]:
            score = dict(**scope, kind="score", previous=pin(events[-1]), at=panel["closes"]+1,
                         panel=pin(panel), reviewer=panel["reviewer"])
            for role, algo in (("parent", parent), ("child", child)):
                runs = []
                for seed in plan["seeds"]:
                    key = [panel["id"], role, seed]
                    # Improvements in every weekly block, increasing by generation.
                    hits = [[row[0], int(role == "child" and i % 8 <= g)]
                            for i, row in enumerate(panel["rows"])]
                    runs.append(dict(seed=seed, fit=6, evaluation=2, search=1, retries=0,
                                     fit_id=pin(["fit", key]), evaluation_id=pin(["eval", key]),
                                     hits=hits))
                score[role] = dict(algorithm=algo, train=train, runs=runs,
                                   **{k: plan[k] for k in ("start_model", "evaluator", "objective",
                                                           "cost_meter", "budget")})
            seal(score)
            events.append(score)
        parent = child
    return events


class FormDTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.example = fixture()
        cls.example[0]["gate"] = journal.gate_id()

    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / "journal"
        self.docs = deepcopy(self.example)
        self.plan, self.inv, self.prior = self.docs
        self.expected = pins(*self.docs)

    def limited(self, result):
        for key in ("registration_authorized", "outcome_scoring", "custody_verified",
                    "production_authorized", "l5_verified"):
            self.assertIs(result[key], False)
        self.assertEqual(result["independent_confirmations"], 0)
        self.assertNotIn("reports", result)

    def register(self):
        result = journal.register(self.path, *self.docs, expected=self.expected)
        self.limited(result)
        self.assertEqual(result["decision"], "local_structure_only", result)
        self.binding = self.head = result["binding"]
        self.events = campaign(self.plan, self.binding)
        return result

    def replay(self):
        return journal.audit(self.path, *self.docs, expected=self.expected, expected_head=self.head)

    def record(self, event):
        return journal.record(self.path, *self.docs, event, expected=self.expected, expected_head=self.head)

    def append(self, event):
        result = self.record(event)
        self.limited(result)
        self.assertEqual(result["decision"], "local_structure_only", result)
        self.assertEqual(result["binding"], self.binding)
        self.head = pin(event)
        self.assertEqual(result["head"], self.head)
        return result

    def reject(self, operation, *args, **kwargs):
        before = self.path.read_bytes() if self.path.exists() else None
        result = operation(*args, **kwargs)
        self.limited(result)
        self.assertEqual(result["decision"], "hold")
        self.assertNotIn("head", result)
        self.assertNotIn("binding", result)
        self.assertEqual(before, self.path.read_bytes() if self.path.exists() else None)

    def test_three_families_real_paired_replay(self):
        preview = journal.preflight(*self.docs, expected=self.expected)
        self.limited(preview)
        self.assertFalse(self.path.exists())
        initial = self.register()
        self.assertEqual(preview["binding"], self.binding)
        header = json.loads(self.path.read_bytes())
        self.assertEqual(header, dict(protocol="formd-paired/v1", gate=journal.gate_id(),
                                      expected=self.expected,
                                      preflight=pin(["formd-preflight/v1", self.expected])))
        self.assertEqual(pin(header), self.binding)
        self.assertEqual(initial, self.replay())
        for n, event in enumerate(self.events, 1):
            result = self.append(event)
            self.assertEqual(result["completed_families"], n // 3)
            self.assertEqual(result["next_event"], None if n == 9 else
                             ("freeze", "first_panel", "independent_panel")[n % 3])
            self.assertEqual(result, self.replay())
        with patch.object(paired.gate, "evaluate", wraps=paired.gate.evaluate) as evaluate:
            self.assertEqual(self.replay(), result)
            self.assertEqual(evaluate.call_count, 18)
        self.assertEqual(len(self.path.read_bytes().splitlines()), 10)
        self.reject(self.record, self.events[0])
        self.assertEqual(self.example, self.docs)

    def test_no_registration_on_stale_changed_or_untrusted_plan(self):
        for key in self.expected:
            stale = {**self.expected, key: pin("old")}
            self.reject(journal.register, self.path, *self.docs, expected=stale)
        for expected in (None, {}, {**self.expected, "extra": pin("extra")}):
            self.reject(journal.register, self.path, *self.docs, expected=expected)
        self.plan["budget"] += 1
        self.reject(journal.register, self.path, *self.docs, expected=self.expected)
        self.prior["dependencies"][-1]["id"] = self.inv["panels"][-1]["issuer_order"]
        self.reject(journal.register, self.path, *self.docs, expected=pins(*self.docs))
        self.assertFalse(self.path.exists())

    def test_derived_provenance_alias_and_prior_gate_revision(self):
        for alias in (pin(self.prior["roots"]), pin(self.prior["dependencies"][0]),
                      pin(self.prior["dependencies"][0]["inputs"])):
            docs = deepcopy(self.docs)
            docs[2]["dependencies"][-1]["id"] = alias
            self.reject(journal.register, self.path, *docs, expected=pins(*docs))
        self.plan["gate"] = "60da5a1c011f16c8e0972ec0e887e5016db5010fc1c848ecc747acc5d1f015de"
        self.reject(journal.register, self.path, *self.docs, expected=pins(*self.docs))

    def test_storage_failure_before_judging_and_exclusive_creation(self):
        with patch("os.fsync", side_effect=OSError("private")):
            self.reject(journal.register, self.path, *self.docs, expected=self.expected)
        self.register()
        with self.path.open("r+b") as stream:
            self.reject(journal.register, stream.fileno(), *self.docs, expected=self.expected)
        self.append(self.events[0])
        with patch("os.fsync", side_effect=[OSError("private"), None]), \
                patch.object(paired.gate, "evaluate") as evaluate:
            self.reject(self.record, self.events[1])
            evaluate.assert_not_called()
        self.append(self.events[1])

    @unittest.skipUnless(hasattr(sys, "get_int_max_str_digits") and sys.get_int_max_str_digits(),
                         "requires a decimal conversion limit")
    def test_large_valid_cost_does_not_break_after_append(self):
        budget = 9 * 10 ** (sys.get_int_max_str_digits() - 1)
        self.plan["budget"] = budget
        self.expected = pins(*self.docs)
        self.register()
        self.append(self.events[0])
        event = self.events[1]
        for role in ("parent", "child"):
            for trial in event[role]["runs"]:
                trial["fit"] = budget - 4
        seal(event)
        self.assertEqual(self.append(event), self.replay())

    def test_no_fallback_or_upgrade(self):
        generic = {**self.plan, "gate": paired.gate_id()}
        lock = pin(generic)
        docs = (generic, self.inv, self.prior)
        self.reject(journal.register, self.path, *docs, expected=pins(*docs))
        with self.assertRaises(ValueError):
            paired.register(self.path, self.plan, pin(self.plan))
        self.assertEqual(paired.audit(self.plan, [], pin(self.plan))["decision"], "hold")
        paired.register(self.path, generic, lock)
        self.reject(journal.audit, self.path, *self.docs, expected=self.expected, expected_head=lock)
        self.reject(journal.record, self.path, *self.docs, campaign(self.plan, lock)[0],
                    expected=self.expected, expected_head=lock)
        self.path = self.path.with_name("bound")
        self.register()
        self.reject(journal.register, self.path, *self.docs, expected=self.expected)
        before = self.path.read_bytes()
        for key in (pin(self.plan), self.binding, lock):
            with self.assertRaises(ValueError):
                paired.record(self.path, generic, key, self.head, self.events[0])
        self.assertEqual(self.path.read_bytes(), before)

    def test_every_followup_checks_all_evidence_and_retained_head(self):
        self.register()
        for index in range(2):
            event = self.events[index]
            for which in range(3):
                docs = deepcopy(self.docs)
                if which == 0:
                    docs[0]["budget"] += 1
                elif which == 1:
                    docs[1]["panels"][0]["issuer_order"] = pin("changed")
                else:
                    docs[2]["dependencies"][-1]["id"] = pin("changed")
                for expected in (self.expected, pins(*docs), None):
                    self.reject(journal.record, self.path, *docs, event, expected=expected,
                                expected_head=self.head)
                    self.reject(journal.audit, self.path, *docs, expected=expected,
                                expected_head=self.head)
                docs = list(self.docs)
                docs[which] = None
                self.reject(journal.record, self.path, *docs, event, expected=self.expected,
                            expected_head=self.head)
            self.reject(journal.record, self.path, *self.docs, event, expected=self.expected,
                        expected_head=pin("stale"))
            with patch.object(journal, "gate_id", return_value=pin("new revision")):
                self.reject(self.record, event)
                self.reject(self.replay)
            self.append(event)
        before = self.path.read_bytes()
        with self.assertRaises(TypeError):
            journal.record(self.path, *self.docs, self.events[2], expected_head=self.head)
        with self.assertRaises(TypeError):
            journal.audit(self.path, *self.docs, expected=self.expected)
        self.assertEqual(before, self.path.read_bytes())

    def test_exposure_and_disconnected_reads(self):
        self.register()
        panel = self.plan["families"][-1]["panels"][-1]
        summary = self.inv["panels"][-1]
        for alias in (*panel["rows"][0], panel["id"], pin(panel), pin(panel["rows"][0]),
                      pin(summary), summary["issuer_order"], self.inv["archive"], pin(self.inv),
                      panel["reviewer"], self.plan["cost_meter"], pin(self.prior),
                      *self.prior["observations"][0], self.prior["dependencies"][-1]["id"],
                      pin(self.prior["dependencies"]), self.binding):
            for position in (0, 1):
                event = deepcopy(self.events[0])
                event["reads"][position]["id"] = alias
                if position:
                    event["child"] = alias
                else:
                    event["reads"][1]["inputs"][-1] = alias
                event["reads_sha256"] = pin(event["reads"])
                self.reject(self.record, event)
        for change in ("orphan", "duplicate", "unknown", "extra", "wrong_parent"):
            event = deepcopy(self.events[0])
            node = event["reads"][-1]
            if change == "orphan":
                node["inputs"].pop()
            elif change == "duplicate":
                node["inputs"].append(node["inputs"][0])
            elif change == "unknown":
                node["inputs"].append(pin("untrusted"))
            elif change == "extra":
                node["cache"] = True
            else:
                event["parent"] = node["inputs"][0] = pin("wrong")
            event["reads_sha256"] = pin(event["reads"])
            self.reject(self.record, event)
        for event in self.events[:3]:
            self.append(event)
        freeze = self.events[3]
        trial = self.events[1]["parent"]["runs"][0]
        for alias in (self.events[0]["reads"][0]["id"], pin(trial["hits"]), trial["fit_id"],
                      trial["receipt"], pin(self.events[1])):
            freeze["reads"][0]["id"] = freeze["reads"][1]["inputs"][-1] = alias
            freeze["reads_sha256"] = pin(freeze["reads"])
            self.reject(self.record, freeze)

    def test_resealed_meter_reuse_and_drift(self):
        self.register()
        self.append(self.events[0])
        original = self.events[1]
        for key, value in (("fit", 0), ("evaluation", False), ("search", -1), ("retries", 2),
                           ("search", 2), ("cached", True), ("fit_id", self.head),
                           ("fit_id", original["parent"]["runs"][0]["fit_id"]),
                           ("evaluation_id", original["child"]["runs"][1]["fit_id"])):
            event = deepcopy(original)
            event["child"]["runs"][0][key] = value
            seal(event)
            self.reject(self.record, event)
        for key in ("fit_id", "evaluation_id", "receipt", "search"):
            event = deepcopy(original)
            del event["child"]["runs"][0][key]
            self.reject(self.record, event)
        for key in ("binding", "family", "previous", "reviewer", "panel"):
            event = {**deepcopy(original), key: pin("changed")}
            seal(event)
            self.reject(self.record, event)
        for key in ("algorithm", "train", "evaluator", "objective", "cost_meter", "start_model"):
            event = deepcopy(original)
            event["parent"][key] = pin("changed")
            seal(event)
            self.reject(self.record, event)
        event = deepcopy(original)
        event["child"]["runs"][0]["hits"][0][1] = True
        seal(event)
        self.reject(self.record, event)
        event = deepcopy(original)
        event["child"]["runs"][0]["fit_id"] = pin("new")
        self.reject(self.record, event)
        self.append(original)
        event = self.events[2]
        event["child"]["runs"][1]["evaluation_id"] = original["parent"]["runs"][0]["evaluation_id"]
        seal(event)
        self.reject(self.record, event)

    def test_tampered_journal_and_stale_head(self):
        self.register()
        self.append(self.events[0])
        self.append(self.events[1])
        header, a, b = self.path.read_bytes().splitlines(keepends=True)
        for raw in (header + a, header + b, header + b + a, header + a + a + b,
                    header + a + b[:-1], header + a + b" " + b,
                    encode({**json.loads(header), "protocol": "old"}) + b"\n" + a + b,
                    header + encode({**json.loads(a), "at": 17}) + b"\n" + b):
            self.path.write_bytes(raw)
            self.reject(self.replay)
            self.reject(self.record, self.events[2])

    def test_first_statistical_hold_consumes_look_and_forbids_suffix(self):
        self.register()
        self.append(self.events[0])
        event = self.events[1]
        for hit in event["child"]["runs"][0]["hits"]:
            hit[1] = 0
        seal(event)
        result = self.record(event)
        self.limited(result)
        self.assertEqual(result["reason"], "paired_gate")
        self.head = pin(event)
        self.assertEqual(result["head"], self.head)
        self.assertEqual(result, self.replay())
        extra = self.events[2]
        extra["previous"] = self.head
        seal(extra)
        self.reject(self.record, extra)
        self.path.write_bytes(self.path.read_bytes() + encode(extra) + b"\n")
        self.head = pin(extra)
        self.reject(self.replay)

    def test_six_panel_adjustment_still_applies(self):
        self.register()
        self.append(self.events[0])
        event = self.events[1]
        # Two fixes in each of six weeks pass the one-panel gate only.
        for i, hit in enumerate(event["child"]["runs"][0]["hits"]):
            hit[1] = int(i in (0, 1, 5, 6, 13, 14, 21, 22, 29, 30, 37, 38))
        seal(event)
        result = self.record(event)
        self.assertEqual(result["reason"], "campaign_significance")
        self.head = pin(event)
        self.assertEqual(result, self.replay())

    def test_one_flat_seed_blocks_rising_aggregate(self):
        self.register()
        for event in self.events[:4]:
            self.append(event)
        event = self.events[4]
        for i, hit in enumerate(event["child"]["runs"][0]["hits"]):
            hit[1] = int(i % 8 == 0)
        seal(event)
        result = self.record(event)
        self.assertEqual(result["reason"], "seed_efficiency")
        self.head = pin(event)
        self.assertEqual(result, self.replay())
