"""Material 3-inspired presentation primitives for TAPGuard Studio.

Pure UI helpers: no model checking is performed here. The design is implemented
with Streamlit's own controls, a local theme and small CSS rules; it does not
load external fonts, icons, scripts or network resources.
"""
from __future__ import annotations
import html


def e(value: object) -> str:
    return html.escape(str(value), quote=True)


CSS = r"""
<style>
:root {
  --tg-bg: #F7F9F6; --tg-surface: #FFFFFF; --tg-container: #EFF3F0;
  --tg-low: #F3F6F3; --tg-high: #E4EAE6;
  --tg-ink: #191D1B; --tg-muted: #505B55; --tg-outline: #C1CBC4;
  --tg-primary: #17675D; --tg-onprimary: #FFFFFF; --tg-primary-container: #D2EAE2;
  --tg-error: #AE2E2A; --tg-error-container: #FFE4E0;
  --tg-success: #165C4A; --tg-success-container: #D7EEE4;
  --tg-warning: #805A13; --tg-warning-container: #FFF0C9;
  --tg-radius: 18px;
}
html, body, [data-testid="stAppViewContainer"], [data-testid="stHeader"] {
  background: var(--tg-bg) !important; color: var(--tg-ink) !important;
}
[data-testid="stSidebar"] {
  background: var(--tg-container) !important;
  border-right: 1px solid var(--tg-outline) !important;
}
[data-testid="stSidebar"] .block-container {padding-top:1.5rem!important;padding-left:1.05rem!important;padding-right:1.05rem!important;}
.block-container {max-width: 1580px !important; padding: 1.15rem 2.1rem 4rem !important;}
/* Keep the first controls below Streamlit's fixed browser header. */
[data-testid="stMain"] .block-container {padding-top:4rem!important;}
html, body, h1, h2, h3, p, div, span, button, input {
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Arial, sans-serif;
}
h1, h2, h3 {color:var(--tg-ink)!important;letter-spacing:-.028em;}
/* Branding and calm content hierarchy */
.tg-brand {display:flex;gap:12px;align-items:center;margin:0 0 21px;}
.tg-logo {display:grid;place-items:center;width:40px;height:40px;flex-shrink:0;border-radius:14px;background:var(--tg-primary);color:white;font-size:23px;font-weight:750;letter-spacing:-.06em;}
.tg-brandtext {font-size:17px;line-height:1.15;letter-spacing:-.045em;font-weight:800;color:var(--tg-ink);}
.tg-brandsub {font-size:11px;line-height:1.3;color:var(--tg-muted);margin-top:3px;}
.tg-section-eyebrow {font-size:11px;text-transform:uppercase;letter-spacing:.115em;color:var(--tg-primary);font-weight:760;margin:16px 0 6px;}
.tg-section-title {font-size:clamp(24px,2.2vw,32px);font-weight:760;line-height:1.17;letter-spacing:-.045em;margin:2px 0 8px;}
.tg-subtext {font-size:14px;line-height:1.55;color:var(--tg-muted);max-width:850px;}
.tg-mini-title {font-size:14px;line-height:1.3;font-weight:720;color:var(--tg-ink);margin:8px 0 10px;}
.tg-side-note {padding:12px 14px;border-radius:12px;background:var(--tg-low);color:var(--tg-muted);font-size:12px;line-height:1.5;margin:11px 0;border:1px solid var(--tg-outline);}
.tg-callout {border-radius:14px;padding:13px 16px;border:1px solid var(--tg-outline);background:var(--tg-container);color:var(--tg-ink);font-size:13px;line-height:1.6;margin:10px 0 18px;}
.tg-card {background:var(--tg-surface);border:1px solid var(--tg-outline);border-radius:var(--tg-radius);padding:18px 19px;margin-bottom:10px;box-shadow:0 1px 3px rgba(22,38,31,.035);}
.tg-step {font-size:11px;font-weight:750;text-transform:uppercase;letter-spacing:.08em;color:var(--tg-primary);display:block;margin-bottom:7px;}
.tg-feature-title {font-size:17px;line-height:1.35;font-weight:750;letter-spacing:-.025em;margin-bottom:5px;color:var(--tg-ink);}
.tg-feature-note {font-size:13px;line-height:1.52;color:var(--tg-muted);}
.tg-pair-label {font-size:11px;letter-spacing:.07em;text-transform:uppercase;color:var(--tg-muted);font-weight:750;margin-bottom:8px;}
.tg-fineprint {font-size:11px;line-height:1.55;color:var(--tg-muted);margin:14px 0;}
.tg-kicker {font-size:12px;color:var(--tg-primary);padding:10px 14px;border-radius:12px;background:var(--tg-primary-container);margin:10px 0 14px;font-weight:700;line-height:1.4;}
.tg-specimen{font-size:11px;color:var(--tg-muted);font-weight:650;letter-spacing:.05em;}
.tg-specimen strong{color:var(--tg-ink);}
/* Small application toolbar, no splash banner */
.tg-masthead {display:flex;align-items:center;justify-content:space-between;gap:18px;padding:8px 0 14px;margin:0 0 6px;border-bottom:1px solid var(--tg-outline);}
.tg-masthead .topline {font-size:11px;letter-spacing:.09em;text-transform:uppercase;color:var(--tg-primary);font-weight:700;margin-bottom:4px;}
.tg-masthead h1 {font-size:clamp(24px,2.35vw,34px);line-height:1.15;margin:0!important;font-weight:780;letter-spacing:-.045em;}
.tg-masthead p {font-size:13px;color:var(--tg-muted);margin:5px 0 0;line-height:1.5;}
.tg-masthead .reference {background:var(--tg-container);border-radius:99px;padding:8px 12px;color:var(--tg-muted);font-size:11px;white-space:nowrap;}
.tg-masthead .reference b{color:var(--tg-primary);font-weight:700;}
.tg-steps {display:flex;gap:8px;align-items:center;flex-wrap:wrap;margin:8px 0 13px;}
.tg-steps .tg-path {font-size:12px;line-height:1.4;padding:6px 11px;border-radius:999px;border:1px solid var(--tg-outline);color:var(--tg-muted);background:var(--tg-surface);font-weight:650;}
.tg-steps .tg-path.on {background:var(--tg-primary-container);color:#134D44;border-color:transparent;}
.tg-steps .tg-sep {font-size:12px;color:#7A8B82;}
.tg-status {display:flex;align-items:flex-start;gap:14px;padding:15px 18px;border:1px solid;border-radius:16px;margin:11px 0 20px;}
.tg-status .mark {display:grid;place-items:center;flex:0 0 30px;width:30px;height:30px;border-radius:99px;font-size:18px;font-weight:800;}
.tg-status .main{font-size:17px;font-weight:780;letter-spacing:-.015em;margin:0 0 4px;}
.tg-status .sub{font-size:13px;line-height:1.48;color:var(--tg-muted);}
.tg-danger{background:var(--tg-error-container);border-color:#F0B7B2;}
.tg-danger .mark{background:#F5C3BD;color:#8B211F;}
.tg-safe{background:var(--tg-success-container);border-color:#ABD9C7;}
.tg-safe .mark{background:#ADE0CB;color:#105942;}
.tg-partial{background:var(--tg-warning-container);border-color:#EBCF94;}
.tg-partial .mark{background:#F2D79D;color:#704900;}
/* Semantic timeline */
.tg-timeline{border-radius:16px;border:1px solid var(--tg-outline);background:var(--tg-surface);padding:5px 9px;}
.tg-event{display:flex;gap:12px;align-items:flex-start;padding:11px 10px;border-radius:12px;margin:4px 0;}
.tg-event.active{background:var(--tg-primary-container);}
.tg-event.critical{background:var(--tg-error-container);}
.tg-circle{display:grid;place-items:center;width:24px;min-width:24px;height:24px;border-radius:50%;background:var(--tg-container);color:var(--tg-muted);font-weight:800;font-size:11px;}
.tg-event.active .tg-circle{background:var(--tg-primary);color:white;}
.tg-event.critical .tg-circle{background:var(--tg-error);color:white;}
.tg-event-name{font-size:13px;font-weight:760;color:var(--tg-ink);}
.tg-event-desc{font-size:11px;line-height:1.55;color:var(--tg-muted);margin-top:2px;}
.tg-legend {font-size:11px;color:var(--tg-muted);padding:4px 0 12px;}
.tg-legend span {display:inline-block;width:10px;height:9px;border-radius:3px;margin:0 3px 0 10px;vertical-align:middle;background:#8F9AA0;}
.tg-legend span:first-child{margin-left:0;}.tg-legend .l-done{background:var(--tg-success)}.tg-legend .l-risk{background:var(--tg-error)}.tg-legend .l-new{background:var(--tg-primary)}
/* Compact, always-visible scope; full assumptions belong in an expander. */
.tg-scope-row{display:flex;align-items:center;flex-wrap:wrap;gap:7px;margin:9px 0 15px;color:var(--tg-muted);font-size:12px;line-height:1.45;}
.tg-scope-label{font-weight:750;color:var(--tg-ink);margin-right:2px;}
.tg-scope-item{display:inline-block;padding:4px 9px;border:1px solid var(--tg-outline);border-radius:8px;background:var(--tg-low);}
.tg-explanation{padding:16px 18px;border-left:4px solid var(--tg-primary);border-radius:12px;background:var(--tg-primary-container);margin:12px 0;}
.tg-explanation h3,.tg-explanation .tg-feature-title{font-size:18px;line-height:1.35;margin:0 0 7px;}
.tg-explanation p,.tg-explanation .tg-feature-note{font-size:15px;line-height:1.6;margin:0;color:var(--tg-ink);}
.tg-current-event,.tg-state-delta,.tg-demo-instruction{line-height:1.6;}
.tg-demo-instruction{font-size:16px;}
.tg-result-note{font-size:13px;line-height:1.5;color:var(--tg-muted);margin:8px 0;}
/* Native Streamlit elements retain keyboard interactions and accessible labels */
.stButton button,.stDownloadButton button{border-radius:999px!important;min-height:43px!important;padding:.52rem 1.15rem!important;font-size:13px!important;font-weight:750!important;box-shadow:none!important;transition:background .12s ease, border-color .12s ease!important;}
.stButton button[kind="primary"],.stDownloadButton button[kind="primary"]{background:var(--tg-primary)!important;color:white!important;border:1px solid var(--tg-primary)!important;}
.stButton button[kind="primary"]:hover,.stDownloadButton button[kind="primary"]:hover{background:#0D5149!important;border-color:#0D5149!important;}
.stButton button[kind="secondary"],.stDownloadButton button[kind="secondary"]{background:var(--tg-surface)!important;border:1px solid #A4B3AA!important;color:var(--tg-ink)!important;}
.stButton button[kind="secondary"]:hover,.stDownloadButton button[kind="secondary"]:hover{background:var(--tg-primary-container)!important;border-color:var(--tg-primary)!important;}
.stButton button:disabled,.stButton button:disabled:hover,
.stDownloadButton button:disabled,.stDownloadButton button:disabled:hover{background:var(--tg-container)!important;border-color:var(--tg-outline)!important;color:#77867D!important;cursor:not-allowed!important;opacity:.72;}
.stButton button:focus-visible,.stDownloadButton button:focus-visible{outline:3px solid #7EB9A6!important;outline-offset:2px!important;}
[data-testid="stMetric"]{background:var(--tg-surface)!important;border:1px solid var(--tg-outline)!important;border-radius:14px!important;padding:13px 15px!important;}
[data-testid="stMetricLabel"] p{font-size:11px!important;color:var(--tg-muted)!important;font-weight:650!important;}
[data-testid="stMetricValue"]{font-size:28px!important;color:var(--tg-ink)!important;letter-spacing:-.045em;font-weight:800!important;}
[data-testid="stGraphVizChart"]{background:var(--tg-surface)!important;border:1px solid var(--tg-outline);border-radius:20px;padding:15px;min-height:260px;overflow:auto;}
[data-testid="stExpander"]{border-radius:14px!important;background:var(--tg-surface)!important;border:1px solid var(--tg-outline)!important;}
[data-testid="stDataFrame"]{border:1px solid var(--tg-outline);border-radius:14px!important;overflow:hidden;}
[data-testid="stTextArea"] textarea,[data-testid="stSelectbox"]>div>div{border-radius:12px!important;}
[data-testid="stRadio"] div[role="radiogroup"]{display:flex;gap:5px;flex-wrap:wrap;background:var(--tg-container);padding:6px;border-radius:18px;width:fit-content;max-width:100%;margin:4px 0 18px;}
[data-testid="stRadio"] div[role="radiogroup"] label{border-radius:12px;padding:7px 10px;font-size:12px;font-weight:680;color:var(--tg-muted);min-height:34px;}
[data-testid="stRadio"] div[role="radiogroup"] label:has(input:checked){background:var(--tg-surface);box-shadow:0 1px 4px rgba(28,41,36,.08);color:var(--tg-primary);}
[data-testid="stRadio"] div[role="radiogroup"] label:has(input:checked) p{color:var(--tg-primary)!important;}
[data-testid="stWidgetLabel"] p{font-weight:650!important;font-size:13px!important;color:var(--tg-ink)!important;}
[data-testid="stCaptionContainer"] p{color:var(--tg-muted)!important;font-size:12px!important;line-height:1.4!important;}
[data-testid="stProgress"] [role="progressbar"]{border-radius:99px!important;}
@media(max-width:1000px){.block-container{padding:.9rem 1.1rem 3rem!important;}.tg-masthead .reference{display:none;}}
@media(max-width:680px){.tg-masthead h1{font-size:23px}.tg-steps{gap:5px}.tg-steps .tg-path{font-size:11px;padding:5px 8px}.tg-status .sub{font-size:12px}}
@media(prefers-reduced-motion:reduce){*,*:before,*:after{transition:none!important;animation:none!important;}}
</style>
"""

PRESENTATION_CSS = r"""
<style>
[data-testid="stSidebar"]{display:none!important;}
[data-testid="collapsedControl"]{display:none!important;}
[data-testid="stSidebarCollapsedControl"]{display:none!important;}
.block-container{max-width:1770px!important;padding:1.2rem 2.1rem 3rem!important;}
[data-testid="stGraphVizChart"]{min-height:365px!important;}
.tg-section-title{font-size:34px;line-height:1.2;}
.tg-mini-title{font-size:18px;}
.tg-callout{font-size:17px;line-height:1.65;padding:16px 19px;}
.tg-feature-title,.tg-explanation h3,.tg-explanation .tg-feature-title{font-size:22px;}
.tg-feature-note,.tg-explanation p,.tg-explanation .tg-feature-note,.tg-demo-instruction{font-size:18px;line-height:1.6;}
.tg-current-event,.tg-state-delta{font-size:18px;}
.tg-event-name{font-size:17px;}
.tg-event-desc{font-size:14px;}
.tg-circle{width:29px;min-width:29px;height:29px;font-size:14px;}
.tg-event{padding:13px 12px;}
.tg-status .main{font-size:22px;}
.tg-status .sub,.tg-subtext{font-size:16px;}
.tg-scope-row{font-size:14px;gap:8px;}
.tg-side-note{font-size:14px;line-height:1.55;}
.tg-legend,.tg-step,.tg-pair-label{font-size:13px;}
.tg-fineprint{font-size:12px;max-width:1000px;}
.stButton button,.stDownloadButton button{min-height:47px!important;font-size:16px!important;}
[data-testid="stMetricLabel"] p{font-size:14px!important;}
[data-testid="stMetricValue"]{font-size:32px!important;}
[data-testid="stCaptionContainer"] p{font-size:13px!important;}
@media(max-width:800px){.block-container{padding:1rem!important;}.tg-section-title{font-size:27px;}.tg-callout,.tg-demo-instruction{font-size:16px;}}
</style>
"""


def scope_html(label: str, *items: object) -> str:
    """Render compact, escaped labels for the scope of one analysis result."""
    badges = ''.join(f'<span class="tg-scope-item">{e(item)}</span>'
                     for item in items if item is not None and str(item).strip())
    return ('<div class="tg-scope-row" role="note" aria-label="Analysis scope">'
            f'<span class="tg-scope-label">{e(label)}</span>{badges}</div>')


def journey_html(active: str) -> str:
    current = {'Workbench': 0, 'Schedule lab': 1, 'Witness': 2,
               'Adversaries': 2, 'Repair': 3, 'Evidence': 4}.get(active, 0)
    steps = ['Model & check', 'Execution', 'Explain', 'Repair', 'Export']
    spans = []
    for idx, step in enumerate(steps):
        if idx:
            spans.append('<span class="tg-sep" aria-hidden="true">›</span>')
        spans.append(f'<span class="tg-path {"on" if idx == current else ""}">{idx+1}. {e(step)}</span>')
    return '<nav class="tg-steps" aria-label="Verification stages">' + ''.join(spans) + '</nav>'


def verdict_html(result, *, full: bool, nominal: bool) -> str:
    if result.violation is not None:
        v = result.violation
        return (f'<div class="tg-status tg-danger" role="status"><div class="mark">!</div><div>'
                f'<div class="main">Violation located · {e(v.kind.replace("_", " "))}</div>'
                f'<div class="sub">{e(v.message)}. Counterexample generated by TAPGuard; '
                'the result concerns the checked formal model.</div></div></div>')
    if full and not nominal:
        return ('<div class="tg-status tg-safe" role="status"><div class="mark">✓</div><div>'
                '<div class="main">No reachable violation</div><div class="sub">'
                'Exhaustive action-bound exploration of this finite TAPGuard model. '
                'Unmodelled behaviour is outside this claim.</div></div></div>')
    return ('<div class="tg-status tg-partial" role="status"><div class="mark">·</div><div>'
            '<div class="main">Limited check — no violation observed</div><div class="sub">'
            'A shorter bound or single listed execution was checked. This does not '
            'establish complete model safety.</div></div></div>')
