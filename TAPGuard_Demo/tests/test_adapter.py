import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import adapter as a


class DemoAdapterTests(unittest.TestCase):
    def load(self, name):
        cfg, acts = a.parse_and_load(a.read_preset(name))
        return cfg, acts, cfg.get('approval_ttl', 30)

    def test_hermes_counterexample_matches_reference(self):
        cfg, acts, ttl = self.load("Hermes · shared route (unsafe)")
        res = a.verify(acts, ttl, len(acts))
        self.assertFalse(res.safe_within_bound)
        self.assertEqual(res.explored_states, 13)
        self.assertEqual(res.violation.kind, 'untrusted_provenance')
        trace = a.trace_steps(res, acts, ttl)
        self.assertEqual(trace[-1]['action'], 'dangerous_A')
        self.assertEqual(trace[-1]['violation'], 'untrusted_provenance')
        self.assertEqual(a.replay_state(acts, trace, len(trace)).executed, res.violation.state.executed)

    def test_hermes_isolation_safe(self):
        cfg, acts, ttl = self.load("Hermes · isolated routes (repaired)")
        res = a.verify(acts, ttl, len(acts))
        self.assertTrue(res.safe_within_bound)
        self.assertEqual(res.explored_states, 10)

    def test_expiry_witness_timing(self):
        cfg, acts, ttl = self.load("Scheduling · approval expiry")
        res = a.verify(acts, ttl, len(acts))
        self.assertEqual(res.violation.kind, 'expired_approval')
        trace = a.trace_steps(res, acts, ttl)
        self.assertEqual(trace[-1]['time'], 33)

    def test_coalition_hermes(self):
        cfg, acts, ttl = self.load("Hermes · shared route (unsafe)")
        self.assertTrue(a.run_game(acts, ttl, ['session-B'])['forceable'])
        self.assertTrue(a.run_game(acts, ttl, ['session-A'])['forceable'])
        self.assertFalse(a.run_game(acts, ttl, [])['forceable'])
        minima = a.run_minimal_coalitions(acts, ttl)
        self.assertEqual(minima['minimal_winning_coalitions'], [['session-A'], ['session-B']])

    def test_hermes_repair_and_recheck(self):
        cfg, acts, ttl = self.load("Hermes · shared route (unsafe)")
        repairs = a.find_goal_preserving_repairs(acts, ttl)
        self.assertIn(('bind_B', 'bind_A'), repairs)
        patched = a.add_dependency(cfg, *repairs[0])
        _, patched_acts = a.parse_and_load(json.dumps(patched))
        self.assertTrue(a.verify(patched_acts, ttl, len(patched_acts)).safe_within_bound)
        self.assertEqual(cfg['actions'][2]['name'], 'bind_A')  # input not mutated

    def test_bound_does_not_claim_full_safety(self):
        cfg, acts, ttl = self.load("Hermes · shared route (unsafe)")
        res = a.verify(acts, ttl, 2)
        self.assertTrue(res.safe_within_bound)
        report = a.report_dict(res, acts, ttl, 2, False)
        self.assertFalse(report['complete_action_bound'])

    def test_invalid_inputs_rejected_by_original_loader(self):
        cfg, acts, ttl = self.load("Safe purchase")
        cfg['actions'][0]['trusted_verifier'] = True
        with self.assertRaises(ValueError):
            a.parse_and_load(json.dumps(cfg))
        with self.assertRaises(ValueError):
            a.add_dependency(cfg, 'missing', cfg['actions'][0]['name'])

    def test_dot_uses_causes_and_repair_edges(self):
        cfg, acts, ttl = self.load("Hermes · shared route (unsafe)")
        dot = a.workflow_dot(cfg, extra_edge=('bind_B','bind_A'))
        self.assertIn('digraph TAPGuard', dot)
        self.assertIn('style=dashed', dot)
        self.assertIn('"bind_B" -> "bind_A"', dot)


if __name__ == '__main__':
    unittest.main()
