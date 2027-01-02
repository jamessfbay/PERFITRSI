"""Synthetic only. No data loader, journal or scoring."""
from copy import deepcopy
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

from tools import replication, replication_preflight as check
from tools.replication import pin


def order(rows):
    # Independent producer recipe, preserving source order.
    return sha256(json.dumps([r[2] for r in rows], separators=(",", ":")).encode()).hexdigest()


def development_row(tag):
    return [pin([tag, i]) for i in range(3)]


def evidence(plan, observations):
    training = [pin(f["train"]) for f in plan["families"]]
    roots = list(dict.fromkeys(training + [pin(observations), plan["root"]]))
    nodes = [dict(id=pin("history"), inputs=roots[:-1]),
             dict(id=pin("summary"), inputs=[roots[-1], pin("history")])]
    return dict(training=training, observations=observations, roots=roots, dependencies=nodes)


def fixture():
    plan = dict(root=pin("root"), learner=pin("learner"), start_model=pin("start"),
                objective=pin("task"), evaluator=pin("eval"), cost_meter=pin("meter"),
                gate=replication.gate_id(), stopping="first_hold", budget=10,
                registered_at=10, seeds=[1, 2, 3], families=[])
    inventory = dict(archive=check.ARCHIVE, source=check.SOURCE, historical=True,
                     outcome_scoring=False, production_authorized=False, l5_verified=False,
                     panels=[], issuers=0)
    calendar = [
        ("2020-01-01", "2020-03-31", "2020-06-29"),
        ("2020-07-01", "2020-09-29", "2020-12-28"),
        ("2021-01-01", "2021-04-01", "2021-06-30"),
        ("2021-07-02", "2021-09-30", "2021-12-29"),
        ("2022-01-01", "2022-04-01", "2022-06-30"),
        ("2022-07-02", "2022-09-30", "2022-12-29"),
    ]
    for i, (start, close, settled) in enumerate(calendar):
        if i % 2 == 0:
            plan["families"].append(dict(train=[development_row(i)], settled=5, panels=[]))
        rows = []
        for week in range(13):
            sources = sorted("4" + pin(["source", i, week, j])[1:]
                             for j in range(5 if week == 0 else 8))
            for source in sources:
                rows.append([pin(["case", source]), pin(["group", i, week]), source])
        panel = dict(id=pin(["panel", i]), opens=20 + 10*i, closes=25 + 10*i,
                     reviewer=pin(["reviewer", i % 2]), rows=rows)
        plan["families"][-1]["panels"].append(panel)
        inventory["panels"].append(dict(year=int(start[:4]), stage=("primary", "replication")[i % 2],
                                        start=start, close=close, settled=settled, weeks=13,
                                        smallest_week=5, issuers=len(rows), issuer_order=order(rows)))
        inventory["issuers"] += len(rows)
    return plan, inventory, evidence(plan, [development_row("earlier")])


def pins(plan, inventory, prior):
    return dict(plan=pin(plan), inventory=pin(inventory), prior=pin(prior))


class PreflightTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.example = fixture()

    def sample(self):
        return deepcopy(self.example)

    def assert_limited(self, result):
        for key in ("registration_authorized", "custody_verified", "outcome_scoring",
                    "production_authorized", "l5_verified"):
            self.assertIs(result[key], False)

    def reject(self, docs, reason=None, *, expected=None):
        # Unless explicitly testing stale pins, re-pin even adversarial inputs.
        result = check.preflight(*docs, expected=pins(*docs) if expected is None else expected)
        self.assert_limited(result)
        self.assertEqual(result["decision"], "hold")
        self.assertNotIn("binding", result)
        if reason:
            self.assertEqual(result["reason"], reason)
        self.assertRegex(result["reason"], r"^[a-z_]+$")
        return result

    def test_local_only_deterministic_no_journal_or_score(self):
        docs = self.sample()
        expected = pins(*docs)
        with patch.object(replication, "register") as register, patch.object(replication, "audit") as audit, \
                patch.object(replication, "record") as record, patch.object(replication.gate, "evaluate") as score:
            result = check.preflight(*docs, expected=expected)
            self.assert_limited(result)
            self.assertEqual(result["decision"], "local_structure_only")
            self.assertEqual(result["binding"], pin(["formd-preflight/v1", expected]))
            self.assertEqual(result, check.preflight(*docs, expected=dict(reversed(expected.items()))))
            self.assertEqual(self.example, docs)
            for method in (register, audit, record, score):
                method.assert_not_called()

    def test_each_commitment_independent(self):
        for name in ("plan", "inventory", "prior"):
            expected = pins(*self.example)
            expected[name] = pin("stale")
            self.reject(self.example, name + "_drift", expected=expected)
            expected[name] = "F" * 64
            self.reject(self.example, "invalid_commitments", expected=expected)
            del expected[name]
            self.reject(self.example, "missing_commitments", expected=expected)
        plan, inv, prior = self.sample()
        plan["budget"] += 1
        self.reject((plan, inv, prior), "plan_drift", expected=pins(*self.example))
        prior["dependencies"][1]["id"] = pin("different")
        self.assertNotEqual(check.preflight(plan, inv, prior, expected=pins(plan, inv, prior))["binding"],
                            check.preflight(*self.example, expected=pins(*self.example))["binding"])

    def test_absent_malformed_and_extra_fields(self):
        self.assertEqual(check.preflight()["decision"], "hold")
        for index in range(3):
            for bad in (None, [], {}, True, "file:///never-read"):
                docs = list(self.sample())
                docs[index] = bad
                self.reject(docs)
        docs = self.sample()
        plan, inv, prior = docs
        family = plan["families"][0]
        for obj in (*docs, family, family["panels"][0], inv["panels"][0], prior["dependencies"][0]):
            obj["unknown"] = "opaque"
            self.reject(docs)
            del obj["unknown"]
            for key in list(obj):
                value = obj.pop(key)
                self.reject(docs)
                obj[key] = value
        for obj, key, bad in ((plan, "budget", True), (plan, "seeds", [1, 1, 3]),
                              (plan, "gate", pin("wrong")), (plan, "stopping", "retry"),
                              (family, "settled", 11), (family, "panels", tuple(family["panels"])),
                              (family["panels"][0], "opens", 10), (family["panels"][1], "opens", 25),
                              (family, "train", [[1, 2, 3]]), (prior, "observations", [[None]])):
            original, obj[key] = obj[key], bad
            self.reject(docs)
            obj[key] = original

    def test_exact_inventory_and_calendar(self):
        docs = self.sample()
        inv = docs[1]
        for key, value in (("historical", 1), ("production_authorized", 0), ("l5_verified", True),
                           ("outcome_scoring", True), ("source", check.SOURCE + "?x"),
                           ("archive", pin("other")), ("issuers", 606.0), ("issuers", 607),
                           ("panels", inv["panels"][:-1]), ("panels", inv["panels"][::-1])):
            with self.subTest(key=key):
                self.reject((docs[0], {**inv, key: value}, docs[2]))
        first = inv["panels"][0]
        for key, value in (("year", 2020.0), ("year", 2019), ("stage", "replication"),
                           ("start", "20200101"), ("start", "2020-01-02"), ("close", "2020-04-01"),
                           ("settled", "2020-06-28"), ("settled", "2020-07-01"), ("weeks", 13.0),
                           ("weeks", 12), ("issuers", 101.0), ("smallest_week", 4),
                           ("smallest_week", 8), ("smallest_week", 5.0),
                           ("issuer_order", inv["panels"][1]["issuer_order"])):
            with self.subTest(key=key):
                original, first[key] = first[key], value
                self.reject(docs)
                first[key] = original

    def test_panel_position_order_and_counts(self):
        docs = self.sample()
        a, b = docs[0]["families"][0]["panels"]
        a["rows"], b["rows"] = b["rows"], a["rows"]
        self.reject(docs, "panel_order")
        docs = self.sample()
        summaries = docs[1]["panels"]
        summaries[0]["issuers"] += 1
        summaries[1]["issuers"] -= 1
        self.reject(docs, "panel_count")
        docs = self.sample()
        rows = docs[0]["families"][0]["panels"][0]["rows"]
        rows[0], rows[1] = rows[1], rows[0]
        self.reject(docs, "panel_order")
        docs[1]["panels"][0]["issuer_order"] = order(rows)
        self.reject(docs, "week_order")
        rows[0][2] = "8" * 64
        docs[1]["panels"][0]["issuer_order"] = order(rows)
        self.reject(docs, "panel_order")

    def test_week_blocks_and_exact_minimum(self):
        docs = self.sample()
        docs[1]["panels"][0]["smallest_week"] += 1
        self.reject(docs, "week_support")
        docs = self.sample()
        rows = docs[0]["families"][0]["panels"][0]["rows"]
        rows[1][1], rows[6][1] = rows[6][1], rows[1][1]
        self.reject(docs)
        docs = self.sample()
        rows = docs[0]["families"][0]["panels"][0]["rows"]
        for row in rows[13:21]:
            row[1] = rows[5][1]
        rows[5:21] = sorted(rows[5:21], key=lambda r: r[2])
        docs[1]["panels"][0]["issuer_order"] = order(rows)
        self.reject(docs, "week_support")

    def test_reserved_aliases_even_with_matching_development_proof(self):
        panel = self.example[0]["families"][2]["panels"][1]
        rows = panel["rows"]
        for alias in (*rows[0], panel["id"], pin(rows[0]), pin(rows), pin(panel),
                      self.example[1]["panels"][-1]["issuer_order"], pin(self.example[1]["panels"][-1])):
            for target in ("train", "prior", "summary", "input", "id", "case", "reviewer", *check.ORIGINS):
                with self.subTest(target=target):
                    plan, inv, prior = self.sample()
                    first = plan["families"][0]
                    if target == "train":
                        first["train"][0][1] = alias
                    elif target == "prior":
                        prior["observations"][0][2] = alias
                    elif target == "case":
                        first["panels"][0]["rows"][0][0] = alias
                    elif target in ("id", "reviewer"):
                        first["panels"][0][target] = alias
                    elif target in check.ORIGINS:
                        plan[target] = alias
                    prior = evidence(plan, prior["observations"])
                    if target == "summary":
                        prior["dependencies"][-1]["id"] = alias
                    if target == "input":
                        prior["dependencies"][0]["inputs"].append(alias)
                    self.reject((plan, inv, prior))

    def test_within_panel_and_reverse_aliases(self):
        docs = self.sample()
        plan, inv, prior = docs
        panel = plan["families"][0]["panels"][0]
        rows = panel["rows"]
        nodes = prior["dependencies"]
        for alias in (rows[0][1], rows[1][2], panel["id"], pin(rows[1]),
                      pin(plan["families"][1]["train"]), pin(prior["observations"][0]),
                      pin(prior["observations"]), nodes[0]["id"], pin(nodes[0]["inputs"]),
                      pin(nodes[0]), pin(nodes), pin(prior)):
            rows[0][0] = alias
            self.reject(docs, "identity_alias")
        plan, inv, prior = self.sample()
        for alias in (pin(plan), pin(plan["families"][0]), pin(inv)):
            prior["dependencies"][-1]["id"] = alias
            self.reject((plan, inv, prior), "identity_alias")

    def test_closed_dependency_provenance(self):
        for change in ("empty", "cycle", "self", "forward", "unknown", "extra_root", "unused_root",
                       "missing_train", "missing_prior", "duplicate_root", "duplicate_input", "no_inputs",
                       "duplicate_node", "shadow", "orphan", "no_roots", "undeclared", "bad_id"):
            with self.subTest(change=change):
                plan, inv, prior = self.sample()
                roots, nodes = prior["roots"], prior["dependencies"]
                a, b = nodes
                match change:
                    case "empty": nodes.clear()
                    case "cycle": a["inputs"].append(b["id"])
                    case "self": a["inputs"].append(a["id"])
                    case "forward": nodes.reverse()
                    case "unknown": a["inputs"].append(pin("unknown"))
                    case "extra_root":
                        roots.append(pin("unknown"))
                        a["inputs"].append(roots[-1])
                    case "unused_root": roots.append(plan["objective"])
                    case "missing_train" | "missing_prior":
                        key = roots.pop(1 if change == "missing_train" else -2)
                        a["inputs"].remove(key)
                    case "duplicate_root": roots.append(roots[0])
                    case "duplicate_input": a["inputs"].append(roots[0])
                    case "no_inputs": a["inputs"].clear()
                    case "duplicate_node": b["id"] = a["id"]
                    case "shadow": a["id"] = roots[0]
                    case "orphan": b["inputs"].remove(a["id"])
                    case "no_roots": roots.clear()
                    case "undeclared": a["inputs"].append(prior["observations"][0][2])
                    case "bad_id": b["id"] = []
                self.reject((plan, inv, prior))

    def test_training_coverage_and_genuinely_additional_observations(self):
        plan, inv, prior = self.sample()
        train = plan["families"][0]["train"]
        for obs in ([], deepcopy(train), [train[0], *prior["observations"]]):
            self.reject((plan, inv, evidence(plan, obs)))
        prior["training"].reverse()
        self.reject((plan, inv, prior), "training_coverage")
        plan["families"][2]["train"] = deepcopy(train)
        docs = (plan, inv, evidence(plan, prior["observations"]))
        self.assertEqual(check.preflight(*docs, expected=pins(*docs))["decision"], "local_structure_only")
        plan["families"][2]["train"][0][1] = pin("other group")
        self.reject((plan, inv, evidence(plan, prior["observations"])), "identity_alias")

    def test_redaction_and_inert_values(self):
        marker = "file:///never-open-this"
        docs = self.sample()
        docs[2]["dependencies"][0]["inputs"].append(marker)
        with patch("os.open", side_effect=AssertionError), patch("builtins.open", side_effect=AssertionError):
            result = self.reject(docs)
        self.assertNotIn(marker, json.dumps(result))
        self.assertNotIn(docs[0]["root"], json.dumps(result))
        with patch.object(replication, "validate", side_effect=ValueError(marker)):
            self.reject(self.example, "invalid_plan")

    def test_aggregate_pin_before_parsing_and_no_authority(self):
        for bad in (b"x" * check.PUBLIC_SIZE, b"short", OSError("private")):
            with patch.object(check, "_public_bytes", side_effect=bad if isinstance(bad, OSError) else None,
                              return_value=bad), patch.object(json, "loads", side_effect=AssertionError):
                result = check.aggregate_readiness()
            self.assertFalse(result["aggregate_checked"])
            self.assertNotIn("private", str(result))
            self.assertEqual(result["decision"], "hold")
            self.assert_limited(result)
        raw = json.dumps(self.example[1]).encode()
        with patch.object(check, "_public_bytes", return_value=raw), \
                patch.object(check, "PUBLIC_SIZE", len(raw)), \
                patch.object(check, "PUBLIC_SHA256", sha256(raw).hexdigest()):
            result = check.aggregate_readiness()
        self.assertTrue(result["aggregate_checked"])
        self.assertEqual(result["issuers"], 606)
        self.assertEqual(result["decision"], "hold")
        self.assertEqual(len(result["blockers"]), 5)
        self.assertNotIn("issuer_order", str(result))
        self.assert_limited(result)

    def test_fixture_reader_fails_closed_at_symlink(self):
        import os
        import stat
        from types import SimpleNamespace

        link = SimpleNamespace(st_mode=stat.S_IFLNK, st_size=check.PUBLIC_SIZE)
        with patch.object(os, "open", return_value=100) as op, patch.object(os, "close"), \
                patch.object(os, "stat", return_value=link) as info:
            result = check.aggregate_readiness()
        self.assertFalse(result["aggregate_checked"])
        self.assertEqual(result["blockers"][0], "fixture_unavailable")
        info.assert_called_once_with("formd-reserve-v1.json", dir_fd=100, follow_symlinks=False)
        for call in op.call_args_list:
            self.assertTrue(call.args[1] & os.O_NOFOLLOW)
            self.assertTrue(call.args[1] & os.O_DIRECTORY)
