"""Export PDF of a saved trade-recs run.

The PDF is read back with pypdfium2 where it is installed, so these pin what a
reader actually gets: the call, every ticket with the app's own arithmetic in
A$, the scenarios, working source links, the research appendix -- and model
text that happens to look like markup printed as text, not swallowed. Without
pypdfium2 they check only that a PDF comes out."""

from __future__ import annotations

import json
from datetime import date, datetime

import pytest

from core import trade_recs as tr
from export import recs_pdf
from ui import theme

try:
    import pypdfium2 as pdfium
except ImportError:                                     # tests-only dependency
    pdfium = None

AS_OF = date(2026, 10, 11)
RBA = "https://www.rba.gov.au/speeches/2026/sp-gov-2026-10-08.html?a=1&b=2"
BLOG = "https://www.investinglive.com/central-banks/x"


def _rec(horizon, **over):
    base = {
        "horizon": horizon, "title": f"The {horizon} trade",
        "expression": "Receive IBX6", "instrument": "ASX 30-day interbank cash rate futures, Nov 2026",
        "direction": "receive", "entry": "3.765% (IBX6 96.235)", "target": "3.690%",
        "stop": "3.800%", "entry_bp": 16.5, "target_bp": 9.0, "stop_bp": 20.0,
        "conviction": 3, "sizing": "half normal risk", "exit_by": "2026-11-03",
        "catalyst": "Nov RBA", "thesis": f"Thesis for {horizon}: Q&A <live> says <b>x</b>.",
        "fundamental": [{"point": f"Bullock: no need to rush ({horizon}).", "source": RBA}],
        "quantitative": [{"figure": "19% vs 12%", "reading": f"November priced rich ({horizon})",
                          "source": "app:Pricing"}],
        "risks": [{"risk": f"A hot monthly CPI ({horizon}).", "source": BLOG}],
        "wrong_if": f"Trimmed mean 0.4% or more ({horizon}).",
        "fair_value": "+10bp: one hike by February", "fair_bp": 10.0,
        "scenarios": [{"outcome": "Hold, February kept", "prob": 0.55, "pnl_bp": 5.1},
                      {"outcome": "Hold after soft CPI", "prob": 0.33, "pnl_bp": 8.7},
                      {"outcome": "Hike in November", "prob": 0.12, "pnl_bp": -11.0}],
        "carry_bp": 0.2, "lots": 12, "bp_value_aud": 24.66,
    }
    base.update(over)
    return base


def _run(**over) -> dict:
    spans = tr.horizons(AS_OF, date(2026, 10, 28), "Monthly CPI", date(2026, 11, 3),
                        "Nov 2-3, 2026")
    answer = json.dumps({
        "regime": "Hawkish hold: February priced", "desk_view": "Near meetings are priced.",
        "portfolio": "One view plus one hedge.",
        "recommendations": [_rec("event", direction="pay", conviction=1),
                            _rec("meeting"), _rec("medium", direction="flattener", lots=40)],
        "sources": [{"title": "Bullock, 8 Oct", "url": RBA, "published": "2026-10-08"},
                    {"title": "InvestingLive", "url": BLOG, "published": ""}]})
    recs = tr.parse(answer, AS_OF, spans)
    research = tr.digest([
        tr.parse_research("rba", json.dumps({"findings": [{
            "point": "Bullock: the Board 'is not in a hurry' to move again.",
            "url": RBA, "published": "2026-10-08", "publisher": "Reserve Bank of Australia"}],
            "gaps": ["No Board member remarks dated 9-11 Oct."]}), AS_OF),
        tr.parse_research("street", "", AS_OF, error="The research agent did not finish."),
    ])
    run = {"stamp": "2026-10-11T23:17:38", "as_of": AS_OF.isoformat(), "meeting": "2026-11-03",
           "backend": "claude", "model": "claude-opus-5-5", "effort": "max",
           "prompt_version": 6, "seconds": 1182, "cost_usd": 5.57, "wrapped": False,
           "limits": {"daily_limit": 50000.0, "max_drawdown": 250000.0},
           "spans": [{"key": h.key, "label": h.label, "ends": h.ends.isoformat(),
                      "anchor": h.anchor} for h in spans],
           "recs": tr.to_dict(recs), "research": research, "research_at": "23:01",
           "research_beats": [{"beat": "rba", "findings": 1, "error": None},
                              {"beat": "street", "findings": 0, "error": "did not finish"}]}
    run.update(over)
    return run


def text_of(pdf: bytes) -> str:
    if pdfium is None:
        pytest.skip("pypdfium2 is not installed: only the PDF header is checked")
    doc = pdfium.PdfDocument(pdf)
    return " ".join(" ".join(doc[i].get_textpage().get_text_range().split())
                    for i in range(len(doc)))


def build(run: dict) -> bytes:
    return recs_pdf.recs_pdf(run, palette=theme.LIGHT, now=datetime(2026, 10, 11, 23, 30))


def test_a_pdf_comes_out_offline():
    pdf = build(_run())
    assert pdf.startswith(b"%PDF-") and len(pdf) > 5000


def test_the_pdf_carries_the_call_every_ticket_and_the_apps_arithmetic():
    pdf = build(_run())
    text = text_of(pdf)
    for want in ("AUSTRALIAN RATES STRATEGY", "Trade recs", "claude-opus-5-5", "max effort",
                 "19m 42s", "US$5.57 billed",
                 "Hawkish hold: February priced", "Near meetings are priced.",
                 "One view plus one hedge.",
                 "The event trade", "The meeting trade", "The medium trade",
                 "PAY", "RECEIVE", "FLATTENER", "Receive IBX6", "3.765% (IBX6 96.235)",
                 "THE THREE TRADES", "16.5 → 9", "stop 20",
                 "+10bp: one hike by February", "edge +6.5bp",
                 "bp to target", "bp EV", "EV per bp risked", "at the stop", "A$",
                 "conviction 3/5", "half normal risk",
                 "Bullock: no need to rush (meeting).", "19% vs 12%",
                 "November priced rich (meeting)", "A hot monthly CPI (medium).",
                 "Trimmed mean 0.4% or more (event).",
                 "Hold, February kept", "55%", "+5.1bp", "Hike in November", "-11.0bp",
                 "Expected value incl. carry",
                 "Q&A <live> says <b>x</b>.",             # escaped, not eaten as markup
                 "not advice"):
        assert want in text, want
    # 12 lots x A$24.66 x 3.5bp to the stop, against the A$50,000 daily limit.
    assert "A$1,036 at the stop (12 lots, 2% of the daily limit)" in text
    assert RBA.replace("&", "&amp;").encode() in pdf or RBA.encode() in pdf   # live links


def test_the_horizons_sources_and_footer_are_there():
    text = text_of(build(_run()))
    for want in ("Wed 28 Oct", "Tue 03 Nov", "Next tier-1 print", "To the next RBA",
                 "Two to three months", "Sources", "2 on the web", "1 primary", "1 unranked",
                 "Bullock, 8 Oct", "08 Oct 2026", "undated", "page 1 of"):
        assert want in text, want


def test_the_appendix_is_the_research_the_strategist_read():
    text = text_of(build(_run()))
    for want in ("Appendix", "Web research", "gathered at 23:01", "RBA communications",
                 "Bullock: the Board 'is not in a hurry' to move again.",
                 "2026-10-08", "Reserve Bank of Australia",
                 "Not found: No Board member remarks dated 9-11 Oct.",
                 "Sell-side calls and positioning", "did not finish"):
        assert want in text, want
    assert "Morning briefs" not in text                   # this app reads no inbox


def test_an_older_run_without_research_or_v3_fields_still_exports():
    old = _run(research=None, research_at=None, research_beats=None, cost_usd=None,
               seconds=None, limits=None)
    for x in old["recs"]["recs"]:
        for k in ("fair_value", "fair_bp", "scenarios", "carry_bp", "lots", "bp_value_aud"):
            x.pop(k)
    pdf = build(old)
    assert pdf.startswith(b"%PDF-")
    text = text_of(pdf)
    assert "The meeting trade" in text and "Appendix" not in text


def test_a_v6_run_prints_the_driver_the_trade_passed_over_the_skew_and_the_gap():
    v6 = _run()
    for x, driver in zip(v6["recs"]["recs"], ("event", "fundamental", "fundamental")):
        x.update(driver=driver, alternative=f"Pay Feb outright ({x['horizon']}): less skew.")
    v6["recs"]["recs"][0]["scenarios"][2]["pnl_bp"] = -30.0        # a print gaps the stop
    text = text_of(build(v6))
    for want in ("Next tier-1 print · Event-driven", "To the next RBA · Fundamental",
                 "PASSED OVER", "Pay Feb outright (meeting): less skew.",
                 ": 1 payoff skew", "in the worst scenario (gaps the stop)"):
        assert want in text, want


def test_a_stale_run_says_so_and_the_filename_names_the_run():
    stale = recs_pdf.recs_pdf(_run(), palette=theme.LIGHT, now=datetime(2026, 10, 14, 9, 0))
    assert stale.startswith(b"%PDF-")
    assert recs_pdf.filename(_run()) == "trade-recs_2026-10-11_run-20261011T2317.pdf"
    assert "prices have moved since" in text_of(stale)
