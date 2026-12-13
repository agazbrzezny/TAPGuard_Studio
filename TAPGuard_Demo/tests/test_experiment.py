"""Real model variants: one added edge removed, accepted analyses untouched."""
from __future__ import annotations

import copy
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import find_goal_preserving_repairs, read_preset
from analysis_service import make_run, recheck_repair
from experiment import (accept_variant_result, added_prerequisites, comparison_rows,
                        make_variant, matches_repair)
from experimental_extensions import guided_repair


class ExperimentTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original = make_run(read_preset("Hermes · shared route (unsafe)"))
        edges = find_goal_preserving_repairs(cls.original["acts"], cls.original["ttl"])
        cls.after = recheck_repair(cls.original, [edges[0]])

    def test_removes_one_actual_addition_without_mutating_accepted_inputs(self):
        original_cfg = copy.deepcopy(self.original["cfg"])
        repaired_cfg = copy.deepcopy(self.after["cfg"])
        edge = added_prerequisites(self.original, self.after)[0]
        variant = make_variant(self.original, self.after, edge)
        def edges(cfg):
            return {(pre, a["name"]) for a in cfg["actions"] for pre in a.get("requires", [])}
        self.assertEqual(edges(repaired_cfg) - edges(variant["cfg"]), {edge})
        self.assertFalse(edges(variant["cfg"]) - edges(repaired_cfg))
        self.assertEqual(self.original["cfg"], original_cfg)
        self.assertEqual(self.after["cfg"], repaired_cfg)
        self.assertEqual(variant["diff"][0]["Field"], "requires")
        self.assertIsNone(variant["run"])

    def test_original_prerequisite_and_unknown_edge_are_rejected(self):
        for edge in [("cap_A", "dangerous_A"), ("unknown", "bind_A")]:
            with self.assertRaises(ValueError):
                make_variant(self.original, self.after, edge)

    def test_real_variant_verdict_and_scope_are_not_a_repair_claim(self):
        edge = added_prerequisites(self.original, self.after)[0]
        variant = make_variant(self.original, self.after, edge)
        checked = make_run(variant["source"], mode="exhaustive")
        accept_variant_result(variant, checked)
        self.assertEqual(checked["result"].violation.kind, self.original["result"].violation.kind)
        rows = comparison_rows(self.after, variant)
        self.assertIn(checked["result"].violation.kind, rows[0]["Experimental variant"])
        self.assertEqual(rows[1]["Experimental variant"], "Not checked by this safety experiment")
        self.assertTrue(self.after["result"].safe_within_bound)

    def test_rejects_different_model_and_nominal_scope(self):
        variant = make_variant(self.original, self.after, added_prerequisites(self.original, self.after)[0])
        with self.assertRaises(ValueError):
            accept_variant_result(variant, self.after)
        nominal = make_run(variant["source"], mode="nominal")
        with self.assertRaises(ValueError):
            accept_variant_result(variant, nominal)
        self.assertIsNone(variant["run"])

    def test_e7b_preserves_other_repair_edges(self):
        run = make_run(read_preset("Guided repair · E7b workflow 7"))
        search = guided_repair(run["acts"], run["ttl"])
        after = recheck_repair(run, search["edges"], method="guided")
        choices = added_prerequisites(run, after)
        self.assertGreater(len(choices), 1)
        variant = make_variant(run, after, choices[0])
        variant_edges = {(pre, a["name"]) for a in variant["cfg"]["actions"] for pre in a.get("requires", [])}
        self.assertNotIn(choices[0], variant_edges)
        for edge in choices[1:]:
            self.assertIn(edge, variant_edges)
        accept_variant_result(variant, make_run(variant["source"]))
        self.assertTrue(matches_repair(variant, run, after))
        self.assertEqual(variant["run"]["model_hash"], variant["variant_model_hash"])


if __name__ == "__main__":
    unittest.main()
