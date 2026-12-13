"""Presentation tests that do not require Streamlit or a browser."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from adapter import read_preset, parse_and_load, trace_steps, verify
from ui_graph import graph_dot
from ui_style import e, verdict_html, CSS


class VisualLayerTests(unittest.TestCase):
    def test_no_remote_dependencies_in_css(self):
        self.assertNotIn('https://', CSS)
        self.assertNotIn('@import', CSS)

    def test_safe_status_claim_is_bound_qualified(self):
        cfg, actions = parse_and_load(read_preset('Safe purchase'))
        result = verify(actions, int(cfg.get('approval_ttl', 30)), len(actions))
        self.assertIsNone(result.violation)
        html = verdict_html(result, full=True, nominal=False)
        self.assertIn('Exhaustive action-bound', html)
        self.assertIn('Unmodelled', html)

    def test_nominal_is_explicitly_limited(self):
        r = SimpleNamespace(violation=None)
        self.assertIn('Limited check', verdict_html(r, full=True, nominal=True))
        self.assertIn('Limited check', verdict_html(r, full=False, nominal=False))

    def test_unsafe_hermes_renders_engine_trace_and_focused_step(self):
        cfg, actions = parse_and_load(read_preset('Hermes · shared route (unsafe)'))
        result = verify(actions, int(cfg.get('approval_ttl', 30)), len(actions))
        trace = trace_steps(result, actions, int(cfg.get('approval_ttl', 30)))
        graph = graph_dot(cfg, trace, focus=len(trace))
        self.assertIn('"dangerous_A"', graph)
        self.assertIn('#AE2E2A', graph)
        self.assertIn('Violation located', verdict_html(result, full=True, nominal=False))

    def test_repairs_render_dashed_dependency(self):
        cfg, _ = parse_and_load(read_preset('Hermes · shared route (unsafe)'))
        graph = graph_dot(cfg, extra_edge=('bind_B', 'bind_A'))
        self.assertIn('"bind_B"->"bind_A"', graph)
        self.assertIn('style="dashed"', graph)

    def test_untrusted_html_text_is_escaped(self):
        self.assertEqual(e('<svg onload="bad()">'), '&lt;svg onload=&quot;bad()&quot;&gt;')
        cfg = {'actions': [{'name':'<svg>', 'actor':'bad"actor', 'kind':'observe'}]}
        graph = graph_dot(cfg)
        self.assertIn('\\"actor', graph)


if __name__ == '__main__':
    unittest.main()
