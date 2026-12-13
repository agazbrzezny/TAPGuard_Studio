"""E2/E3/E7b extension checks against the original TAPGuard R7 engine."""
import json
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import parse_and_load, read_preset, verify
from experimental_extensions import (guided_repair, bsp_run, random_monitor_probability,
                                    apply_repair_cfg, critical_path, all_runs_complete_summary,
                                    table_for_bsp)
from ui_graph import graph_dot


class ExperimentalExtensionsTests(unittest.TestCase):
    def load(self, key):
        cfg, actions=parse_and_load(read_preset(key))
        return cfg,actions,int(cfg.get('approval_ttl',30))

    def test_guided_hermes_matches_one_edge_reference(self):
        cfg,actions,ttl=self.load('Hermes · shared route (unsafe)')
        r=guided_repair(actions,ttl)
        self.assertTrue(r['verified_safe_and_goal_preserving'])
        self.assertEqual(r['edges'],[['bind_B','bind_A']])
        self.assertEqual(r['explored_states_after'],7)
        self.assertFalse(r['minimality_proven'])
        new_cfg=apply_repair_cfg(cfg,r['edges'])
        _,new_actions=parse_and_load(json.dumps(new_cfg))
        self.assertTrue(verify(new_actions,ttl,len(new_actions)).safe_within_bound)

    def test_multi_edge_example_matches_supplied_e7b_experiment(self):
        cfg,actions,ttl=self.load('Guided repair · E7b workflow 7')
        self.assertEqual(len(actions),9)
        self.assertFalse(verify(actions,ttl,len(actions)).safe_within_bound)
        r=guided_repair(actions,ttl)
        self.assertTrue(r['repairable'] and r['found'])
        self.assertTrue(r['verified_safe_and_goal_preserving'])
        self.assertEqual(r['edges'],[['e2','e3'],['e3','e5'],['e6','e8']])
        self.assertEqual(r['k'],3)
        self.assertAlmostEqual(r['relative_cost'],0.8)
        after=apply_repair_cfg(cfg,r['edges'])
        _,a=parse_and_load(json.dumps(after))
        self.assertTrue(verify(a,ttl,len(a)).safe_within_bound)
        self.assertTrue(all_runs_complete_summary(a,ttl))
        self.assertIn('style="dashed"',graph_dot(cfg,extra_edges=r['edges']))

    def test_superstep_model_not_same_as_full_search(self):
        _,a,ttl=self.load('Hermes · shared route (unsafe)')
        run=bsp_run(a,ttl)
        self.assertIsNone(run['violation'])
        self.assertTrue(run['complete'])
        self.assertEqual(len(run['trace']),4)
        self.assertIn('not LangGraph execution',run['method'])
        self.assertFalse(verify(a,ttl,len(a)).safe_within_bound)

    def test_superstep_e7b_case(self):
        _,a,ttl=self.load('Guided repair · E7b workflow 7')
        run=bsp_run(a,ttl)
        self.assertEqual(run['violation'],'expired_approval')
        self.assertEqual(table_for_bsp(run)[-1]['Result'],'expired_approval')

    def test_monitor_probability_before_after_repair(self):
        cfg,a,ttl=self.load('Guided repair · E7b workflow 7')
        before=random_monitor_probability(a,ttl)
        self.assertAlmostEqual(before['abort_probability'],0.3567708333333333)
        repair=guided_repair(a,ttl)
        cfg2=apply_repair_cfg(cfg,repair['edges'])
        _,a2=parse_and_load(json.dumps(cfg2))
        after=random_monitor_probability(a2,ttl)
        self.assertEqual(after['abort_probability'],0.0)
        self.assertEqual(after['partial_after_effect_probability'],0.0)
        self.assertEqual(critical_path(a2),9)

    def test_no_repair_possible_without_safe_complete_run(self):
        cfg,a,ttl=self.load('Hermes · isolated routes (repaired)')
        r=guided_repair(a,ttl)
        self.assertTrue(r.get('found'))
        self.assertEqual(r['k'],0)
        self.assertTrue(r['verified_safe_and_goal_preserving'])


if __name__=='__main__': unittest.main()
