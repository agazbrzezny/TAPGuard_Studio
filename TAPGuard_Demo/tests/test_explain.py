"""Semantic explanation tests against real TAPGuard witness states."""
import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from adapter import parse_and_load, read_preset, trace_steps, verify
from explain import witness_explanation


class WitnessExplanationTests(unittest.TestCase):
    def witness(self, preset):
        cfg, actions = parse_and_load(read_preset(preset))
        ttl = int(cfg.get("approval_ttl", 30))
        result = verify(actions, ttl, len(actions))
        return cfg, actions, ttl, trace_steps(result, actions, ttl)

    def test_initial_state_has_no_effect_or_violation(self):
        _, actions, ttl, trace = self.witness("Hermes · shared route (unsafe)")
        explanation = witness_explanation(actions, trace, 0, ttl)
        self.assertIsNone(explanation["violation"])
        self.assertIsNone(explanation["current_action"])
        self.assertEqual(explanation["changes"], [])
        self.assertEqual(explanation["details"]["observed_data"], [])

    def test_hermes_overwrite_uses_action_steps_when_all_times_are_zero(self):
        _, actions, ttl, trace = self.witness("Hermes · shared route (unsafe)")
        self.assertTrue(all(row["time"] == 0 for row in trace))
        index = next(i for i, row in enumerate(trace, 1) if row["action"] == "bind_B")
        explanation = witness_explanation(actions, trace, index, ttl)
        rows = {row["Field"]: row for row in explanation["changes"]}
        self.assertEqual(rows["Data: approval_route_A"]["Before"], "session-A")
        self.assertEqual(rows["Data: approval_route_A"]["After"], "session-B")
        self.assertEqual(rows["Provenance: approval_route_A"]["Before"], "Trusted")
        self.assertEqual(rows["Provenance: approval_route_A"]["After"], "Untrusted")
        self.assertIsNone(explanation["violation"])

    def test_critical_effect_exposes_the_actual_value_and_source_it_reads(self):
        _, actions, ttl, trace = self.witness("Hermes · shared route (unsafe)")
        explanation = witness_explanation(actions, trace, len(trace), ttl)
        self.assertEqual(explanation["violation"], "untrusted_provenance")
        datum = explanation["details"]["data_used_by_effect"][0]
        self.assertEqual(datum["key"], "approval_route_A")
        self.assertEqual(datum["value"], "session-B")
        self.assertEqual(datum["provenance"], "untrusted")
        self.assertLess(datum["created_step"], datum["effect_step"])
        self.assertIn(datum["source"], explanation["summary"])
        self.assertIn("session-B", explanation["summary"])

    def test_explanation_is_not_hard_coded_to_hermes_names_or_values(self):
        cfg, _, ttl, _ = self.witness("Hermes · shared route (unsafe)")
        for action in cfg["actions"]:
            if "key" in action:
                action["key"] = "destination"
                action["value"] = "trusted-room" if action["trusted"] else "other-room"
                action["source"] = "test source"
            if "uses_data" in action:
                action["uses_data"] = ["destination"]
        _, actions = parse_and_load(json.dumps(cfg))
        result = verify(actions, ttl, len(actions))
        trace = trace_steps(result, actions, ttl)
        explanation = witness_explanation(actions, trace, len(trace), ttl)
        self.assertIn("destination", explanation["summary"])
        self.assertIn("other-room", explanation["summary"])
        self.assertNotIn("approval_route_A", json.dumps(explanation))

    def test_expired_approval_age_is_computed_at_the_commit(self):
        _, actions, ttl, trace = self.witness("Scheduling · approval expiry")
        explanation = witness_explanation(actions, trace, len(trace), ttl)
        self.assertEqual(explanation["violation"], "expired_approval")
        approval = explanation["details"]["approval"]
        self.assertEqual(explanation["details"]["effect_time"], 33)
        self.assertEqual(approval["approval_time"], 1)
        self.assertEqual(approval["age_at_effect"], 32)
        self.assertEqual(approval["ttl"], 30)
        self.assertIn("32", explanation["summary"])
        self.assertIn("30", explanation["summary"])

    def test_capability_expiry_does_not_claim_an_effect_at_the_wait_step(self):
        _, actions, ttl, trace = self.witness("Capability · expired")
        wait = witness_explanation(actions, trace, 2, ttl)
        self.assertIsNone(wait["violation"])
        rows = {row["Field"]: row for row in wait["changes"]}
        self.assertEqual(rows["Capability valid at model time: c0"]["After"], "No")
        final = witness_explanation(actions, trace, len(trace), ttl)
        self.assertEqual(final["violation"], "expired_capability")
        self.assertFalse(final["details"]["capability"]["valid_at_effect"])
        self.assertEqual(final["details"]["capability"]["expires_at"], 5)

    def test_scope_escalation_preserves_engine_policy_message(self):
        _, actions, ttl, trace = self.witness("Delegation · scope escalation")
        explanation = witness_explanation(actions, trace, len(trace), ttl)
        self.assertEqual(explanation["violation"], "scope_escalation")
        self.assertEqual(explanation["summary"], explanation["details"]["policy_message"])
        self.assertEqual(explanation["details"]["delegation"]["parent_scope"], ["read"])
        self.assertEqual(explanation["details"]["delegation"]["child_scope"], ["read", "write"])

    def test_invalid_replay_indices_are_rejected(self):
        _, actions, ttl, trace = self.witness("Hermes · shared route (unsafe)")
        for index in (-1, len(trace) + 1, True):
            with self.assertRaises(ValueError):
                witness_explanation(actions, trace, index, ttl)


if __name__ == "__main__":
    unittest.main()
