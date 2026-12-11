"""PDF export of a saved trade-recs run -- the call, the three tickets as the
tab draws them, the sources, and the web research the strategist read.

Everything the tickets compute (edge, EV, the loss at the stop, the warnings)
comes from `core.trade_recs`, the same functions the tab uses, so a printed
ticket can never disagree with the screen.

The US export on the Australian desk: A$ on every ticket (`tr.ticket_stats`),
RBA wording, and no appendix of morning briefs (this app does not read the
inbox). It needs no network: Arial from the Windows fonts folder, Helvetica
where that is missing."""

from __future__ import annotations

import io
import re
from datetime import date, datetime
from urllib.parse import urlparse

from reportlab.graphics.shapes import Drawing, Line, Rect, String
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.pdfbase.pdfmetrics import stringWidth
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (CondPageBreak, HRFlowable, PageBreak, Paragraph,
                                SimpleDocTemplate, Spacer, Table, TableStyle)

from core import trade_recs as tr
from export.pdf_text import font, href, x

MARGIN = 16 * mm
WIDTH = A4[0] - 2 * MARGIN
#: The ticket's coloured rule and the gap after it.
RULE_W, PAD = 2.6, 10
INNER = WIDTH - PAD
STALE_HOURS = 24
DISCLAIMER = "Model-generated trade ideas for the desk to test, not advice."

SIDE = {"receive": "Receive", "pay": "Pay", "steepener": "Steepener",
         "flattener": "Flattener", "other": "Trade"}
_GRADE = {"primary": "primary", "press": "press", "other": "unranked", "desk": "desk"}
_FINDING = re.compile(r"^- (?P<when>\S+) · (?P<grade>\S+) · (?P<pub>.+?) — (?P<point>.+) — "
                      r"(?P<url>https?://\S+)$")


# ------------------------------------------------------------------- styles

def _styles(P) -> dict[str, ParagraphStyle]:
    ink, ink2, muted = (colors.HexColor(c) for c in (P.ink, P.ink_secondary, P.muted))
    base = ParagraphStyle("base", fontName=font("RbaSans"), fontSize=9, leading=12.6,
                          textColor=ink)
    bold = font("RbaSans-Bold")
    return {
        "eyebrow": ParagraphStyle("eyebrow", base, fontName=bold, fontSize=7, leading=9,
                                  textColor=colors.HexColor(P.select)),
        "title": ParagraphStyle("title", base, fontName=bold, fontSize=21, leading=25,
                                spaceAfter=3),
        "dek": ParagraphStyle("dek", base, fontSize=10, leading=13.5, textColor=ink2,
                              spaceAfter=4),
        "meta": ParagraphStyle("meta", base, fontSize=8, leading=10.5, textColor=muted),
        "stale": ParagraphStyle("stale", base, fontName=bold, fontSize=8, leading=10.5,
                                textColor=colors.HexColor(P.warning), spaceBefore=2),
        "label": ParagraphStyle("label", base, fontName=bold, fontSize=6.6, leading=8.5,
                                textColor=muted, spaceAfter=2),
        "regime": ParagraphStyle("regime", base, fontName=bold, fontSize=15, leading=19,
                                 spaceAfter=4),
        "lead": ParagraphStyle("lead", base, fontSize=9.8, leading=14, textColor=ink2),
        "body": base,
        "small": ParagraphStyle("small", base, fontSize=8, leading=10.6, textColor=ink2),
        "note": ParagraphStyle("note", base, fontSize=7.6, leading=10, textColor=muted),
        "kicker": ParagraphStyle("kicker", base, fontSize=7.4, leading=9.5, textColor=muted,
                                 spaceAfter=3),
        "ticket": ParagraphStyle("ticket", base, fontName=bold, fontSize=13, leading=16.5,
                                 spaceAfter=4),
        "expr": ParagraphStyle("expr", base, fontSize=8.8, leading=12, textColor=ink2),
        "level": ParagraphStyle("level", base, fontName=bold, fontSize=9, leading=11.5),
        "stat": ParagraphStyle("stat", base, fontSize=7.8, leading=10.5, textColor=ink2),
        "thesis": ParagraphStyle("thesis", base, fontSize=9.6, leading=13.6),
        "bullet": ParagraphStyle("bullet", base, fontSize=8.4, leading=11.4, leftIndent=8,
                                 bulletIndent=0, spaceAfter=3, textColor=ink),
        "cell": ParagraphStyle("cell", base, fontSize=8.2, leading=10.8),
        "cellr": ParagraphStyle("cellr", base, fontSize=8.2, leading=10.8, alignment=2),
        "warn": ParagraphStyle("warn", base, fontSize=8, leading=10.5,
                               textColor=colors.HexColor(P.critical), spaceBefore=2),
        "h2": ParagraphStyle("h2", base, fontName=bold, fontSize=13, leading=16, spaceAfter=3),
        "h3": ParagraphStyle("h3", base, fontName=bold, fontSize=9.6, leading=12,
                             spaceBefore=8, spaceAfter=3),
    }


def direction_colour(direction: str, P) -> str:
    return {"receive": P.positive, "pay": P.negative}.get(direction, P.ink_secondary)


def _label(text: str, S) -> Paragraph:
    return Paragraph(x(text.upper()), S["label"])


def _host(url: str) -> str:
    return urlparse(url).netloc.lower().removeprefix("www.") or "source"


def _src(p: tr.Point, P) -> str:
    """A reason's sources as small tags: each linked when a URL, amber when
    the source cannot stand alone -- the tab's own convention."""
    return "".join(_cite(c, P) for c in p.cites)


def _cite(p: tr.Point, P) -> str:
    tag = x(p.source_tag)
    if not tag:
        return ""
    colour = P.warning if p.grade == "other" else P.muted
    if p.link:
        return (f' <a href="{href(p.link)}" color="{colour}"><font size="6.8">{tag}</font>'
                f'</a>')
    return f' <font size="6.8" color="{colour}">{tag}</font>'


def _secs(seconds: float) -> str:
    s = max(0, int(seconds))
    return f"{s // 60}m {s % 60:02d}s" if s >= 60 else f"{s}s"


def _stamp(run: dict) -> datetime | None:
    try:
        return datetime.fromisoformat(run["stamp"])
    except (KeyError, TypeError, ValueError):
        return None


def _as_of(run: dict, recs: tr.Recs) -> date:
    if recs.as_of != date.min:
        return recs.as_of
    try:
        return date.fromisoformat(run["as_of"])
    except (KeyError, TypeError, ValueError):
        return date.min


def filename(run: dict) -> str:
    made = _stamp(run)
    tail = made.strftime("%Y%m%dT%H%M") if made else "saved"
    return f"trade-recs_{run.get('as_of') or 'undated'}_run-{tail}.pdf"


# ---------------------------------------------------------------- drawings

def _stagger(items: list[tuple[float, str, str, float]], left: float,
             right: float) -> list[tuple[float, str, str, int]]:
    """Labels on a line as (x, text, anchor, row): each takes the lowest row
    where it clears every label already there, so pins a few days apart
    still read."""
    rows: list[list[tuple[float, float]]] = []
    out = []
    for cx, text, fnt, size in sorted(items):
        w = stringWidth(text, fnt, size)
        anchor = ("start" if cx - w / 2 < left else "end" if cx + w / 2 > right
                  else "middle")
        x0 = cx if anchor == "start" else cx - w if anchor == "end" else cx - w / 2
        span = (x0 - 3, x0 + w + 3)
        row = next((i for i, taken in enumerate(rows)
                    if all(span[1] <= a or span[0] >= b for a, b in taken)), len(rows))
        if row == len(rows):
            rows.append([])
        rows[row].append(span)
        out.append((cx, text, anchor, row))
    return out


def _timeline(spans: list[tr.Horizon], recs: tr.Recs, start: date, P) -> Drawing:
    """Today to the last exit on one hairline, each horizon pinned at its real
    exit date -- the tab's ruler, printed. Dates sit above the line, names
    below, each stepping down a row when it would touch its neighbour."""
    left, right = 4.0, WIDTH - 4.0
    end = max(s.ends for s in spans)
    total = max((end - start).days, 1)
    bold, regular = font("RbaSans-Bold"), font("RbaSans")
    pins = [(left + (right - left) * min(max((s.ends - start).days / total, 0.0), 1.0), s)
            for s in spans]
    above = _stagger([(cx, f"{s.ends:%a %d %b}", bold, 7.6) for cx, s in pins], left, right)
    below = _stagger([(left, f"as of {start:%d %b}", regular, 6.8)]
                     + [(cx, s.label, regular, 7.0) for cx, s in pins], left, right)
    n_up = 1 + max((r for *_, r in above), default=0)
    n_down = 1 + max((r for *_, r in below), default=0)
    y = 6 + n_down * 9.5
    d = Drawing(WIDTH, y + 6 + n_up * 9.5)
    ink, ink2, muted = (colors.HexColor(c) for c in (P.ink, P.ink_secondary, P.muted))
    d.add(Line(left, y, right, y, strokeColor=colors.HexColor(P.baseline), strokeWidth=0.8))
    d.add(Line(left, y - 3, left, y + 3, strokeColor=muted, strokeWidth=0.8))
    for cx, s in pins:
        rec = recs.for_horizon(s.key)
        tone = colors.HexColor(direction_colour(rec.direction, P) if rec else P.muted)
        d.add(Rect(cx - 3.2, y - 3.2, 6.4, 6.4, fillColor=tone if rec else None,
                   strokeColor=None if rec else tone))
    for cx, text, anchor, row in above:
        d.add(String(cx, y + 6 + row * 9.5, text, textAnchor=anchor, fontName=bold,
                     fontSize=7.6, fillColor=ink))
    for cx, text, anchor, row in below:
        is_start = text.startswith("as of")
        d.add(String(cx, y - 11 - row * 9.5, text, textAnchor=anchor, fontName=regular,
                     fontSize=6.8 if is_start else 7.0, fillColor=muted if is_start else ink2))
    return d


def _levels(rec: tr.Rec, P) -> Drawing | None:
    """Stop, entry and target on one scale, so reward and risk read as
    distances before they read as numbers."""
    e, t, s = rec.entry_bp, rec.target_bp, rec.stop_bp
    if e is None or t is None or s is None or not rec.levels_coherent:
        return None
    w, h = INNER, 13 * mm
    d = Drawing(w, h)
    pad, y = 24.0, 5.5 * mm
    lo, hi = min(e, t, s), max(e, t, s)
    span = (hi - lo) or 1.0

    def at(v: float) -> float:
        return pad + (w - 2 * pad) * (v - lo) / span

    tone = colors.HexColor(direction_colour(rec.direction, P))
    d.add(Line(pad, y, w - pad, y, strokeColor=colors.HexColor(P.grid), strokeWidth=1))
    d.add(Rect(min(at(e), at(s)), y - 2, abs(at(s) - at(e)), 4,
               fillColor=colors.HexColor(P.muted), fillOpacity=0.4, strokeColor=None))
    d.add(Rect(min(at(e), at(t)), y - 2, abs(at(t) - at(e)), 4, fillColor=tone,
               fillOpacity=0.85, strokeColor=None))
    for v, name in ((s, "stop"), (e, "entry"), (t, "target")):
        cx = at(v)
        d.add(Line(cx, y - 4, cx, y + 4, strokeColor=colors.HexColor(P.ink), strokeWidth=0.8))
        d.add(String(cx, y + 6.5, f"{v:g}", textAnchor="middle", fontName=font("RbaSans-Bold"),
                     fontSize=7.6, fillColor=colors.HexColor(P.ink)))
        d.add(String(cx, y - 11, name, textAnchor="middle", fontName=font("RbaSans"),
                     fontSize=6.6, fillColor=colors.HexColor(P.muted)))
    return d


def _meter(conviction: int, P) -> Drawing:
    d = Drawing(5 * 6.5, 10)
    for i in range(5):
        d.add(Rect(i * 6.5, 0.5, 4.2, 9, strokeColor=None,
                   fillColor=colors.HexColor(P.select if i < conviction else P.grid)))
    return d


# ------------------------------------------------------------------ pieces

def _grid(cells: list, widths: list[float], pad: float = 8, top: float = 0) -> Table:
    t = Table([cells], colWidths=widths, hAlign="LEFT")
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), pad),
                           ("TOPPADDING", (0, 0), (-1, -1), top),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
    return t


def _header(rec: tr.Rec, span: tr.Horizon | None, P, S) -> list:
    """The ticket's head: repeated at the top of a page the ticket runs onto."""
    when = (f"exit {span.ends:%a %d %b}" if span else
            f"exit {rec.exit_by:%a %d %b}" if rec.exit_by else "")
    anchor = span.anchor if span else rec.catalyst
    side = SIDE.get(rec.direction, "Trade")
    kicker = " · ".join(x(b) for b in (rec.horizon_label, rec.driver_label, when, anchor) if b)
    return [Paragraph(f'<font color="{direction_colour(rec.direction, P)}"><b>{x(side.upper())}</b></font>'
                      f'&nbsp;&nbsp;{kicker}', S["kicker"]),
            Paragraph(x(rec.title), S["ticket"])]


def _levels_block(rec: tr.Rec, daily_limit: float | None, P, S) -> list:
    third = INNER / 3
    out: list = [Paragraph(x(rec.expression), S["expr"]), Spacer(0, 6),
                 _grid([[_label(k, S), Paragraph(x(v) or "—", S["level"])]
                        for k, v in (("Entry", rec.entry), ("Target", rec.target),
                                     ("Stop", rec.stop))], [third] * 3)]
    bar = _levels(rec, P)
    if bar is not None:
        out += [Spacer(0, 3), bar]
    if rec.fair_value or rec.fair_bp is not None:
        edge = rec.edge_bp
        tone = P.ink if edge is None else P.positive if edge > 0 else P.negative
        fair = x(rec.fair_value) or f"{rec.fair_bp:g}"
        out.append(Paragraph(
            f'<font color="{P.muted}" size="6.6"><b>FAIR VALUE</b></font>&nbsp;&nbsp;{fair}'
            + (f'&nbsp;&nbsp;<font color="{tone}"><b>edge {edge:+.1f}bp</b></font>'
               if edge is not None else ""), S["small"]))
    stats = tr.ticket_stats(rec, daily_limit)
    if stats:
        cols = 4
        rows = [stats[i:i + cols] for i in range(0, len(stats), cols)]
        cells = [[Paragraph(f'<font name="{font("RbaSans-Bold")}" size="10" '
                            f'color="{P.ink}">{x(f)}</font>{x(lbl)}', S["stat"])
                  for f, lbl in row] + [""] * (cols - len(row)) for row in rows]
        grid = Table(cells, colWidths=[INNER / cols] * cols, hAlign="LEFT")
        grid.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                                  ("LEFTPADDING", (0, 0), (-1, -1), 0),
                                  ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                                  ("TOPPADDING", (0, 0), (-1, -1), 1),
                                  ("BOTTOMPADDING", (0, 0), (-1, -1), 2)]))
        out += [Spacer(0, 5), grid]
    out += [Spacer(0, 4),
            _grid([_meter(rec.conviction, P),
                   Paragraph(f"<b>conviction {rec.conviction}/5</b>"
                             + (f" · {x(rec.sizing)}" if rec.sizing else ""), S["small"])],
                  [36, INNER - 36], pad=0, top=0)]
    out += [Paragraph(x(w), S["warn"]) for w in tr.ticket_warnings(rec, daily_limit)]
    return out


def _cases(rec: tr.Rec, P, S) -> Table:
    half = INNER / 2
    fund = [_label("Fundamental case", S)] + [
        Paragraph(f"{x(p.text)}{_src(p, P)}", S["bullet"], bulletText="•")
        for p in rec.fundamental]
    quant = [_label("Quantitative case", S)] + [
        Paragraph(f'<b>{x(p.figure)}</b>&nbsp;&nbsp;{x(p.text)}{_src(p, P)}', S["bullet"],
                  bulletText="•")
        for p in rec.quantitative]
    return _grid([fund, quant], [half, half], pad=12)


def _scenarios(rec: tr.Rec, P, S) -> list:
    if not rec.scenarios:
        return []
    rows = [[Paragraph("<b>Outcome</b>", S["cell"]), Paragraph("<b>Odds</b>", S["cellr"]),
             Paragraph("<b>P&amp;L</b>", S["cellr"])]]
    for s in rec.scenarios:
        tone = P.positive if s.pnl_bp > 0 else P.negative if s.pnl_bp < 0 else P.ink
        rows.append([Paragraph(x(s.outcome), S["cell"]),
                     Paragraph(f"{s.prob:.0%}", S["cellr"]),
                     Paragraph(f'<font color="{tone}">{s.pnl_bp:+.1f}bp</font>', S["cellr"])])
    ev = rec.ev_bp
    if ev is not None:
        rows.append([Paragraph(f"<b>Expected value{' incl. carry' if rec.carry_bp else ''}</b>",
                               S["cell"]),
                     Paragraph(f"<b>{rec.prob_total:.0%}</b>", S["cellr"]),
                     Paragraph(f"<b>{ev:+.1f}bp</b>", S["cellr"])])
    else:
        rows.append([Paragraph(f'<font color="{P.critical}">Odds sum to {rec.prob_total:.0%} '
                               f'— no expected value drawn</font>', S["cell"]), "", ""])
    t = Table(rows, colWidths=[INNER - 110, 45, 65], hAlign="LEFT")
    grid = colors.HexColor(P.grid)
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                           ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                           ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor(P.baseline)),
                           ("LINEBELOW", (0, 1), (-1, -3), 0.3, grid),
                           ("LINEABOVE", (0, -1), (-1, -1), 0.6, colors.HexColor(P.baseline))]))
    return [_label("Scenarios to exit", S), t]


def _foot(rec: tr.Rec, P, S) -> Table:
    half = INNER / 2
    risks = [_label("What hurts it", S)] + (
        [Paragraph(f"{x(p.text)}{_src(p, P)}", S["bullet"], bulletText="•") for p in rec.risks]
        or [Paragraph("—", S["body"])])
    wrong = [_label("Wrong if", S), Paragraph(x(rec.wrong_if) or "—", S["body"])]
    return _grid([risks, wrong], [half, half], pad=12)


def _ticket(rec: tr.Rec, span: tr.Horizon | None, daily_limit: float | None, P, S) -> Table:
    """One ticket as rows of a one-column table: the coloured rule runs down
    every row, and a ticket longer than the page splits between rows."""
    rows = [[_header(rec, span, P, S)], [_levels_block(rec, daily_limit, P, S)]]
    if rec.thesis:
        rows.append([Paragraph(x(rec.thesis), S["thesis"])])
    if rec.alternative:
        rows.append([Paragraph(f'<font color="{P.muted}" size="6.6"><b>PASSED OVER</b></font>'
                               f'&nbsp;&nbsp;{x(rec.alternative)}', S["small"])])
    rows.append([_cases(rec, P, S)])
    scen = _scenarios(rec, P, S)
    if scen:
        rows.append([scen])
    rows.append([_foot(rec, P, S)])
    t = Table(rows, colWidths=[WIDTH], hAlign="LEFT", splitByRow=1, repeatRows=1)
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("LEFTPADDING", (0, 0), (-1, -1), PAD),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                           ("TOPPADDING", (0, 0), (-1, -1), 6),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                           ("TOPPADDING", (0, 0), (-1, 0), 2),
                           ("BOTTOMPADDING", (0, 0), (-1, 0), 0),
                           ("TOPPADDING", (0, 1), (-1, 1), 0),
                           ("LINEBEFORE", (0, 0), (0, -1), RULE_W,
                            colors.HexColor(direction_colour(rec.direction, P))),
                           ("LINEBELOW", (0, 1), (0, -2), 0.3, colors.HexColor(P.grid))]))
    return t


def _sheet(recs: tr.Recs, spans: list[tr.Horizon], P, S) -> Table | None:
    """The three trades on one table: what a desk head reads before the tickets."""
    if not recs.recs:
        return None
    right = ParagraphStyle("noter", S["note"], alignment=2)
    head = [Paragraph(f"<b>{h}</b>", right if h in ("EDGE", "EV") else S["note"]) for h in
            ("HORIZON", "TRADE", "LEVELS (BP)", "EDGE", "EV", "CONVICTION")]
    rows = [head]
    for rec in recs.recs:
        span = next((s for s in spans if s.key == rec.horizon), None)
        ends = span.ends if span else rec.exit_by
        e, t, s = rec.entry_bp, rec.target_bp, rec.stop_bp
        levels = (f"{x(f'{e:g} → {t:g}')}<br/><font color=\"{P.muted}\">stop {s:g}</font>"
                  if None not in (e, t, s) else x(rec.entry))
        edge, ev = rec.edge_bp, rec.ev_bp
        rows.append([
            Paragraph(f"<b>{ends:%a %d %b}</b><br/><font color=\"{P.muted}\">"
                      f"{x(rec.horizon_label)}</font>" if ends else x(rec.horizon_label),
                      S["cell"]),
            Paragraph(f'<font color="{direction_colour(rec.direction, P)}" size="7"><b>'
                      f'{x(SIDE.get(rec.direction, "Trade").upper())}</b></font><br/>'
                      f'<b>{x(rec.title)}</b><br/><font color="{P.ink_secondary}" size="7.6">'
                      f'{x(tr.clip(rec.expression, 120))}</font>', S["cell"]),
            Paragraph(levels, S["cell"]),
            Paragraph("—" if edge is None else f"{edge:+.1f}", S["cellr"]),
            Paragraph("—" if ev is None else f"{ev:+.1f}", S["cellr"]),
            _grid([_meter(rec.conviction, P), Paragraph(f"{rec.conviction}/5", S["cell"])],
                  [34, 20], pad=0, top=2)])
    t = Table(rows, colWidths=[74, WIDTH - 74 - 78 - 42 - 42 - 66, 78, 42, 42, 66],
              hAlign="LEFT", repeatRows=1)
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("LEFTPADDING", (4, 0), (5, -1), 8),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 6),
                           ("TOPPADDING", (0, 0), (-1, -1), 5),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
                           ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.HexColor(P.baseline)),
                           ("LINEBELOW", (0, 1), (-1, -1), 0.3, colors.HexColor(P.grid))]))
    return t


def _sources(recs: tr.Recs, P, S) -> list:
    if not recs.sources:
        return []
    g = recs.grades
    order = {"primary": 0, "press": 1, "other": 2}
    rows = []
    for s in sorted(recs.sources, key=lambda s: (order.get(s.grade, 3),
                                                 -(s.published or date.min).toordinal())):
        colour = P.warning if s.grade == "other" else P.muted
        rows.append([Paragraph(f'<font color="{colour}"><b>{_GRADE[s.grade].upper()}</b></font>',
                               S["note"]),
                     Paragraph(f'<a href="{href(s.url)}" color="{P.ink}">{x(s.title)}</a>'
                               f'<font color="{P.muted}"> · {x(_host(s.url))}</font>', S["cell"]),
                     Paragraph(f"{s.published:%d %b %Y}" if s.published else "undated",
                               S["cellr"])])
    t = Table(rows, colWidths=[52, WIDTH - 52 - 62, 62], hAlign="LEFT")
    t.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"),
                           ("LEFTPADDING", (0, 0), (-1, -1), 0),
                           ("RIGHTPADDING", (0, 0), (-1, -1), 4),
                           ("TOPPADDING", (0, 0), (-1, -1), 2.5),
                           ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
                           ("LINEBELOW", (0, 0), (-1, -2), 0.3, colors.HexColor(P.grid))]))
    return [CondPageBreak(45 * mm), Spacer(0, 10), Paragraph("Sources", S["h2"]),
            Paragraph(x(f"{len(recs.sources)} on the web: {g['primary']} primary, "
                        f"{g['press']} press, {g['other']} unranked. Unranked sources are "
                        f"never the only support for a reason."), S["note"]),
            Spacer(0, 4), t]


def _appendix(run: dict, P, S) -> list:
    """The research digest as the strategist read it, one finding a line."""
    text = run.get("research") or ""
    if not text.strip():
        return []
    beats = run.get("research_beats") or []
    found = sum(b.get("findings") or 0 for b in beats)
    out: list = [PageBreak(), Paragraph("APPENDIX", S["eyebrow"]),
                 Paragraph("Appendix · Web research", S["h2"]),
                 Paragraph(x(f"The research the strategist was given, gathered at "
                             f"{run.get('research_at') or '—'} (Sydney) by {len(beats)} "
                             f"researchers: {found} findings. Each line is one finding, "
                             f"dated, graded and linked, exactly as it was read."), S["note"]),
                 Spacer(0, 4)]
    for line in text.splitlines():
        if line.startswith("## "):
            out.append(Paragraph(x(line[3:]), S["h3"]))
        elif (m := _FINDING.match(line)):
            grade = m["grade"]
            colour = P.warning if grade == "unranked" else P.muted
            out.append(Paragraph(
                f'<font color="{P.muted}">{x(m["when"])} · </font>'
                f'<font color="{colour}">{x(grade)}</font>'
                f'<font color="{P.muted}"> · {x(m["pub"])}</font> — {x(m["point"])} '
                f'<a href="{href(m["url"])}" color="{P.muted}"><font size="6.8">'
                f'{x(_host(m["url"]))}</font></a>', S["bullet"], bulletText="•"))
        elif line.strip().startswith("Not found:"):
            # One gap a line; a run saved before 12 Oct joined them with "; ".
            for gap in re.split(r"(?<=\.);\s+", line.strip().removeprefix("Not found:").strip()):
                out.append(Paragraph(f"<i>Not found: {x(gap)}</i>", S["note"]))
        elif line.strip().startswith("(This researcher failed"):
            out.append(Paragraph(x(line.strip()), S["warn"]))
        elif line.strip():
            out.append(Paragraph(x(line.strip()), S["small"]))
    return out


# -------------------------------------------------------------------- page

def _numbered(draw):
    """A canvas that knows the page count, so the footer can say "of N"."""
    class NumberedCanvas(Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._pages: list[dict] = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            for state in self._pages:
                self.__dict__.update(state)
                draw(self, len(self._pages))
                super().showPage()
            super().save()

    return NumberedCanvas


def recs_pdf(run: dict, *, palette, now: datetime | None = None) -> bytes:
    """A saved run as an A4 PDF in `palette`. `now` (Sydney, naive) decides
    whether the run is printed with the tab's staleness warning."""
    P, S = palette, _styles(palette)
    recs = tr.from_dict(run.get("recs") or {})
    as_of = _as_of(run, recs)
    spans = tr.horizons_from(run.get("spans"))
    daily_limit = (run.get("limits") or {}).get("daily_limit")
    made = _stamp(run)

    bits = [f"Generated {made:%a %d %b %Y, %H:%M} (Sydney)" if made else "",
            f"numbers as of {as_of:%d %b %Y}" if as_of != date.min else "",
            str(run.get("model") or ""),
            f"{run['effort']} effort" if run.get("effort") else "",
            _secs(float(run["seconds"])) if run.get("seconds") else "",
            f"US${float(run['cost_usd']):,.2f} billed" if run.get("cost_usd") is not None else "",
            "wrapped up early: asked to answer before its research was done"
            if run.get("wrapped") else ""]
    story: list = [Paragraph("AUSTRALIAN RATES STRATEGY", S["eyebrow"]),
                   Paragraph("Trade recs", S["title"]),
                   Paragraph(x("Three Australian STIR trades -- ASX IB, IR and RBA-dated OIS -- "
                               "one per horizon, from every tab's numbers and live web "
                               "research. Money in A$."), S["dek"]),
                   Paragraph(x(" · ".join(b for b in bits if b)), S["meta"])]
    if made is not None and now is not None:
        hours = (now - made).total_seconds() / 3600
        if hours >= STALE_HOURS:
            age = f"{hours / 24:.0f} days" if hours >= 48 else f"{hours:.0f} hours"
            story.append(Paragraph(x(f"{age} old when printed — prices have moved since; "
                                     f"generate again before trading it."), S["stale"]))
    story.append(HRFlowable(width="100%", thickness=0.6, color=colors.HexColor(P.rule),
                            spaceBefore=8, spaceAfter=8))

    if recs.regime or recs.desk_view:
        story += [_label("Regime call", S), Paragraph(x(recs.regime), S["regime"]),
                  Paragraph(x(recs.desk_view), S["lead"])]
    if recs.portfolio:
        story += [Spacer(0, 6), _label("The book", S), Paragraph(x(recs.portfolio), S["body"])]
    if spans and as_of != date.min:
        story += [Spacer(0, 12), _label("Horizons", S), Spacer(0, 4),
                  _timeline(spans, recs, as_of, P)]
    sheet = _sheet(recs, spans, P, S)
    if sheet is not None:
        story += [Spacer(0, 12), _label("The three trades", S), sheet]

    for i, rec in enumerate(recs.recs):
        span = next((s for s in spans if s.key == rec.horizon), None)
        story += [PageBreak() if i == 0 else CondPageBreak(90 * mm), Spacer(0, 0 if i == 0 else 14),
                  _ticket(rec, span, daily_limit, P, S)]
    if recs.dropped:
        story += [Spacer(0, 6), Paragraph(x("Left out of this run: " + "; ".join(recs.dropped)
                                            + "."), S["note"])]
    story += [Spacer(0, 8), Paragraph(x(DISCLAIMER + " Check every level against the Curve "
                                        "tab before acting on it."), S["note"])]
    story += _sources(recs, P, S)
    story += _appendix(run, P, S)

    foot = (f"Trade recs · numbers as of {as_of:%d %b %Y} · {DISCLAIMER[:-1]}"
            if as_of != date.min else f"Trade recs · {DISCLAIMER[:-1]}")

    def draw(canvas: Canvas, pages: int) -> None:
        canvas.saveState()
        canvas.setFont(font("RbaSans"), 7)
        canvas.setFillColor(colors.HexColor(P.muted))
        canvas.setStrokeColor(colors.HexColor(P.rule))
        canvas.setLineWidth(0.5)
        canvas.line(MARGIN, 12.5 * mm, A4[0] - MARGIN, 12.5 * mm)
        canvas.drawString(MARGIN, 8.5 * mm, foot)
        canvas.drawRightString(A4[0] - MARGIN, 8.5 * mm,
                               f"page {canvas.getPageNumber()} of {pages}")
        canvas.restoreState()

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=A4, leftMargin=MARGIN, rightMargin=MARGIN,
                            topMargin=15 * mm, bottomMargin=18 * mm,
                            title=f"Trade recs · {as_of:%d %b %Y}" if as_of != date.min
                            else "Trade recs",
                            subject=recs.regime or "Trade recs", author="RBA event pricing")
    doc.build(story, canvasmaker=_numbered(draw))
    return buf.getvalue()
