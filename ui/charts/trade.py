"""The trade's own charts: EV, Kelly, MTM ladder, Monte Carlo, playbook."""

from __future__ import annotations

from datetime import timedelta

import altair as alt
import pandas as pd

from core import path as pathmod
from core import pricing, sizing
from core.pricing import Side

from ..theme import Palette
from .common import (
    BAR_RADIUS,
    LINE_WIDTH,
    POINT_SIZE,
    _apply,
)


def ev_curve(points: float, size: float, q: float, side: Side, p: Palette,
             height: int = 210, x_title: str = "your probability of the move",
             ) -> alt.LayerChart:
    """EV across the full range of q, with breakeven and your estimate marked.
    `x_title` names what q is a probability OF -- a hold's is P(hold)."""
    grid = [i / 200 for i in range(0, 201)]
    df = pd.DataFrame({
        "q": grid,
        "ev": [pricing.expected_value(points, size, g, side) for g in grid],
    })
    df["sign"] = df["ev"].apply(lambda v: "positive" if v >= 0 else "negative")
    be = pricing.breakeven_probability(points, size)
    ev_here = pricing.expected_value(points, size, q, side)

    area = (
        alt.Chart(df).mark_area(opacity=0.13, interpolate="monotone")
        .encode(
            x=alt.X("q:Q", axis=alt.Axis(format="%", title=x_title, tickCount=6)),
            y=alt.Y("ev:Q", axis=alt.Axis(title="expected value (bp)")),
            y2=alt.datum(0),
            color=alt.Color("sign:N", scale=alt.Scale(
                domain=["positive", "negative"], range=[p.positive, p.negative]), legend=None),
        )
    )
    line = (
        alt.Chart(df).mark_line(strokeWidth=LINE_WIDTH, interpolate="monotone")
        .encode(
            x="q:Q", y="ev:Q",
            color=alt.Color("sign:N", scale=alt.Scale(
                domain=["positive", "negative"], range=[p.positive, p.negative]), legend=None),
        )
    )
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
        color=p.baseline, strokeWidth=1).encode(y="y:Q")

    be_df = pd.DataFrame({"q": [be], "label": [f"breakeven / market  {be:.1%}"]})
    be_rule = alt.Chart(be_df).mark_rule(
        color=p.muted, strokeWidth=1, strokeDash=[4, 3]).encode(x="q:Q")
    be_text = alt.Chart(be_df).mark_text(
        align="right", dx=-5, dy=-6, baseline="top", fontSize=10, color=p.muted,
    ).encode(x="q:Q", y=alt.datum(0), text="label:N")

    q_df = pd.DataFrame({"q": [q], "ev": [ev_here],
                         "label": [f"your q  {q:.1%}   {ev_here:+.2f}bp"]})
    q_rule = alt.Chart(q_df).mark_rule(color=p.accent, strokeWidth=LINE_WIDTH).encode(x="q:Q")
    q_dot = alt.Chart(q_df).mark_point(
        filled=True, size=POINT_SIZE, color=p.accent,
        stroke=p.surface, strokeWidth=2,
    ).encode(x="q:Q", y="ev:Q")
    q_text = alt.Chart(q_df).mark_text(
        align="left", dx=7, dy=-9, fontSize=10, fontWeight="bold", color=p.accent,
    ).encode(x="q:Q", y="ev:Q", text="label:N")

    hover = (
        alt.Chart(df).mark_rule(color=p.muted, strokeWidth=1, opacity=0)
        .encode(
            x="q:Q",
            opacity=alt.condition(alt.selection_point(on="pointerover", nearest=True,
                                                      fields=["q"], empty=False),
                                  alt.value(0.35), alt.value(0)),
            tooltip=[alt.Tooltip("q:Q", format=".1%", title="q"),
                     alt.Tooltip("ev:Q", format="+.2f", title="EV (bp)")],
        )
        .add_params(alt.selection_point(on="pointerover", nearest=True, fields=["q"], empty=False))
    )

    return _apply(
        alt.layer(area, line, zero, be_rule, be_text, q_rule, q_dot, q_text, hover), p, height
    )


def kelly_growth(ladder, p: Palette, height: int = 230) -> alt.LayerChart:
    """The classic Kelly curve: expected log growth against bankroll fraction.

    The shape is the whole argument for sizing down. It is flat approaching the
    peak -- so under-betting costs almost nothing -- and falls off a cliff past
    it, reaching zero growth at the over-betting point while carrying maximum
    risk. Rungs are plotted on the curve so the give-up is a distance you can
    see rather than a number to take on trust.
    """
    curve = sizing.growth_curve(ladder.f_star, ladder.p_win, ladder.b)
    df = pd.DataFrame(curve, columns=["f", "growth"])
    peak_df = pd.DataFrame({"f": [ladder.f_star], "growth": [ladder.peak_growth],
                            "label": [f"full Kelly {ladder.f_star:.0%}"]})

    line = (
        alt.Chart(df).mark_line(strokeWidth=LINE_WIDTH, interpolate="monotone")
        .encode(
            x=alt.X("f:Q", axis=alt.Axis(format="%", title="share of risk budget staked",
                                         tickCount=6)),
            y=alt.Y("growth:Q", axis=alt.Axis(title="expected log growth", format=".3f")),
            color=alt.value(p.ink_secondary),
        )
    )
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
        color=p.baseline, strokeWidth=1).encode(y="y:Q")

    peak_rule = alt.Chart(peak_df).mark_rule(
        color=p.muted, strokeWidth=1, strokeDash=[4, 3]).encode(x="f:Q")
    peak_text = alt.Chart(peak_df).mark_text(
        align="left", dx=5, dy=-4, baseline="bottom", fontSize=10, color=p.muted,
    ).encode(x="f:Q", y="growth:Q", text="label:N")
    layers = [zero, line, peak_rule, peak_text]

    # The over-betting point: same growth as not trading, maximum risk.
    if ladder.zero_growth_f is not None:
        over = pd.DataFrame({"f": [ladder.zero_growth_f], "growth": [0.0],
                             "label": [f"zero growth {ladder.zero_growth_f:.0%}"]})
        layers.append(alt.Chart(over).mark_rule(
            color=p.critical, strokeWidth=1, strokeDash=[2, 3]).encode(x="f:Q"))
        layers.append(alt.Chart(over).mark_text(
            align="right", dx=-5, dy=-6, baseline="top", fontSize=10, color=p.critical,
        ).encode(x="f:Q", y=alt.datum(0), text="label:N"))

    rung_df = pd.DataFrame([
        {"f": r.f, "growth": r.growth, "label": r.label,
         "selected": r.is_selected, "share": r.growth_share}
        for r in ladder.rungs
    ])
    tooltip = [alt.Tooltip("label:N", title="Kelly"),
               alt.Tooltip("f:Q", format=".1%", title="of budget"),
               alt.Tooltip("share:Q", format=".0%", title="of peak growth")]
    layers.append(
        alt.Chart(rung_df).mark_point(filled=True, size=POINT_SIZE,
                                      stroke=p.surface, strokeWidth=2)
        .encode(x="f:Q", y="growth:Q",
                color=alt.condition(alt.datum.selected, alt.value(p.accent),
                                    alt.value(p.positive)),
                tooltip=tooltip)
    )
    layers.append(
        alt.Chart(rung_df).mark_text(align="center", dy=13, fontSize=10)
        .encode(x="f:Q", y="growth:Q", text="label:N",
                color=alt.condition(alt.datum.selected, alt.value(p.accent),
                                    alt.value(p.ink_secondary)))
    )
    return _apply(alt.layer(*layers), p, height)


def capital_at_risk(ladder, p: Palette, height: int = 230) -> alt.LayerChart:
    """Capital at risk against Kelly growth -- the sizing trade-off, directly.

    x is growth per bet, y is dollars, one point per rung. Read left to right it
    answers the only question that matters here: buying the next slice of growth
    costs how much more downside? The gain line pulls away from the loss line,
    but both steepen sharply toward full Kelly, which is where the daily limit
    usually bites.

    Both series are dollars, so they share one axis. `g/bet` is deliberately NOT
    plotted as a third series -- it is the x-axis, and a percentage drawn on a
    dollar scale just pins a flat line to zero.
    """
    # d3-format's `$` type emits a bare dollar sign with no way to prefix a
    # literal, so the money labels are formatted in pandas and drawn as text.
    # The axis and tooltips carry "A$" in their titles instead.
    rows = []
    for r in ladder.rungs:
        rows.append({"g": r.growth, "amount": r.max_loss, "kind": "Max loss A$",
                     "money": f"A${r.max_loss:,.0f}",
                     "rung": r.label, "selected": r.is_selected,
                     "ok": r.within_daily_limit, "contracts": r.contracts})
        rows.append({"g": r.growth, "amount": r.max_gain, "kind": "Max gain A$",
                     "money": f"A${r.max_gain:,.0f}",
                     "rung": r.label, "selected": r.is_selected,
                     "ok": r.within_daily_limit, "contracts": r.contracts})
    df = pd.DataFrame(rows)

    scale = alt.Scale(domain=["Max gain A$", "Max loss A$"],
                      range=[p.positive, p.negative])
    # Each rung is named on the x-axis at its own growth, with the figure under
    # it. Named in the plot, under the loss dot, "Quarter" sat on the gain line
    # and its dollar label; and the axis needs room past both ends for the
    # money labels, or the Full rung's ran off the right edge.
    gs = [r.growth for r in ladder.rungs]
    lo, hi = min(gs), max(gs)
    span = (hi - lo) or abs(hi) or 0.01
    # repr() is the shortest round-trip form, so JS reads back the same double
    # the axis is handed in `values` and the equality holds exactly.
    label_expr = ("[" + " ".join(f"datum.value == {r.growth!r} ? {r.label!r} :"
                                 for r in ladder.rungs)
                  + " '', format(datum.value, '.2%')]")
    x_enc = alt.X("g:Q", scale=alt.Scale(domain=[lo - 0.22 * span, hi + 0.16 * span],
                                         nice=False, zero=False),
                  axis=alt.Axis(title="expected growth per bet", values=gs,
                                labelExpr=label_expr, labelFlush=False))
    top = max(max(r.max_loss, r.max_gain) for r in ladder.rungs)
    y_enc = alt.Y("amount:Q", scale=alt.Scale(domain=[0, top * 1.18], nice=False),
                  axis=alt.Axis(title="A$", format=",.0f"))
    tooltip = [alt.Tooltip("rung:N", title="Kelly"),
               alt.Tooltip("kind:N", title=""),
               alt.Tooltip("money:N", title="amount"),
               alt.Tooltip("g:Q", format=".2%", title="g/bet"),
               alt.Tooltip("contracts:Q", title="lots"),
               alt.Tooltip("ok:N", title="within daily limit")]

    lines = (
        alt.Chart(df).mark_line(strokeWidth=LINE_WIDTH, interpolate="monotone")
        .encode(x=x_enc, y=y_enc,
                color=alt.Color("kind:N", scale=scale,
                                legend=alt.Legend(title=None, orient="bottom")))
    )
    # Hollow marks for a rung the daily limit forbids: a real Kelly size, but
    # not one you may put on, so it must not read as available.
    dots_ok = (
        alt.Chart(df[df["ok"]]).mark_point(filled=True, size=POINT_SIZE,
                                           stroke=p.surface, strokeWidth=1.5)
        .encode(x=x_enc, y=y_enc, color=alt.Color("kind:N", scale=scale, legend=None),
                tooltip=tooltip)
    )
    layers = [lines, dots_ok]
    if (~df["ok"]).any():
        layers.append(
            alt.Chart(df[~df["ok"]]).mark_point(filled=False, size=POINT_SIZE,
                                                strokeWidth=2)
            .encode(x=x_enc, y=y_enc,
                    stroke=alt.Color("kind:N", scale=scale, legend=None),
                    tooltip=tooltip)
        )

    # Both lines rise left to right, so a loss label above-left of its dot and
    # a gain label below-right of its dot each sit on the open side of the line.
    def money(kind: str, **mark) -> alt.Chart:
        return (alt.Chart(df[df["kind"] == kind])
                .mark_text(fontSize=10, fontWeight="bold", **mark)
                .encode(x=x_enc, y=y_enc, text=alt.Text("money:N"),
                        color=alt.Color("kind:N", scale=scale, legend=None),
                        opacity=alt.condition(alt.datum.selected, alt.value(1.0),
                                              alt.value(0.6))))
    layers += [money("Max loss A$", align="right", dx=-7, dy=-8),
               money("Max gain A$", align="left", dx=7, dy=11)]
    return _apply(alt.layer(*layers), p, height)


def mtm_ladder(rows, p: Palette, height: int | None = None,
               label: str = "implied") -> alt.LayerChart:
    """Adverse-path ladder. Diverging by sign; entry row marked. `label` names
    the probability beside each level -- P(hold) for a hold."""
    df = pd.DataFrame([
        {"level": f"{r.level:g}bp", "order": r.level, "implied": r.implied,
         "mtm": r.mtm, "entry": r.is_entry}
        for r in rows
    ])
    h = height or max(110, 26 * len(df) + 30)

    bars = (
        alt.Chart(df).mark_bar(cornerRadiusEnd=BAR_RADIUS, height=13)
        .encode(
            y=alt.Y("level:N", sort=alt.SortField("order"), axis=alt.Axis(title=None)),
            x=alt.X("mtm:Q", axis=alt.Axis(title="mark-to-market (bp)")),
            color=alt.condition(alt.datum.mtm >= 0, alt.value(p.positive), alt.value(p.negative)),
            opacity=alt.condition(alt.datum.entry, alt.value(0.35), alt.value(0.9)),
            tooltip=[alt.Tooltip("level:N", title="contract"),
                     alt.Tooltip("implied:Q", format=".0%", title=label),
                     alt.Tooltip("mtm:Q", format="+.1f", title="MTM (bp)")],
        )
    )
    df["label"] = df.apply(lambda r: f"{r['implied']:.0%}"
                           + ("   entry" if r["entry"] else ""), axis=1)
    labels = alt.Chart(df).mark_text(
        align="left", dx=6, fontSize=10, color=p.ink_secondary,
    ).encode(y=alt.Y("level:N", sort=alt.SortField("order")),
             x=alt.datum(0), text="label:N")
    zero = alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(
        color=p.baseline, strokeWidth=1).encode(x="x:Q")

    return _apply(alt.layer(bars, zero, labels), p, h)


def mc_fan_chart(result, points: float, size: float, side: Side, p: Palette,
                 height: int = 260, release_days: dict[int, list[str]] | None = None,
                 family_colour: dict[str, str] | None = None,
                 review_level: float | None = None) -> alt.LayerChart:
    """A sample of simulated pre-announcement paths, so the touch counts in
    the table above are a distance you can see rather than a number to take
    on trust. Solid = the driftless diffusion; dashed = the decision jump for
    paths that never touched either barrier, landing at 0 or `size` --
    discontinuous by construction, so it is drawn differently rather than as
    one more day of drift. Colour is the same positive/negative P&L pair used
    everywhere else in this app, not a new encoding for this one chart.

    `release_days` maps a day index on the x-axis to the releases printing
    that day; when supplied, each gets a vertical dotted rule. The x-axis
    switches to real dates at the same time -- a marker saying "CPI" against
    "day 8" is a puzzle, against "12 Aug" it is a date you can act on. Colours
    come from the caller's own release-family palette (`family_colour`) so the
    markers match the economic-calendar table on the Pricing tab rather than
    introducing a second colour language for the same events.
    """
    diffusion_rows, jump_rows = [], []
    for i, sp in enumerate(result.sample_paths):
        sign = "positive" if pathmod.mtm_at(points, sp.terminal_level, side) >= 0 else "negative"
        for day, level in enumerate(sp.levels):
            diffusion_rows.append({"path": i, "day": day, "level": level, "sign": sign})
        if sp.exit_reason == "rode_out":
            last_day = len(sp.levels) - 1
            jump_rows.append({"path": i, "day": last_day, "level": sp.levels[-1], "sign": sign})
            jump_rows.append({"path": i, "day": last_day + 1,
                             "level": sp.terminal_level, "sign": sign})
    ddf = pd.DataFrame(diffusion_rows)
    scale = alt.Scale(domain=["positive", "negative"], range=[p.positive, p.negative])

    # With markers on, the axis is dated: `result.days` gives the real date
    # for each step, and the jump lands one slot past the last one.
    #
    # `row["day"]` is a column index into `SamplePath.levels`, where column 0
    # is the ENTRY level with no step taken yet -- it lands on `result.when`,
    # not on `result.days[0]` (the date of the FIRST step). `by_index` has to
    # carry `when` at position 0 for that reason, or every column reads one
    # trading day later than the level it actually holds.
    dated = (bool(release_days) and bool(getattr(result, "days", None))
            and getattr(result, "when", None) is not None)
    if dated:
        by_index = [result.when] + list(result.days) + [result.days[-1] + timedelta(days=1)]
        for row in diffusion_rows:
            row["at"] = by_index[min(row["day"], len(by_index) - 1)]
        for row in jump_rows:
            row["at"] = by_index[min(row["day"], len(by_index) - 1)]
        ddf = pd.DataFrame(diffusion_rows)
        x_enc = alt.X("at:T", axis=alt.Axis(title=None, format="%d %b", tickCount=6))
    else:
        x_enc = alt.X("day:Q", axis=alt.Axis(title="trading days to the decision",
                                             tickMinStep=1))
    y_enc = alt.Y("level:Q", axis=alt.Axis(title="priced level (bp)"))

    # Opacity is tuned against DEFAULT_SAMPLE_PATHS (core.montecarlo): more
    # lines need less ink each or the region where every path starts (they
    # all begin at `points`) saturates to a solid block and the fan's
    # density gradient -- the whole reason to plot individual paths instead
    # of a percentile band -- disappears.
    layers = [
        alt.Chart(ddf).mark_line(strokeWidth=1, opacity=0.28, interpolate="linear")
        .encode(x=x_enc, y=y_enc, detail="path:N",
                color=alt.Color("sign:N", scale=scale, legend=None))
    ]
    if jump_rows:
        layers.append(
            alt.Chart(pd.DataFrame(jump_rows))
            .mark_line(strokeWidth=1, opacity=0.28, strokeDash=[3, 2])
            .encode(x=x_enc, y=y_enc, detail="path:N",
                    color=alt.Color("sign:N", scale=scale, legend=None))
        )

    bounds = alt.Chart(pd.DataFrame({"y": [0.0, size]})).mark_rule(
        color=p.baseline, strokeWidth=1).encode(y="y:Q")

    ref_df = pd.DataFrame([
        {"y": points, "label": f"entry {points:g}bp", "colour": p.accent},
        {"y": result.target_level, "label": f"target {result.target_level:g}bp", "colour": p.muted},
        ({"y": review_level, "label": f"review {review_level:g}bp", "colour": p.muted}
         if review_level is not None else
         {"y": result.stop_level, "label": f"stop {result.stop_level:g}bp", "colour": p.muted}),
    ])
    marker_layers = []
    if dated:
        palette = family_colour or {}
        rows = []
        for day_idx, names in sorted(release_days.items()):
            # `day_idx` indexes `result.days` directly (built from it in
            # app.py's `day_index` map), NOT the diffusion's `by_index` --
            # that array now carries `when` at position 0 and would read one
            # day late here if reused.
            if day_idx >= len(result.days):
                continue
            for n_ in names:
                rows.append({"at": result.days[day_idx], "release": n_,
                             "colour": palette.get(n_, p.muted),
                             "label": " · ".join(names)})
        if rows:
            mdf = pd.DataFrame(rows).drop_duplicates(subset=["at", "release"])
            # One rule per DAY, coloured by the first release on it -- two rules
            # on the same date would just overdraw. The tooltip carries the full
            # list, so a doubled-up day is still readable.
            per_day = mdf.drop_duplicates(subset=["at"])
            marker_layers.append(
                alt.Chart(per_day).mark_rule(strokeWidth=1, strokeDash=[2, 3],
                                             opacity=0.75)
                .encode(x="at:T",
                        color=alt.Color("colour:N", scale=None, legend=None),
                        tooltip=[alt.Tooltip("at:T", title="date", format="%a %d %b"),
                                 alt.Tooltip("label:N", title="prints")])
            )
            # No per-marker text. Thirteen of thirty-one days carry a release
            # in a typical window, and rotated labels at that density collide
            # into noise on a half-width chart. Identity comes from the family
            # colour plus the hover tooltip, with a legend under the chart --
            # the same division of labour the economic-calendar table already
            # uses, rather than a second convention for the same events.

    rules = alt.Chart(ref_df).mark_rule(strokeWidth=1, strokeDash=[4, 3]).encode(
        y="y:Q", color=alt.Color("colour:N", scale=None, legend=None))
    # The level labels anchor to the left edge. On a dated axis that is a real
    # date, not the number 0, or Vega drops them onto the 1970 epoch.
    anchor = alt.datum(by_index[0]) if dated else alt.datum(0)
    labels = alt.Chart(ref_df).mark_text(
        align="left", dx=4, dy=-5, fontSize=10, fontWeight="bold",
    ).encode(x=anchor, y="y:Q", text="label:N",
             color=alt.Color("colour:N", scale=None, legend=None))

    return _apply(alt.layer(*marker_layers, *layers, bounds, rules, labels), p, height)


def mc_sensitivity(sweep, current_level: float, axis_title: str, p: Palette,
                   height: int = 220) -> alt.LayerChart:
    """EV as one barrier moves, the other held fixed -- the answer to "if I
    move my stop/target, what happens to EV", read straight off the curve
    instead of re-typing counts by hand at every candidate level.
    """
    df = pd.DataFrame([{"level": s.level, "ev": s.ev_with_exits, "p_hit": s.p_hit_first}
                       for s in sweep])
    x_enc = alt.X("level:Q", axis=alt.Axis(title=axis_title))
    y_enc = alt.Y("ev:Q", axis=alt.Axis(title="EV with exits (bp)"))

    # A gradient line needs building by hand: binding a quantitative field to
    # `color` on a plain mark_line(), with no shared `detail`, makes Vega-Lite
    # treat every distinct colour value as its own line -- one point each, so
    # every "line" degenerates to a zero-length M-then-Z path and nothing
    # draws. Exploding into explicit two-point segments (each its own detail
    # group, coloured by its own midpoint p_hit) gives Vega-Lite a real line
    # to draw per segment; consecutive segments sharing endpoints is what
    # makes the whole thing read as one continuous, coloured curve.
    seg_rows = []
    for i in range(len(df) - 1):
        a, b = df.iloc[i], df.iloc[i + 1]
        mid = (a["p_hit"] + b["p_hit"]) / 2.0
        seg_rows.append({"level": a["level"], "ev": a["ev"], "seg": i, "p_hit": mid})
        seg_rows.append({"level": b["level"], "ev": b["ev"], "seg": i, "p_hit": mid})
    seg_df = pd.DataFrame(seg_rows)

    # Sequential encoding (magnitude, not identity): one hue, light to dark,
    # from Palette.seq_low/seq_high. Bolder than the usual line weight so the
    # gradient is actually legible rather than a hairline tint shift; the
    # No colorbar -- the hover tooltip's own P(touched first) figure is
    # already the non-colour readout of this value, so a legend would just
    # repeat it while eating width from the plot.
    line = (
        alt.Chart(seg_df).mark_line(strokeWidth=3.5)
        .encode(
            x=x_enc, y=y_enc, detail="seg:N",
            color=alt.Color(
                "p_hit:Q",
                scale=alt.Scale(domain=[0, 1], range=[p.seq_low, p.seq_high]),
                legend=None,
            ),
        )
    )
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
        color=p.baseline, strokeWidth=1).encode(y="y:Q")

    nearest = (df["level"] - current_level).abs().idxmin()
    cur_df = df.loc[[nearest]].copy()
    cur_df["label"] = cur_df["ev"].apply(lambda v: f"current  {v:+.2f}bp")
    cur_dot = (
        alt.Chart(cur_df).mark_point(filled=True, size=POINT_SIZE, color=p.accent,
                                     stroke=p.surface, strokeWidth=2)
        .encode(x=x_enc, y=y_enc)
    )
    cur_text = (
        alt.Chart(cur_df).mark_text(align="left", dx=7, dy=-9, fontSize=10,
                                    fontWeight="bold", color=p.accent)
        .encode(x=x_enc, y=y_enc, text="label:N")
    )

    sel = alt.selection_point(on="pointerover", nearest=True, fields=["level"], empty=False)
    hover = (
        alt.Chart(df).mark_rule(color=p.muted, strokeWidth=1, opacity=0)
        .encode(
            x=x_enc,
            opacity=alt.condition(sel, alt.value(0.35), alt.value(0)),
            tooltip=[alt.Tooltip("level:Q", format=".1f", title=axis_title),
                     alt.Tooltip("ev:Q", format="+.2f", title="EV (bp)"),
                     alt.Tooltip("p_hit:Q", format=".0%", title="P(touched first)")],
        )
        .add_params(sel)
    )
    return _apply(alt.layer(zero, line, cur_dot, cur_text, hover), p, height)


# ---------------------------------------------------------------------------
# Release playbook
# ---------------------------------------------------------------------------

def playbook_levels(
    outcomes: list, entry: float, market_bp: float | None,
    fair: float, size: float, p: Palette,
    receive_level: float | None = None,
    height: int = 150,
) -> alt.LayerChart:
    """Horizontal bp axis (0–size) with pay, receive, market, fair and the
    three post-print scenario levels — one glance at the risk/reward layout."""
    rows: list[dict] = []
    for label, level, kind in (
        ("Pay", entry, "entry"),
        ("Receive", receive_level, "receive"),
        ("Market", market_bp, "market"),
        ("Fair (q)", fair, "reference"),
    ):
        if level is None:
            continue
        rows.append({"label": label, "level": level, "kind": kind, "row": 0.0})
    for o in outcomes:
        if o.action == "no move set":
            continue
        rows.append({"label": o.name.title(), "level": o.new_points,
                     "kind": "scenario", "row": 0.62})
    df = pd.DataFrame(_tier_labels(rows, near=0.12 * size))

    colour_map = alt.Scale(
        domain=["entry", "receive", "market", "scenario", "reference"],
        range=[p.accent, p.warning, p.muted, p.negative, p.positive])
    base = alt.Chart(df).encode(
        alt.X("level:Q", scale=alt.Scale(domain=[0, size], nice=False),
              title="bp priced on the event", axis=alt.Axis(tickCount=6)),
        alt.Y("row:Q", scale=alt.Scale(domain=[0, 1], nice=False), axis=None),
        alt.Color("kind:N", scale=colour_map, legend=None),
    )
    dots = base.mark_circle(size=72).encode(
        alt.Tooltip(["label:N", "level:Q"]),
    )
    texts = [base.mark_text(align="left", dx=6, dy=dy, fontSize=10)
             .encode(alt.Text("label:N"))
             .transform_filter(f"datum.row {op} 0 && datum.tier == {tier}")
             for op, dys in (("==", (-9, -21)), (">", (12, 24)))
             for tier, dy in enumerate(dys)]
    return _apply(alt.layer(dots, *texts), p, height)


def _tier_labels(rows: list[dict], near: float) -> list[dict]:
    """One label per level, and a second tier for a label that would land on
    its neighbour. Entry and market both at 7.78bp printed "Pay" over
    "Market"; ties now read "Pay · Market", and a label within `near` bp of
    the last one on its tier moves up (or down) a line."""
    merged: dict[tuple, dict] = {}
    for r in rows:
        key = (r["row"], round(r["level"], 2))
        if key in merged:
            merged[key]["label"] += f" · {r['label']}"
        else:
            merged[key] = dict(r)
    out = sorted(merged.values(), key=lambda r: (r["row"], r["level"]))
    last: dict[tuple, float] = {}
    for r in out:
        r["tier"] = 0
        prev = last.get((r["row"], 0))
        if prev is not None and r["level"] - prev < near:
            r["tier"] = 1
        last[(r["row"], r["tier"])] = r["level"]
    return out


def playbook_pnl(
    outcomes: list, p: Palette,
    height: int = 150,
) -> alt.LayerChart:
    """Horizontal bars — $ P&L of the planned position under each scenario,
    compact enough to sit beside the level chart."""
    rows = []
    for o in outcomes:
        if o.action == "no move set":
            continue
        pnl = o.pnl_aud or 0.0
        rows.append({"label": o.name.title(), "pnl": pnl,
                     "money": f"{'-' if pnl < 0 else '+'}A${abs(pnl):,.0f}",
                     "sign": "pos" if pnl >= 0 else "neg"})
    df = pd.DataFrame(rows)
    if df.empty or not (df["pnl"].abs() > 0).any():
        # Nothing sized yet: every P&L is zero, the axis domain collapses and
        # Vega labelled it "NaN". Say what is missing instead.
        note = pd.DataFrame({"t": ["P&L shows once a scenario is sized"]})
        return _apply(alt.Chart(note).mark_text(fontSize=11, color=p.muted)
                      .encode(text="t:N"), p, height)

    bar_colour = alt.Scale(
        domain=["pos", "neg"], range=[p.positive, p.negative])
    base = alt.Chart(df).encode(
            # d3's `$` emits a bare dollar sign, so the axis is titled in A$ and
        # the labels are formatted in pandas.
        alt.X("pnl:Q", title="A$ P&L at Kelly size",
              axis=alt.Axis(format="~s", tickCount=5)),
        alt.Y("label:N", title=None, sort=None),
        tooltip=[alt.Tooltip("label:N"), alt.Tooltip("money:N", title="P&L")],
    )
    bars = base.mark_bar(cornerRadiusTopRight=3, cornerRadiusBottomRight=3).encode(
        alt.Color("sign:N", scale=bar_colour, legend=None),
    )
    out_text = base.mark_text(align="left", dx=4, fontSize=11, fontWeight=500).encode(
        alt.Text("money:N"),
        alt.Color(value=p.ink),
    ).transform_filter("datum.pnl != 0")

    chart = (bars + out_text).configure_axisX(grid=False)
    return _apply(chart, p, height)
