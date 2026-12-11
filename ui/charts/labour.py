"""Labour tab charts."""

from __future__ import annotations

import html
import json
import math
from datetime import date, timedelta

import altair as alt
import pandas as pd
import plotly.graph_objects as go

from core import labor

from ..theme import Palette
from .common import (
    _EMPTY,
    FONT,
    FONT_NUM,
    LINE_WIDTH,
    MA_BLUE,
    Vintage,
    _apply,
    _base,
    _consumer_empty,
    _driver_colours,
    _footer,
    _gs_rec_bands,
    _gs_time_format,
    _heat_colour,
    _lerp_hex,
    _lines,
    _midday,
    _monthly_frame,
    _monthly_ticks,
    _named,
    _readable_ink,
    _readout,
    _since,
    _tidy,
    _time_axis,
    subtitle_font,
    title_font,
    vintage_title,
)

# ---------------------------------------------------------------------------
# Full-employment dashboard (Labour tab)
# ---------------------------------------------------------------------------


def full_employment(rows, total_z: float | None, total_prior_z: float | None,
                    prior_label: str, p: Palette,
                    height: int | None = None) -> alt.LayerChart:
    """Full-employment scorecard: each indicator's z-score at two dates.

    A dot per indicator per date, not a bar. These are LEVELS on a signed
    scale, and a bar's length from zero would invite reading the area as
    meaningful when only the position is -- the same reason `bbsw_basis` uses
    bars for independent readings and `priced_path` does not connect them.

    A rule joins each pair so the direction of travel reads at a glance, which
    is the whole point of plotting two dates: on the current Australian data
    every indicator sits on the tight side of its 2000-2020 average while
    almost every one has moved back toward it.

    The Total is drawn in the same units on its own row, separated by a rule.
    It is an unweighted mean, so it belongs on the same axis as its parts.

    EVERY indicator keeps its row, including the ones with no data yet. Altair
    only creates a category the data mentions, so an unscored indicator would
    silently vanish from the axis rather than showing as an empty row -- and a
    panel that quietly drops what it cannot measure is the wrong shape. The y
    scale domain is pinned to the full list, and the blanks carry a muted
    marker so an empty row reads as awaiting input rather than as a bug.
    """
    order = [r.indicator.label for r in rows] + ["Total"]
    blanks = [{"label": r.indicator.label, "z": 0.0} for r in rows if not r.ok]
    recs, links = [], []
    for r in rows:
        if not r.ok:
            continue
        recs.append({"label": r.indicator.label, "z": r.current.z,
                     "when": "Current", "value": r.current.value})
        if r.prior is not None:
            recs.append({"label": r.indicator.label, "z": r.prior.z,
                         "when": prior_label, "value": r.prior.value})
            links.append({"label": r.indicator.label,
                          "z": r.prior.z, "z2": r.current.z})
    if total_z is not None:
        recs.append({"label": "Total", "z": total_z, "when": "Current",
                     "value": total_z})
        if total_prior_z is not None:
            recs.append({"label": "Total", "z": total_prior_z,
                         "when": prior_label, "value": total_prior_z})
            links.append({"label": "Total", "z": total_prior_z, "z2": total_z})
    if not recs:
        return _apply(alt.layer(alt.Chart(pd.DataFrame({"z": []})).mark_point()),
                      p, height or 340)

    df = pd.DataFrame(recs)
    ldf = pd.DataFrame(links)
    bdf = pd.DataFrame(blanks)
    ysort = alt.SortField("order")
    df["order"] = df["label"].map({l: i for i, l in enumerate(order)})
    if not ldf.empty:
        ldf["order"] = ldf["label"].map({l: i for i, l in enumerate(order)})

    lo = min(-3.0, float(df["z"].min()) - 0.4)
    hi = max(4.0, float(df["z"].max()) + 0.4)
    xs = alt.Scale(domain=[lo, hi], nice=False)
    # Pinned so unscored indicators keep their row on the axis.
    ys = alt.Scale(domain=order)

    zero = alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(
        color=p.ink, strokeWidth=1.2).encode(x=alt.X("x:Q", scale=xs))

    connectors = (
        alt.Chart(ldf).mark_rule(strokeWidth=1.4, opacity=0.45, color=p.muted)
        .encode(x=alt.X("z:Q", scale=xs), x2="z2:Q",
                y=alt.Y("label:N", sort=ysort, scale=ys,
                        axis=alt.Axis(title=None, labelLimit=260)))
        if not ldf.empty else
        alt.Chart(pd.DataFrame({"z": [], "z2": [], "label": []})).mark_rule()
        .encode(x=alt.X("z:Q", scale=xs)))

    dots = (
        alt.Chart(df).mark_circle(size=150, opacity=0.95)
        .encode(
            x=alt.X("z:Q", scale=xs,
                    axis=alt.Axis(title="z-score vs the 2000–2020 average",
                                  values=[-3, -2, -1, 0, 1, 2, 3, 4])),
            # labelLimit defaults to 180px, which truncates
            # "Vacancies-to-Unemployment" and "Medium-term Unemployment Rate"
            # to ellipses -- and an indicator you cannot read is not plotted.
            y=alt.Y("label:N", sort=ysort, scale=ys,
                    axis=alt.Axis(title=None, labelLimit=260)),
            # No Vega legend: the caller renders the key with `components.legend`
            # beside the `?` that explains how to read the pair, which is where
            # the FOMC version puts it and keeps the two dashboards identical.
            color=alt.Color("when:N",
                            scale=alt.Scale(domain=[prior_label, "Current"],
                                            range=[p.muted, p.serious]),
                            legend=None),
            tooltip=[alt.Tooltip("label:N", title="indicator"),
                     alt.Tooltip("when:N", title="date"),
                     alt.Tooltip("value:Q", format=".4f", title="reading"),
                     alt.Tooltip("z:Q", format="+.2f", title="z-score")],
        ))

    awaiting = (
        alt.Chart(bdf).mark_text(text="awaiting data", align="left", dx=6,
                                 fontSize=10, fontStyle="italic", color=p.muted)
        .encode(x=alt.X("z:Q", scale=xs),
                y=alt.Y("label:N", sort=ysort, scale=ys,
                        axis=alt.Axis(title=None, labelLimit=260)))
        if not bdf.empty else
        alt.Chart(pd.DataFrame({"z": [], "label": []})).mark_text()
        .encode(x=alt.X("z:Q", scale=xs)))

    n = len(order)
    return _apply(alt.layer(zero, connectors, dots, awaiting), p,
                  height or max(300, 30 * n))


# ---------------------------------------------------------------------------
# Labour market flows and capacity
# ---------------------------------------------------------------------------

def capacity_vs_unemployment(capacity, unemployment, p: Palette,
                             start: date | None = None,
                             vintage: "Vintage | None" = None,
                             height: int = 300,
                             capacity_ma=None) -> alt.LayerChart:
    """Capacity utilisation against the unemployment rate, utilisation inverted.

    Drawn to match the CIO Analytics bench chart (bench.jpg) exactly:

    * grey line   -- raw NAB monthly capacity prints (thin, de-emphasised)
    * navy line   -- 3-month trailing moving average of those prints (the
                     bench's labelled "NAB Capacity Utilization Rate, inverted")
    * red line    -- ABS unemployment rate, seasonally adjusted, untransformed
                     (verified against the bench: it plots the raw print)
    * left axis   -- fixed 70.0-87.5, inverted, 2.5pt ticks, "Percent"
    * right axis  -- fixed 3-9, 1pt ticks, "Percent"; the gridlines ride on
                     this axis, as they do on the bench
    * x starts at the capacity series' first month (Jan 2000 on the bench),
                     so unemployment is clipped to the same window

    Both axes extend past the bench range only if the data ever breaches it,
    so a record print is never clipped. Two y-scales is something this app
    otherwise refuses -- the Inflation tab's breadth chart is drawn as
    stacked panels for exactly that reason -- but here the two ARE the same
    quantity read two ways: firms running out of spare capacity and workers
    finding jobs, in percent, on levels a century apart. Inverting
    utilisation is what makes them comparable at all, and pinning it to a
    second axis is how the source does it.
    """
    cdf = _since(pd.DataFrame([{"when": pd.Timestamp(d), "value": float(v)}
                               for d, v in capacity]) if capacity
                 else _EMPTY.copy()[["when", "value"]], start)
    udf = _since(pd.DataFrame([{"when": pd.Timestamp(d), "urate": float(v)}
                               for d, v in unemployment]) if unemployment
                 else pd.DataFrame({"when": pd.to_datetime([]),
                                    "urate": []}), start)
    if not cdf.empty and not udf.empty:
        # The bench starts both lines at the capacity series' first month;
        # the ABS unemployment feed reaches back to 1978, so clip it.
        udf = udf[udf["when"] >= cdf["when"].min()]

    # Bench-pinned axes that only budge when a print falls outside them.
    # Ranges come from the data actually plotted (post history-window filter).
    mdf = (_since(pd.DataFrame([{"when": pd.Timestamp(d), "value": float(v)}
                                for d, v in capacity_ma]), start)
           if capacity_ma else None)
    left_vals = list(cdf["value"]) + (list(mdf["value"]) if mdf is not None else [])
    lo = math.floor(min([70.0] + left_vals) / 2.5) * 2.5
    hi = math.ceil(max([87.5] + left_vals) / 2.5) * 2.5
    left_ticks = [round(lo + 2.5 * i, 2) for i in range(int(round((hi - lo) / 2.5)) + 1)]
    right_vals = list(udf["urate"])
    rlo = math.floor(min([3.0] + right_vals))
    rhi = math.ceil(max([9.0] + right_vals))
    right_ticks = list(range(rlo, rhi + 1))

    # X axis: at full history the bench ticks every two years, 2000...2026.
    axis = _time_axis(udf if cdf.empty else cdf)
    src_df = udf if cdf.empty else cdf
    if not src_df.empty and (src_df["when"].max() - src_df["when"].min()).days > 8 * 366:
        first = src_df["when"].min().year
        first += first % 2
        last = src_df["when"].max().year + 1
        axis = alt.Axis(title=None, format="%Y", labelAngle=0, grid=False,
                        values=[pd.Timestamp(y, 1, 1).isoformat()
                                for y in range(first, last + 1, 2)])
    else:
        axis.grid = False

    left_scale = alt.Scale(domain=[lo, hi], reverse=True, zero=False, nice=False)
    left_axis = alt.Axis(title="Percent", values=left_ticks, format=".1f",
                         grid=False, titleAngle=0, titleAlign="left",
                         titleBaseline="bottom", titleY=-12)
    right_axis = alt.Axis(title="Percent", values=right_ticks, format="d",
                          orient="right", grid=True, titleAngle=0,
                          titleAlign="right", titleBaseline="bottom", titleY=-12)

    cap = alt.Chart(cdf).mark_line(strokeWidth=1.5,
                                   color=p.muted).encode(
        x=alt.X("when:T", axis=axis),
        y=alt.Y("value:Q", scale=left_scale, axis=left_axis),
        tooltip=[alt.Tooltip("when:T", title="month", format="%b %Y"),
                 alt.Tooltip("value:Q", title="capacity utilisation, %",
                             format=".1f")])

    # The bench's labelled navy line: a moving average of the raw (grey)
    # prints, computed in-app so it extends as each monthly print lands.
    # Axis-less: its scale is identical to the raw line's, and a second
    # axis object would overplot the left axis under resolve "independent".
    if mdf is not None:
        ma = alt.Chart(mdf).mark_line(strokeWidth=2.5,
                                      color=MA_BLUE, opacity=0.9).encode(
            x=alt.X("when:T", axis=axis),
            y=alt.Y("value:Q", scale=left_scale,
                    axis=None if not cdf.empty else left_axis),
            tooltip=[alt.Tooltip("when:T", title="month (MA)", format="%b %Y"),
                     alt.Tooltip("value:Q", title="capacity MA, %",
                                 format=".1f")])

    # A field name of its own ("urate") so the independent scale resolution
    # leaves the two capacity layers sharing one left axis.
    une = alt.Chart(udf).mark_line(strokeWidth=LINE_WIDTH,
                                   color=p.categorical[7]).encode(
        x=alt.X("when:T", axis=axis),
        y=alt.Y("urate:Q",
                scale=alt.Scale(domain=[rlo, rhi], zero=False, nice=False),
                axis=right_axis),
        tooltip=[alt.Tooltip("when:T", title="month", format="%b %Y"),
                 alt.Tooltip("urate:Q", title="unemployment rate, %",
                             format=".1f")])

    layers = [cap, une] if not cdf.empty else [une]
    if mdf is not None and not cdf.empty:
        layers = [cap, ma, une]
    elif mdf is not None:
        layers = [ma, une]
    chart = alt.layer(*layers)
    if not cdf.empty:
        chart = chart.resolve_scale(y="independent")
    title = vintage_title("Capacity utilisation against unemployment", vintage, p)
    return _apply(chart.properties(title=title), p, height)


def labour_flows(series: dict[str, list[tuple[date, float]]], order: list[str],
                 p: Palette, start: date | None = None,
                 vintage: "Vintage | None" = None,
                 height: int = 300,
                 colors: dict[str, str] | None = None,
                 dashes: dict[str, list[int]] | None = None) -> alt.LayerChart:
    """Job-finding, job-switching and wage growth, each as its own z-score.

    Z-scores because the three are in incompatible units -- a transition rate,
    a tenure share and a quarterly wage change -- and the question asked of
    them is where each sits against its own history, not how they compare in
    level. It is the same arithmetic the indicator panel above scores a single
    reading with, run across the whole series so it can be plotted.

    `colors`, when given, fixes each line's colour by series name (the flows
    panel uses it to keep WPI dark blue, job-finding grey, job-switching light
    blue) rather than letting them cycle the categorical palette. `dashes`
    does the same for line style -- the flows panel dots the two flow measures
    against the solid WPI line.
    """
    df = _since(_tidy(series, order), start)
    return _apply(
        alt.layer(*_lines(df, order, p, "z-score vs the series' own history",
                          y_format=".1f", zero_rule=True, colors=colors,
                          dashes=dashes))
        .properties(title=vintage_title(
            "Job-finding and job-switching against wage growth", vintage, p)),
        p, height)


# ---------------------------------------------------------------------------
# Labour: slack dashboard, diffusion, flows, channels (ported from the US app)
# ---------------------------------------------------------------------------


#: The channel wash behind the overall indicator's rows. Faint on purpose: the
#: wash only groups rows, identity is carried by the solid strip at the plot's
#: left edge, and the red and blue marks must stay the loudest thing in a row.
#: Dark needs a little more to register against a near-black page.
_SLACK_WASH = {"light": 0.07, "dark": 0.13}
_SLACK_STRIP_PX = 4
_SLACK_LABEL_PX = 150       # right margin for the channel names and tallies

#: A nowcast is drawn as the dot it will become, in pencil: a dotted ring in
#: the same travel colour with a pin-point centre, over a soft capsule that
#: spans its likely percentiles. Printed dots stay solid and the loudest marks.
NOWCAST_DASH = [2.2, 1.8]
_NOWCAST_RING_PX = 116
_NOWCAST_PIN_PX = 14
_NOWCAST_RANGE_PX = 9
_NOWCAST_RANGE_OPACITY = {"light": 0.16, "dark": 0.24}


def labor_slack(readings, p: Palette, height: int = 640,
                awaiting: dict[str, str] | None = None) -> alt.LayerChart:
    """The labour-market slack dashboard: every indicator as a percentile of
    its own 2000-present distribution, on one More Slack -> Less Slack axis.

    Rows are grouped by channel, most important first (labor.CHANNELS order),
    each group washed in its channel colour and tallied in the right margin,
    so which way each channel is travelling reads at a glance.

    A reading that is a nowcast (`Reading.estimate`) is drawn in pencil -- a
    dotted ring, a dotted trail from a year ago, its likely range shaded, its
    row name in italics -- and `awaiting` names the release each one waits on."""
    by_key = {r.indicator.key: r for r in readings if r.ok}
    colours, ink = channel_colours(p), channel_ink(p)
    rows, seg, bands, tallies, spans = [], [], [], [], []
    for ch in labor.CHANNELS:
        members = [by_key[k] for k in ch.members if k in by_key]
        if not members:
            continue
        for r in members:
            est = r.estimate
            rows.append({
                "label": r.indicator.label, "pct": r.current_pct,
                "travel": r.travel, "value": r.current_value,
                "as_of": r.as_of.isoformat() if r.as_of else "",
                "approx": "yes" if r.indicator.approximate else "no",
                "n": r.n_obs, "channel": ch.label,
                "est": "yes" if est else "no",
                "range": (f"{r.pct_band[0]:.0f}–{r.pct_band[1]:.0f}" if r.pct_band else ""),
                "chance": (("carried from the survey before" if est.carried else
                            f"{est.vote_change():.0%} odds it tightened") if est else ""),
                "waits": (awaiting or {}).get(r.indicator.key, ""),
            })
            bands.append({"label": r.indicator.label, "channel": ch.key})
            if r.pct_band:
                spans.append({"label": r.indicator.label, "lo": r.pct_band[0],
                              "hi": r.pct_band[1]})
            if r.year_ago_pct is not None:
                seg.append({"label": r.indicator.label, "pct": r.year_ago_pct,
                            "pct2": r.current_pct, "travel": r.travel,
                            "est": "yes" if est else "no"})
        up = sum(r.travel == "tightening" for r in members)
        down = sum(r.travel == "cooling" for r in members)
        flat = len(members) - up - down
        single = len(members) == 1
        # A one-indicator channel has no second row for its tally (Australia's
        # Firing and Participation hold one series each), so the tally rides on
        # the name's own row instead of overprinting it.
        tallies.append({"first": members[0].indicator.label,
                        "second": members[min(1, len(members) - 1)].indicator.label,
                        "name": (f"{ch.label}  ▲{up} ▼{down} ·{flat}" if single else ch.label),
                        "key": ch.key, "up": f"▲{up}", "down": f"▼{down}",
                        "flat": f"·{flat}", "single": single})
    df, sdf = pd.DataFrame(rows), pd.DataFrame(seg)
    bdf, tdf = pd.DataFrame(bands), pd.DataFrame(tallies)
    order = [x["label"] for x in rows]
    keys = [c.key for c in labor.CHANNELS]
    pencil = [x["label"] for x in rows if x["est"] == "yes"]

    travel_scale = alt.Scale(
        domain=["cooling", "tightening", "flat"],
        range=[p.negative, p.positive, p.muted])
    # One explicit row domain shared by every layer: layers that encode rows
    # through different fields would otherwise merge their sorts and fall back
    # to alphabetical, scattering the channel groups.
    rows_scale = alt.Scale(domain=order, paddingInner=0, paddingOuter=0)
    # A nowcast row's name is set in italics, in the muted ink.
    is_pencil = f"indexof({json.dumps(pencil)}, datum.value) >= 0"
    row_axis = alt.Axis(title=None, labelFontSize=10, labelLimit=190, grid=False,
                        ticks=False, domain=False, labelPadding=8,
                        labelFontStyle={"condition": {"test": is_pencil, "value": "italic"},
                                        "value": "normal"},
                        labelColor={"condition": {"test": is_pencil, "value": p.muted},
                                    "value": p.ink_secondary})
    y_enc = alt.Y("label:N", sort=None, scale=rows_scale, axis=row_axis)
    x_enc = alt.X("pct:Q", scale=alt.Scale(domain=[0, 100]),
                  axis=alt.Axis(title="Percentile of 2000-present   —   more slack ← → less slack",
                                format="d", values=[0, 25, 50, 75, 100]))
    wash = alt.Scale(domain=keys, range=[colours[k] for k in keys])
    mode = "dark" if p.mode == "dark" else "light"

    layers = [
        # The wash: one full-height band per row, so a channel's rows join up.
        alt.Chart(bdf).mark_rect(opacity=_SLACK_WASH[mode]).encode(
            y=y_enc, x=alt.datum(0), x2=alt.datum(100),
            color=alt.Color("channel:N", scale=wash, legend=None)),
        # Identity: a solid strip at the plot's left edge, in the channel colour.
        alt.Chart(bdf).mark_rect().encode(
            y=y_enc, x=alt.value(0), x2=alt.value(_SLACK_STRIP_PX),
            color=alt.Color("channel:N", scale=wash, legend=None)),
        alt.Chart(pd.DataFrame({"x": [25, 50, 75]})).mark_rule(
            color=p.baseline, strokeWidth=1, strokeDash=[3, 3], opacity=0.8).encode(x="x:Q"),
    ]
    if spans:
        # Under everything a row carries: the nowcast's likely percentiles.
        layers.append(alt.Chart(pd.DataFrame(spans)).mark_rule(
            strokeWidth=_NOWCAST_RANGE_PX, strokeCap="round", color=p.muted,
            opacity=_NOWCAST_RANGE_OPACITY[mode]).encode(
                y=y_enc, x=alt.X("lo:Q", scale=alt.Scale(domain=[0, 100])), x2="hi:Q"))
    if not sdf.empty:
        layers.append(
            alt.Chart(sdf).mark_rule(strokeWidth=2.4, opacity=0.8).encode(
                y=y_enc, x=x_enc, x2="pct2:Q",
                color=alt.Color("travel:N", scale=travel_scale, legend=None),
                strokeDash=alt.condition(alt.datum.est == "yes", alt.value(NOWCAST_DASH),
                                         alt.value([1, 0])))
        )
        layers.append(
            alt.Chart(sdf).mark_point(
                filled=True, size=52, color=p.surface, strokeWidth=1.6).encode(
                y=y_enc, x=x_enc,
                stroke=alt.Color("travel:N", scale=travel_scale, legend=None))
        )
    printed, pencilled = df[df["est"] == "no"], df[df["est"] == "yes"]
    layers.append(
        alt.Chart(printed).mark_point(filled=True, size=100, stroke=p.surface, strokeWidth=1.8,
                                      opacity=1).encode(
            y=y_enc, x=x_enc,
            color=alt.Color("travel:N", scale=travel_scale, legend=None),
            tooltip=[alt.Tooltip("label:N", title="indicator"),
                     alt.Tooltip("channel:N", title="channel"),
                     alt.Tooltip("pct:Q", format=".2f", title="percentile"),
                     alt.Tooltip("value:Q", format=".2f", title="latest value"),
                     alt.Tooltip("travel:N", title="vs a year ago"),
                     alt.Tooltip("as_of:N", title="as of"),
                     alt.Tooltip("n:Q", title="observations"),
                     alt.Tooltip("approx:N", title="approximated")])
    )
    if not pencilled.empty:
        tips = [alt.Tooltip("label:N", title="indicator"),
                alt.Tooltip("pct:Q", format=".1f", title="nowcast percentile"),
                alt.Tooltip("range:N", title="likely range"),
                alt.Tooltip("value:Q", format=".2f", title="estimate"),
                alt.Tooltip("chance:N", title="vs last month"),
                alt.Tooltip("travel:N", title="vs a year ago"),
                alt.Tooltip("waits:N", title="awaiting"),
                alt.Tooltip("as_of:N", title="month")]
        layers.append(
            alt.Chart(pencilled).mark_point(
                filled=False, fill=p.surface, fillOpacity=1, size=_NOWCAST_RING_PX,
                strokeWidth=1.9, strokeDash=NOWCAST_DASH, opacity=1).encode(
                y=y_enc, x=x_enc,
                color=alt.Color("travel:N", scale=travel_scale, legend=None),
                tooltip=tips))
        layers.append(
            alt.Chart(pencilled).mark_point(filled=True, size=_NOWCAST_PIN_PX,
                                            opacity=1).encode(
                y=y_enc, x=x_enc,
                color=alt.Color("travel:N", scale=travel_scale, legend=None),
                tooltip=tips))
    if not tdf.empty:
        # The margin key: channel name in its type colour on the group's first
        # row, the tally of tightening / cooling / unchanged on the second.
        name_ink = alt.Scale(domain=keys, range=[ink[k] for k in keys])
        layers.append(alt.Chart(tdf).mark_text(
            align="left", baseline="middle", fontSize=10.5, fontWeight="bold", font=FONT, dx=12
        ).encode(y=alt.Y("first:N", sort=None, scale=rows_scale, axis=row_axis), x=alt.datum(100),
                 text="name:N",
                 color=alt.Color("key:N", scale=name_ink, legend=None)))
        for field_, colour, offset in (("up", p.positive, 0), ("down", p.negative, 30),
                                       ("flat", p.muted, 60)):
            layers.append(alt.Chart(tdf[~tdf["single"]]).mark_text(
                align="left", baseline="middle", fontSize=10, font=FONT_NUM, color=colour,
                dx=12 + offset
            ).encode(y=alt.Y("second:N", sort=None, scale=rows_scale, axis=row_axis), x=alt.datum(100),
                     text=f"{field_}:N"))
    chart = alt.layer(*layers).resolve_scale(color="independent")
    return _apply(chart, p, height).properties(
        padding={"left": 4, "top": 4, "bottom": 4, "right": _SLACK_LABEL_PX})


def labor_diffusion(points, p: Palette, height: int = 260,
                    window_start: "date | None" = None,
                    recessions: "list[tuple[date, float]] | None" = None,
                    ) -> alt.LayerChart:
    """Share of indicators tightening -- how BROAD the move is.

    A provisional month (one that counts nowcast votes) is reached by a dotted
    run from the last complete month and marked with a hollow point."""
    rows = []
    for pt in points:
        if window_start is not None and pt.when < window_start:
            continue
        if pt.mom is not None:
            rows.append({"when": pt.when, "share": pt.mom, "basis": "Month-over-month",
                         "phase": "nowcast" if pt.provisional else "printed"})
        if pt.yoy is not None:
            rows.append({"when": pt.when, "share": pt.yoy, "basis": "Year-over-year",
                         "phase": "nowcast" if pt.provisional else "printed"})
    df = pd.DataFrame(rows)
    pencil = pd.DataFrame()
    if not df.empty and (df["phase"] == "nowcast").any():
        # The dotted run starts on the last printed point, so the two lines join.
        last = df[df["phase"] == "printed"]["when"].max()
        pencil = df[(df["phase"] == "nowcast") | (df["when"] == last)]
        df = df[df["phase"] == "printed"]

    scale = alt.Scale(domain=["Month-over-month", "Year-over-year"],
                      range=[p.muted, p.ink_secondary])
    xfmt, xticks = _gs_time_format(list(df["when"]) if not df.empty else [])
    x_enc = alt.X("when:T", axis=alt.Axis(title="Date", titleColor=p.muted,
                                          format=xfmt, tickCount=xticks))
    y_enc = alt.Y("share:Q", scale=alt.Scale(domain=[0, 100]),
                  axis=alt.Axis(title="share of indicators tightening", format="d",
                                values=[0, 25, 50, 75, 100]))

    bands = None
    if recessions:
        rec = recessions
        if window_start is not None:
            rec = [(d, v) for d, v in recessions if d >= window_start]
        rdf = _gs_rec_bands(rec)
        if not rdf.empty:
            bands = (alt.Chart(rdf).mark_rect(opacity=0.12, color="#7f7f7f")
                     .encode(x="start:T", x2="end:T"))

    half = alt.Chart(pd.DataFrame({"y": [50]})).mark_rule(
        color=p.baseline, strokeWidth=1, strokeDash=[4, 3]).encode(y="y:Q")
    lines = (
        alt.Chart(df).mark_line(strokeWidth=1.6, interpolate="monotone")
        .encode(x=x_enc, y=y_enc,
                color=alt.Color("basis:N", scale=scale,
                                legend=alt.Legend(title=None, orient="bottom-left",
                                                  direction="horizontal",
                                                  labelColor=p.ink_secondary,
                                                  labelFontSize=10, padding=4)),
                opacity=alt.condition(alt.datum.basis == "Year-over-year",
                                      alt.value(1.0), alt.value(0.55)))
    )
    dotted = ends = None
    if not pencil.empty:
        colour = alt.Color("basis:N", scale=scale, legend=None)
        fade = alt.condition(alt.datum.basis == "Year-over-year", alt.value(1.0), alt.value(0.55))
        dotted = (alt.Chart(pencil).mark_line(strokeWidth=1.6, strokeDash=NOWCAST_DASH)
                  .encode(x=x_enc, y=y_enc, color=colour, opacity=fade))
        ends = (alt.Chart(pencil[pencil["phase"] == "nowcast"])
                .mark_point(filled=True, fill=p.surface, size=34, strokeWidth=1.5)
                .encode(x=x_enc, y=y_enc, stroke=colour, opacity=fade))
    hover_df = pd.concat([df, pencil[pencil["phase"] == "nowcast"]]) if not pencil.empty else df
    sel = alt.selection_point(on="pointerover", nearest=True, fields=["when"], empty=False)
    hover = (
        alt.Chart(hover_df).mark_rule(color=p.muted, strokeWidth=1, opacity=0)
        .encode(x=x_enc,
                opacity=alt.condition(sel, alt.value(0.35), alt.value(0)),
                tooltip=[alt.Tooltip("when:T", title="month", format="%b %Y"),
                         alt.Tooltip("basis:N", title="basis"),
                         alt.Tooltip("share:Q", format=".0f", title="% tightening"),
                         alt.Tooltip("phase:N", title="data")])
        .add_params(sel)
    )
    layers = [b for b in (bands, half, lines, dotted, ends, hover) if b is not None]
    return _apply(alt.layer(*layers), p, height)


# ------------------------------------------ unemployment decomposition (Labour tab)

_DECOMP_COLS = 3
_DECOMP_TOP = 84


def _with_gaps(points: list[tuple[date, float]]) -> tuple[list, list]:
    """x/y with a None wherever a month is missing, so the line breaks there
    instead of drawing a straight run across the hole."""
    xs: list = []
    ys: list = []
    prev = None
    for d, v in points:
        if prev is not None and (d.year * 12 + d.month) - (prev.year * 12 + prev.month) > 1:
            xs.append(None)
            ys.append(None)
        xs.append(d)
        ys.append(v)
        prev = d
    return xs, ys


def unemployment_decomposition(decomp, p: Palette, height: int = 470,
                               window_start: date | None = None,
                               vintage: "Vintage | None" = None) -> go.Figure:
    """Six small panels: each flow's bp contribution to the rate change."""
    from plotly.subplots import make_subplots

    colours, pale_ink = _driver_colours(p)
    monthly_colour, smooth_colour = colours["point_3y"], colours["umich_5_10"]
    comps = [c for c in decomp.components if c.ok] if decomp is not None else []
    if not comps:
        return _consumer_empty(go.Figure(), "No labour-flow data", p, height)

    def cut(points):
        return [(d, v) for d, v in points if window_start is None or d >= window_start]

    rows = math.ceil(len(comps) / _DECOMP_COLS)
    fig = make_subplots(rows=rows, cols=_DECOMP_COLS,
                        subplot_titles=[c.label for c in comps],
                        horizontal_spacing=0.07, vertical_spacing=0.16)
    all_dates: list[date] = []
    for i, c in enumerate(comps):
        r, col = i // _DECOMP_COLS + 1, i % _DECOMP_COLS + 1
        mx, my = _with_gaps(cut(c.monthly))
        sx, sy = _with_gaps(cut(c.smoothed))
        all_dates += [d for d in mx if d is not None]
        fig.add_trace(go.Scatter(
            x=mx, y=my, mode="lines", name="Monthly", connectgaps=False,
            line=dict(width=1.1, color=monthly_colour),
            hovertemplate=f"{c.label}, monthly: %{{y:.1f}}bp<extra></extra>"), row=r, col=col)
        fig.add_trace(go.Scatter(
            x=sx, y=sy, mode="lines", name="3 Month Average", connectgaps=False,
            line=dict(width=2.4, color=smooth_colour),
            hovertemplate=f"{c.label}, 3-mo avg: %{{y:.1f}}bp<extra></extra>"), row=r, col=col)
    if not all_dates:
        return _consumer_empty(go.Figure(), "No labour-flow data in this window", p, height)

    subtitle = ("<i>Basis point (bp) contribution to the unemployment rate change  ·</i>  "
                f"{_named('Monthly', pale_ink)} <i>and</i> "
                f"{_named('3 Month Average', smooth_colour)}")
    latest = max(all_dates)
    bottom = _footer(fig, [f"Latest data: {latest:%B %Y}  ·  ABS gross flows (matched-sample rates x "
                           "SA stocks) over the labour force  ·  Source: ABS, RBA",
                           vintage.line if vintage else ""], p)
    fig.update_layout(
        height=height,
        title=dict(text="Unemployment Rate Decomposition", x=0.0, xanchor="left",
                   font=title_font(p), subtitle=dict(text=subtitle, font=subtitle_font(p))),
        paper_bgcolor=p.surface, plot_bgcolor=p.plane,
        font=dict(color=p.ink, size=11),
        margin=dict(l=44, r=16, t=_DECOMP_TOP, b=bottom),
        showlegend=False, hovermode="x unified")
    # Panel titles are annotations make_subplots adds; restyle them as labels.
    for ann in fig.layout.annotations:
        if ann.text in {c.label for c in comps}:
            ann.font = dict(size=12, color=p.ink_secondary)
            ann.yshift = -2
    min_date, max_date = min(all_dates), max(all_dates)
    xfmt, xdtick = _monthly_ticks((max_date - min_date).days)
    fig.update_xaxes(type="date", tickformat=xfmt, dtick=xdtick, hoverformat="%b %Y",
                     showgrid=False, range=[min_date - timedelta(days=15),
                                            max_date + timedelta(days=15)],
                     tickfont=dict(size=10))
    fig.update_yaxes(gridcolor=p.grid, zeroline=False, nticks=5, tickformat=",.1~f",
                     tickfont=dict(size=10))
    return fig


def _gs_line(series: list[tuple[date, float]], title: str, ylabel: str,
             rec: list[tuple[date, float]], p: Palette, height: int,
             invert: bool = False, show_title: bool = True,
             vintage: "Vintage | None" = None) -> alt.LayerChart:
    """Single-line chart with technical-recession shading."""
    df = pd.DataFrame(series, columns=["date", "v"]).dropna()
    rdf = _gs_rec_bands(rec)
    bands = (
        alt.Chart(rdf).mark_rect(opacity=0.12, color="#7f7f7f")
        .encode(x="start:T", x2="end:T")
        if not rdf.empty
        else alt.Chart(pd.DataFrame({"start": [], "end": []})).mark_rect(opacity=0)
    )
    xfmt, xticks = _gs_time_format([d for d, _ in series])
    line = (
        alt.Chart(df)
        .mark_line(strokeWidth=2, interpolate="monotone", color=p.positive)
        .encode(
            x=alt.X("date:T", axis=alt.Axis(title=None, format=xfmt,
                                            tickCount=xticks,
                                            labelColor=p.muted, gridColor=p.grid)),
            y=alt.Y("v:Q", axis=alt.Axis(title=ylabel, titleColor=p.muted,
                                         labelColor=p.muted, gridColor=p.grid),
                    scale=alt.Scale(nice=True, padding=0.05, zero=False,
                                    reverse=invert)),
            tooltip=[
                alt.Tooltip("date:T", title=title, format="%b %Y"),
                alt.Tooltip("v:Q", title=ylabel, format=".1f"),
            ],
        )
    )
    props: dict = {"height": height, "width": "container"}
    if show_title:
        props["title"] = vintage_title(title, vintage, p)
    return (
        alt.layer(bands, line)
        .properties(**props)
        .configure_view(stroke="transparent")
        .configure_axis(**{k: v for k, v in _base(p)["config"]["axis"].items()})
    )


def _gs_dual_line(left_series: list[tuple[date, float]],
                  right_series: list[tuple[date, float]],
                  title: str, left_label: str, right_label: str,
                  rec: list[tuple[date, float]], p: Palette, height: int,
                  left_reverse: bool = False,
                  vintage: "Vintage | None" = None) -> alt.LayerChart:
    """Dual-line chart: two y-axes, recession shading, compact legend."""
    ldf = pd.DataFrame(left_series, columns=["date", "v"]).dropna()
    rdf = pd.DataFrame(right_series, columns=["date", "v"]).dropna()

    rdfb = _gs_rec_bands(rec)
    bands = (
        alt.Chart(rdfb).mark_rect(opacity=0.12, color="#7f7f7f")
        .encode(x="start:T", x2="end:T")
        if not rdfb.empty
        else alt.Chart(pd.DataFrame({"start": [], "end": []})).mark_rect(opacity=0)
    )

    xfmt, xticks = _gs_time_format(
        [d for d, _ in left_series] + [d for d, _ in right_series])

    ll = (
        alt.Chart(ldf)
        .mark_line(strokeWidth=2, interpolate="monotone", color=p.positive)
        .encode(
            x=alt.X("date:T", axis=alt.Axis(title=None, format=xfmt,
                                            tickCount=xticks,
                                            labelColor=p.muted, gridColor=p.grid)),
            y=alt.Y("v:Q", axis=alt.Axis(title=left_label, titleColor=p.muted,
                                         labelColor=p.muted, gridColor=p.grid),
                    scale=alt.Scale(nice=True, padding=0.05, zero=False,
                                    reverse=left_reverse)),
            tooltip=[alt.Tooltip("date:T", title=left_label, format="%b %Y"),
                     alt.Tooltip("v:Q", title=left_label, format=".2f")],
        )
    )
    rl = (
        alt.Chart(rdf)
        .mark_line(strokeWidth=2, interpolate="monotone", color=p.negative,
                   strokeDash=[4, 3])
        .encode(
            x=alt.X("date:T", axis=alt.Axis(title=None, format=xfmt,
                                            tickCount=xticks,
                                            gridColor="transparent")),
            y=alt.Y("v:Q",
                    axis=alt.Axis(title=right_label, titleColor=p.muted,
                                  labelColor=p.muted, orient="right",
                                  gridColor="transparent"),
                    scale=alt.Scale(zero=False, nice=True, padding=0.1)),
            tooltip=[alt.Tooltip("date:T", title=right_label, format="%b %Y"),
                     alt.Tooltip("v:Q", title=right_label, format=".2f")],
        )
    )
    return (
        alt.layer(bands, ll, rl)
        .resolve_scale(y="independent")
        .properties(title=vintage_title(title, vintage, p),
                    height=height, width="container")
        .configure_view(stroke="transparent")
        .configure_axis(**{k: v for k, v in _base(p)["config"]["axis"].items()})
    )


def _gs_bar(series: list[tuple[date, float]], title: str, ylabel: str,
            p: Palette, height: int,
            vintage: "Vintage | None" = None) -> alt.LayerChart:
    """Bar chart — positive bars blue, negative red (for net job gains)."""
    df = pd.DataFrame(series, columns=["date", "v"]).dropna()
    df["color"] = df["v"].apply(lambda v: p.positive if v >= 0 else p.negative)
    xfmt, xticks = _gs_time_format(list(df["date"]))
    df = _midday(df, "date")
    bars = (
        alt.Chart(df)
        .mark_bar(strokeWidth=0, binSpacing=0)
        .encode(
            x=alt.X("date:T", timeUnit="yearmonth",
                    axis=alt.Axis(title=None, format=xfmt,
                                  tickCount=xticks, labelColor=p.muted,
                                  gridColor=p.grid)),
            y=alt.Y("v:Q", axis=alt.Axis(title=ylabel, titleColor=p.muted,
                                         labelColor=p.muted, gridColor=p.grid),
                    scale=alt.Scale(nice=True, padding=0.05)),
            color=alt.Color("color:N", scale=None, legend=None),
            tooltip=[
                alt.Tooltip("date:T", title="Month", format="%b %Y"),
                alt.Tooltip("v:Q", title=ylabel, format=",.0f"),
            ],
        )
    )
    return (
        bars
        .properties(title=vintage_title(title, vintage, p),
                    height=height, width="container")
        .configure_view(stroke="transparent")
        .configure_axis(**{k: v for k, v in _base(p)["config"]["axis"].items()})
    )


_SLACK_MORE = "#bf5a67"        # red: more slack
_SLACK_LESS = "#537bb9"        # blue: less slack
_SLACK_MORE_DARK = "#a8414f"   # the source's own tone
_SLACK_LESS_DARK = "#33507d"   # the source's own tone

_SLACK_GAMMA = 0.75


def _slack_targets(p: Palette) -> tuple[str, str]:
    """(more-slack, less-slack) fills at full saturation, for this theme."""
    if p.mode == "dark":
        return _SLACK_MORE_DARK, _SLACK_LESS_DARK
    return _SLACK_MORE, _SLACK_LESS


def slack_heat_fill(pct: float, p: Palette) -> str:
    """Diverging fill for a slack percentile: 0 red, 50 neutral, 100 blue."""
    more, less = _slack_targets(p)
    t = min(1.0, abs(pct - 50.0) / 50.0) ** _SLACK_GAMMA
    return _lerp_hex(p.surface, less if pct >= 50.0 else more, t)


#: How far a nowcast cell's fill is washed toward the page: the same hue as the
#: print it stands in for, at a little over half the weight.
_NOWCAST_WASH = 0.42


def labor_slack_heatmap(heat: "labor.Heatmap", p: Palette,
                        awaiting: dict[str, str] | None = None) -> str:
    """The slack heatmap as HTML, matching the source grid's layout.

    A nowcast cell is washed, italic and ringed with a dashed rule inside its
    edge; its column head is underlined dashed. `awaiting` names the release
    each estimated row waits on, for the cell's hover."""
    if not heat.rows:
        return ""

    def esc(s: str) -> str:
        return (s.replace("&", "&amp;").replace("<", "&lt;")
                .replace(">", "&gt;").replace('"', "&quot;").replace("'", "&#39;"))

    pencil_months = {c.month for r in heat.rows for c in r.cells if c.estimated}
    pencil_head = " est' title='provisional: the dashed cells are nowcasts"
    head = "".join(
        f"<th class='h{pencil_head if m in pencil_months else ''}'>"
        f"{m.strftime('%b')}<br><span class='yr'>{m.strftime('%y')}</span></th>"
        for m in heat.months)

    body: list[str] = []
    for row in heat.rows:
        ind = row.indicator
        mark = ("<span class='approx' title='approximated \u2014 not an exact "
                "match for the source row'>~</span>") if ind.approximate else ""
        cells: list[str] = []
        for cell in row.cells:
            if cell.pct is None:
                cells.append("<td class='c na'></td>")
                continue
            if cell.estimated:
                fill = _lerp_hex(slack_heat_fill(cell.pct, p), p.surface, _NOWCAST_WASH)
                lo, hi = cell.band or (cell.pct, cell.pct)
                what = ("NOWCAST, the survey before it carried" if cell.estimate.carried
                        else "NOWCAST")
                tip = (f"{ind.label} \u00b7 {cell.month:%b %Y}: {what} "
                       f"\u2248{cell.pct:.0f}th percentile, likely {lo:.0f}\u2013{hi:.0f}"
                       f" \u00b7 estimate {cell.value:,.2f}")
                waits = (awaiting or {}).get(ind.key)
                tip += f" \u00b7 awaiting {waits}" if waits else " \u00b7 not yet published"
                cells.append(f"<td class='c est' title='{esc(tip)}' "
                             f"style='background:{fill};color:{p.ink}'>{cell.pct:.0f}</td>")
                continue
            fill = slack_heat_fill(cell.pct, p)
            tip = (f"{ind.label} · {cell.month.strftime('%b %Y')}: "
                   f"{cell.pct:.0f}th percentile"
                   f" ({'less' if cell.pct >= 50 else 'more'} slack than "
                   f"{cell.pct if cell.pct >= 50 else 100 - cell.pct:.0f}% of "
                   f"months since {labor.BASE_START.year})")
            if cell.value is not None:
                tip += f" · value {cell.value:,.2f}"
            cells.append(
                f"<td class='c' title='{esc(tip)}' "
                f"style='background:{fill};color:{p.ink}'>"
                f"{cell.pct:.0f}</td>")
        body.append(f"<tr><td class='nm'>{esc(ind.label)}{mark}</td>"
                    f"{''.join(cells)}</tr>")

    more, less = _slack_targets(p)
    stops = "".join(
        f"<span class='g' style='background:{slack_heat_fill(v, p)}'></span>"
        for v in range(0, 101, 5))
    pencil = ("<span class='gx'><span class='sw'></span>dashed = nowcast, "
              "awaiting its print</span>") if pencil_months else ""
    legend = (
        f"<div class='fomc-heatmap-legend'>"
        f"<span class='gl'>more slack</span>{stops}"
        f"<span class='gl'>less slack</span>"
        f"<span class='gt'>&nbsp;· percentile against each series' own history "
        f"since {labor.BASE_START.year} · blank = not yet published</span>{pencil}</div>")

    return (f"<div class='fomc-scroll'><table class='fomc-slackmap'>"
            f"<thead><tr><th class='nm'></th>{head}</tr></thead>"
            f"<tbody>{''.join(body)}</tbody></table></div>{legend}")


# ------------------------------------------ labour diffusion by channel (Labour tab)

#: One hue per channel from the first seven slots of the house categorical ramp
#: (positive and accent are slots 1 and 3). Each channel keeps the hue it had
#: before Stated demand split out of Hiring, which took slot 7, violet. In
#: stacking order -- blue, orange, violet, aqua, yellow, magenta, green -- the
#: set validates as adjacent pairs against both page surfaces: worst CVD dE
#: 9.1 light / 8.4 dark, normal-vision 19.6 / 19.3. Aqua, yellow and magenta
#: sit under 3:1 on the light page, so every value is also printed in the
#: readout and the hover rather than left to the colour.
_CHANNEL_COLOURS = {
    "light": {"firing": "#2a78d6", "hiring": "#eb6834", "demand": "#4a3aa7",
              "employment": "#1baf7a", "confidence": "#eda100",
              "participation": "#e87ba4", "slack": "#008300"},
    "dark": {"firing": "#3987e5", "hiring": "#d95926", "demand": "#9085e9",
             "employment": "#199e70", "confidence": "#c98500",
             "participation": "#d55181", "slack": "#008300"},
}
#: Each channel's colour as TYPE (readout, panel titles, subtitle): the same
#: hue stepped until it clears 4.5:1 on that mode's page. The mark colours
#: are tuned for fills and several are too pale, or on black too dark, to read.
_CHANNEL_INK = {
    "light": {"firing": "#1f64bd", "hiring": "#b84a1c", "demand": "#4a3aa7",
              "employment": "#0e7a54", "confidence": "#8a5e00",
              "participation": "#b8446f", "slack": "#008300"},
    "dark": {"firing": "#3987e5", "hiring": "#d95926", "demand": "#9085e9",
             "employment": "#199e70", "confidence": "#c98500",
             "participation": "#d55181", "slack": "#2fa82f"},
}

#: The page's sub-heading names both charts, so each figure opens on its colour
#: key alone: one line for the bars, the panel titles for the breadth grid.
_CHANNEL_TOP = 56
_CHANNEL_BREADTH_TOP = 30
#: Past this many months a 2px surface seam between segments eats the bar.
_CHANNEL_SEAM_MONTHS = 120

_BASIS_SHORT = {"yoy": "y/y", "mom": "m/m"}


def channel_colours(p: Palette) -> dict[str, str]:
    return _CHANNEL_COLOURS["dark" if p.mode == "dark" else "light"]


def channel_ink(p: Palette) -> dict[str, str]:
    return _CHANNEL_INK["dark" if p.mode == "dark" else "light"]


def _in_window(points, window_start: date | None):
    return [pt for pt in points if window_start is None or pt.when >= window_start]


def _recession_rects(fig: go.Figure, recessions, lo: date, hi: date, **where) -> None:
    """Technical-recession months as grey bands, clipped to the plotted span."""
    rdf = _gs_rec_bands(recessions or [])
    for start, end in zip(rdf.get("start", []), rdf.get("end", [])):
        s, e = max(start.date(), lo), min(end.date(), hi)
        if s < e:
            fig.add_vrect(x0=s, x1=e, fillcolor="#7f7f7f", opacity=0.12,
                          line_width=0, layer="below", **where)


_NBSP = " "
_HOVER_LABEL_W = max(len(i.label) for i in labor.INDICATORS)


def _hover_num(v: float | None) -> str:
    """Two decimals throughout; claims-sized levels in thousands so the column
    stays narrow (202,750 -> 202.75k)."""
    if v is None:
        return "—"
    return f"{v / 1000:,.2f}k" if abs(v) >= 10_000 else f"{v:,.2f}"


def _pad(text: str, width: int, right: bool = False) -> str:
    """Pad with non-breaking spaces, which a hover label does not collapse."""
    fill = _NBSP * max(0, width - len(text))
    return fill + text if right else text + fill


def _channel_hover(pt, ch, basis: str, p: Palette, ink: dict[str, str]) -> str:
    """One bar segment's hover card: the channel's reading, then each indicator
    in it -- its share of the bar, which way it moved in each averaged month,
    and its latest value against the one it is compared with."""
    arrow = {1.0: (p.positive, "▲"), 0.5: (p.muted, "·"), 0.0: (p.negative, "▼"),
             None: (p.muted, _NBSP)}

    def mark(v: float | None, estimated: bool) -> tuple[str, str]:
        # A nowcast votes its odds of having tightened, drawn hollow: the
        # arrow it is leaning to, not a print.
        if not estimated or v is None:
            return arrow[v]
        return ((p.positive, "△") if v > 0.55 else (p.negative, "▽") if v < 0.45
                else (p.muted, "◦"))

    vs = "yr ago" if basis == "yoy" else "mth ago"
    breadth = pt.breadth[ch.key]
    muted = f"<span style='color:{p.muted}'>"
    lines = [
        f"<span style='color:{ink[ch.key]}'><b>{html.escape(ch.label)}</b></span>"
        f"{_NBSP * 2}<b>{pt.contribution[ch.key]:+.2f} pp</b>",
        f"{muted}{pt.when:%b %Y}{' nowcast' if pt.provisional else ''}"
        f" · {_BASIS_SHORT[basis]} · {labor.DIFFUSION_SMOOTH}-mo avg"
        f" · breadth {'—' if breadth is None else f'{breadth:.2f}%'}"
        f" of {pt.reporting[ch.key]}</span>",
        f"{muted}{_pad('', _HOVER_LABEL_W)}{_pad('pp', 7, right=True)}{_NBSP * 2}"
        + _NBSP.join(f"{m:%b}" for m in pt.months) + f"{_NBSP * 2}latest vs {vs}</span>",
    ]
    pencilled = False
    for key in ch.members:
        comp = pt.components[key]
        flags = comp.estimated or (False,) * len(comp.votes)
        marks = _NBSP.join(
            f"<span style='color:{c}'>{_NBSP}{g}{_NBSP}</span>"
            for c, g in (mark(v, e) for v, e in zip(comp.votes, flags)))
        now = _hover_num(comp.now)
        if flags and flags[-1]:
            pencilled, now = True, f"≈{now}"
        lines.append(
            f"{html.escape(_pad(labor.BY_KEY[key].label, _HOVER_LABEL_W))}"
            f"{_pad(f'{comp.contribution:+.2f}', 7, right=True)}{_NBSP * 2}{marks}{_NBSP * 2}"
            f"{now} {muted}vs</span> {_hover_num(comp.prior)}")
    if pencilled:
        lines.append(f"{muted}△ ▽ hollow = nowcast, leaning that way; it votes its odds</span>")
    return "<br>".join(lines)


def labor_channels(points, p: Palette, basis: str = "yoy", height: int = 430,
                   window_start: date | None = None,
                   recessions: "list[tuple[date, float]] | None" = None,
                   vintage: "Vintage | None" = None) -> go.Figure:
    """The diffusion index split into its channels: bars from the 50 line that
    add up, month by month, to the headline drawn over them."""
    fig = go.Figure()
    pts = _in_window(points, window_start)
    if not pts:
        return _consumer_empty(fig, "No diffusion history in this window", p, height)

    colours, ink = channel_colours(p), channel_ink(p)
    whens = [pt.when for pt in pts]
    seam = len(pts) <= _CHANNEL_SEAM_MONTHS
    # A provisional month's bars are hatched: the colours hold, the stripes say
    # part of the bar is a nowcast's expected vote.
    hatch = dict(shape=["/" if pt.provisional else "" for pt in pts], fillmode="overlay",
                 fgcolor=p.surface, size=5, solidity=0.38)
    for ch in labor.CHANNELS:
        fig.add_trace(go.Bar(
            x=whens, y=[pt.contribution[ch.key] for pt in pts], name=ch.label,
            marker=dict(color=colours[ch.key], pattern=hatch,
                        line=dict(color=p.surface, width=1.0 if seam else 0)),
            hovertext=[_channel_hover(pt, ch, basis, p, ink) for pt in pts],
            hovertemplate="%{hovertext}<extra></extra>",
            hoverlabel=dict(bordercolor=colours[ch.key])))
    # Straight segments, not a spline: the line is the sum of the bars, and a
    # spline would overshoot their net between months. Into a provisional
    # month it runs dotted, from the last complete one.
    template = ("<b>Headline  %{customdata[0]:.2f}% tightening</b><br>"
                "<span style='color:" + p.muted + "'>%{x|%b %Y}%{customdata[3]} · "
                f"{_BASIS_SHORT[basis]} · {labor.DIFFUSION_SMOOTH}-mo avg · "
                "%{customdata[1]:+.2f} pp from 50 · n = %{customdata[2]}</span>"
                "<extra></extra>")
    printed = [pt for pt in pts if not pt.provisional]
    pencil = [pt for pt in pts if pt.provisional]
    if pencil and printed:
        pencil = [printed[-1]] + pencil
    for run, dash in ((printed, "solid"), (pencil, "dot")):
        if not run:
            continue
        fig.add_trace(go.Scatter(
            x=[pt.when for pt in run], y=[pt.share - 50.0 for pt in run], name="Headline",
            mode="lines", line=dict(color=p.ink, width=2.2, dash=dash),
            showlegend=dash == "solid" or not printed,
            customdata=[[pt.share, pt.share - 50.0, pt.n,
                         " nowcast" if pt.provisional else ""] for pt in run],
            hovertemplate=template, hoverlabel=dict(bordercolor=p.ink)))

    # Symmetric about 50 so a bar's length reads the same above and below; the
    # ticks are labelled as the share itself, the bars as distance from 50.
    ups = [sum(v for v in pt.contribution.values() if v > 0) for pt in pts]
    downs = [sum(v for v in pt.contribution.values() if v < 0) for pt in pts]
    reach = max([abs(v) for v in ups + downs] + [abs(pt.share - 50) for pt in pts] + [10.0])
    top = min(50.0, 10.0 * math.ceil(reach / 10.0 + 0.05))
    step = 10 if top <= 30 else 25
    ticks = [v for v in range(-50, 51, step) if abs(v) <= top]

    lo, hi = min(whens), max(whens)
    _recession_rects(fig, recessions, lo, hi)
    latest = pts[-1]
    # A provisional month says so once, in the heading: the readout column is
    # sized to its labels and has no room for a mark on every value.
    est = "≈ " if latest.provisional else ""
    _readout(fig, f"{est}{latest.when:%b %Y} · {_BASIS_SHORT[basis]}",
             [("Headline", f"{latest.share:.0f}%", p.ink)]
             + [(ch.label, f"{latest.contribution[ch.key]:+.1f}", ink[ch.key])
                for ch in labor.CHANNELS], p)

    names = "  ·  ".join(f'<span style="color:{ink[ch.key]}"><b>{html.escape(ch.label)}</b></span>'
                         for ch in labor.CHANNELS)
    pencil_key = "  ·  hatched = nowcast month" if latest.provisional else ""
    title = dict(text=(f"{names}<br><span style='color:{p.muted};font-size:11px'>"
                       f"Net contribution, pp from 50  ·  line = headline{pencil_key}</span>"),
                 x=0.0, xanchor="left", y=1.0, yanchor="top", pad=dict(t=6),
                 font=dict(size=12, color=p.ink_secondary))
    estimated = sum(1 for c in latest.components.values() if c.estimated and c.estimated[-1])
    data_line = (f"Latest data: {latest.when:%B %Y}, provisional ({estimated} of {latest.n} "
                 "nowcast)" if latest.provisional else
                 f"Latest data: {latest.when:%B %Y}  ·  {latest.n} indicators reporting")
    bottom = _footer(fig, [f"{data_line}  ·  {labor.DIFFUSION_SMOOTH}-month average  ·  "
                           "Shading: technical recessions (two falling GDP quarters)  ·  Source: ABS, RBA, NAB",
                           vintage.line if vintage else ""], p)
    _monthly_frame(fig, p, height, whens, title, bottom, "d", top=_CHANNEL_TOP)
    # One card per segment, not one per month: the card is the breakdown of the
    # channel under the pointer. The number face keeps its columns aligned.
    fig.update_layout(barmode="relative", bargap=0.18 if seam else 0.0,
                      hovermode="closest",
                      hoverlabel=dict(bgcolor=p.surface, font=dict(family=FONT_NUM, size=11,
                                                                    color=p.ink),
                                      align="left"))
    fig.update_yaxes(range=[-top, top], tickvals=ticks,
                     ticktext=[f"{50 + v:.0f}" for v in ticks], ticksuffix="")
    return fig


def labor_channel_breadth(points, p: Palette, height: int = 360,
                          window_start: date | None = None,
                          recessions: "list[tuple[date, float]] | None" = None,
                          ) -> go.Figure:
    """Each channel's own diffusion, 0-100: the other factor in its bar.

    The bars are weight x breadth, and the weight is only how many indicators a
    channel holds. These panels take the weight out, so eight Slack series
    moving a little are not mistaken for two Participation series moving hard.
    """
    from plotly.subplots import make_subplots

    pts = _in_window(points, window_start)
    if not pts:
        return _consumer_empty(go.Figure(), "No diffusion history in this window", p, height)
    colours, ink = channel_colours(p), channel_ink(p)
    whens = [pt.when for pt in pts]
    latest = pts[-1]

    def panel_title(ch) -> str:
        # Name and latest value only: four panels a row leave no room for more,
        # and each channel's series count is in the section's ? popover.
        b = latest.breadth[ch.key]
        tail = f"{'≈' if latest.provisional else ''}{b:.0f}%" if b is not None else "—"
        return (f'<span style="color:{ink[ch.key]}"><b>{html.escape(ch.label)}</b></span>'
                f'<span style="color:{p.muted}">  ·  </span><b>{tail}</b>')

    cols = 4
    fig = make_subplots(rows=math.ceil(len(labor.CHANNELS) / cols), cols=cols,
                        subplot_titles=[panel_title(ch) for ch in labor.CHANNELS],
                        shared_xaxes=True, shared_yaxes=True,
                        horizontal_spacing=0.03, vertical_spacing=0.2)
    lo, hi = min(whens), max(whens)
    for i, ch in enumerate(labor.CHANNELS):
        r, c = i // cols + 1, i % cols + 1
        have = [pt for pt in pts if pt.breadth[ch.key] is not None]
        printed = [pt for pt in have if not pt.provisional]
        xs, ys = _with_gaps([(pt.when, pt.breadth[ch.key]) for pt in printed])
        fig.add_trace(go.Scatter(
            x=xs, y=ys, mode="lines", name=ch.label, connectgaps=False,
            line=dict(color=colours[ch.key], width=2),
            hovertemplate=f"{ch.label}: %{{y:.2f}}% tightening<extra></extra>"),
            row=r, col=c)
        # Into a provisional month: dotted, from the last complete one.
        pencil = [pt for pt in have if pt.provisional]
        if pencil and printed:
            run = [printed[-1]] + pencil
            fig.add_trace(go.Scatter(
                x=[pt.when for pt in run], y=[pt.breadth[ch.key] for pt in run],
                mode="lines", name=f"{ch.label} (nowcast)",
                line=dict(color=colours[ch.key], width=2, dash="dot"),
                hovertemplate=f"{ch.label}: %{{y:.2f}}% tightening, nowcast<extra></extra>"),
                row=r, col=c)
        fig.add_hline(y=50, line=dict(color=p.baseline, width=1, dash="dot"),
                      row=r, col=c)
        _recession_rects(fig, recessions, lo, hi, row=r, col=c)
    # Panel titles are annotations make_subplots centres; set them flush left
    # over their own panel, the way the page's headings sit.
    for i, ann in enumerate(fig.layout.annotations[:len(labor.CHANNELS)]):
        axis = fig.layout["xaxis" if i == 0 else f"xaxis{i + 1}"]
        ann.update(x=axis.domain[0], xanchor="left", font=dict(size=12, color=p.ink))
    fig.update_layout(
        height=height,
        paper_bgcolor=p.surface, plot_bgcolor=p.plane, font=dict(color=p.ink, size=11),
        margin=dict(l=44, r=16, t=_CHANNEL_BREADTH_TOP, b=34),
        showlegend=False, hovermode="x unified")
    xfmt, xdtick = _monthly_ticks((hi - lo).days)
    fig.update_xaxes(type="date", tickformat=xfmt, dtick=xdtick, hoverformat="%b %Y",
                     showgrid=False, tickfont=dict(size=10),
                     range=[lo - timedelta(days=20), hi + timedelta(days=20)])
    fig.update_yaxes(range=[0, 100], tickvals=[0, 50, 100], gridcolor=p.grid,
                     zeroline=False, tickfont=dict(size=10))
    return fig


# ---------------------------------------------------------------------------
# Labour market grid, employment by component, WPI heatmap (AU twins)
# ---------------------------------------------------------------------------

def au_unemployment_chart(data, p: Palette, height: int = 220,
                          vintage: "Vintage | None" = None) -> alt.LayerChart:
    return _gs_line(data.get("UR", []), "Unemployment Rate", "Percent",
                    data.get("RECESSION", []), p, height, vintage=vintage)


def au_participation_chart(data, p: Palette, height: int = 220,
                           vintage: "Vintage | None" = None) -> alt.LayerChart:
    return _gs_line(data.get("PR", []), "Labour Force Participation Rate", "Percent",
                    data.get("RECESSION", []), p, height, vintage=vintage)


def au_emratio_chart(data, p: Palette, height: int = 220,
                     vintage: "Vintage | None" = None) -> alt.LayerChart:
    return _gs_line(data.get("EPOP", []), "Employment-to-Population Ratio", "Percent",
                    data.get("RECESSION", []), p, height, vintage=vintage)


def au_jwgap_chart(data, p: Palette, height: int = 220) -> alt.LayerChart:
    return _gs_line(data.get("JWGAP", []), "Jobs-Workers Gap*", "Percent of labour force",
                    data.get("RECESSION", []), p, height, show_title=False)


def au_job_loss_switching_chart(data, p: Palette, height: int = 220,
                                vintage: "Vintage | None" = None) -> alt.LayerChart:
    """The US layoffs-and-quits pair, from what Australia publishes: the
    employed-to-unemployed flow rate and the job-switching proxy."""
    return _gs_dual_line(left_series=data.get("JOB_LOSS", []),
                         right_series=data.get("SWITCHING", []),
                         title="Job Loss Rate & Job Switching",
                         left_label="Emp to unemp, % of employed",
                         right_label="Under a year in job, %",
                         rec=data.get("RECESSION", []), p=p, height=height, vintage=vintage)


def au_employment_change_chart(data, p: Palette, height: int = 220,
                               vintage: "Vintage | None" = None,
                               since: date | None = None) -> alt.LayerChart:
    # No fixed start of its own: the caller clips to the tab's history window,
    # and a 2023 floor here left the bars two years short of the chart beside it.
    series = [(d, v) for d, v in data.get("EMP_CHANGE_3MA", []) if since is None or d >= since]
    return _gs_bar(series, "Net Employment Gains", "Thousands (3m avg)", p, height,
                   vintage=vintage)


def _clip_window(series, window_start: date | None):
    if window_start is None:
        return list(series or [])
    return [(d, v) for d, v in (series or []) if d >= window_start]


def employment_components_chart(comp: dict, p: Palette, height: int = 380,
                                window_start: date | None = None,
                                recessions: list | None = None) -> alt.LayerChart:
    """Quarterly change in filled jobs ('000) by component, stacked, with the
    total and the market sector as lines -- the US payrolls-by-component chart
    on the ABS Labour Account."""
    from core import jobs_wages as jw
    colour = {"market": p.positive, "health_ed": p.accent, "public_admin": p.muted}
    bar_rows = []
    for order, (key, label) in enumerate(jw.COMPONENTS):
        for d, v in _clip_window(comp.get(key, []), window_start):
            bar_rows.append({"date": d, "v": v, "component": label, "colour": colour[key],
                             "order": order})
    bdf = pd.DataFrame(bar_rows)
    line_rows = []
    for key, label, ink, dash in (("total", "Total filled jobs", p.ink, [0]),
                                  ("market", "Market sector", p.negative, [4, 3])):
        for d, v in _clip_window(comp.get(key, []), window_start):
            line_rows.append({"date": d, "v": v, "line": label, "colour": ink, "dash": dash})
    ldf = pd.DataFrame(line_rows)
    bdf, ldf = _midday(bdf, "date"), _midday(ldf, "date")
    xfmt, xticks = _gs_time_format(list(bdf["date"]) + list(ldf["date"])
                                   if not (bdf.empty and ldf.empty) else [])
    y = alt.Y("v:Q", axis=alt.Axis(title="Quarterly change ('000 jobs)", format=",.0f",
                                   titleColor=p.muted, labelColor=p.muted, gridColor=p.grid),
              scale=alt.Scale(nice=True))
    x = alt.X("date:T", timeUnit="yearquarter",
              axis=alt.Axis(title=None, format=xfmt, tickCount=xticks, labelColor=p.muted,
                            gridColor=p.grid))
    layers = []
    rdf = _gs_rec_bands(_clip_window(recessions or [], window_start))
    if not rdf.empty:
        layers.append(alt.Chart(rdf).mark_rect(opacity=0.12, color="#7f7f7f")
                      .encode(x="start:T", x2="end:T"))
    if not bdf.empty:
        layers.append(alt.Chart(bdf).mark_bar(strokeWidth=0, binSpacing=1).encode(
            x=x, y=y, color=alt.Color("colour:N", scale=None), order=alt.Order("order:Q"),
            tooltip=[alt.Tooltip("date:T", title="Quarter", format="%b %Y"),
                     alt.Tooltip("component:N", title="Component"),
                     alt.Tooltip("v:Q", title="Change ('000)", format=",.1f")]))
    if not ldf.empty:
        layers.append(alt.Chart(ldf).mark_line(strokeWidth=2.5, interpolate="monotone").encode(
            x=alt.X("date:T", timeUnit="yearquarter", bandPosition=0.5,
                    axis=alt.Axis(title=None, format=xfmt, tickCount=xticks)),
            y=y, color=alt.Color("colour:N", scale=None),
            strokeDash=alt.StrokeDash("dash:N", scale=None),
            tooltip=[alt.Tooltip("date:T", title="Quarter", format="%b %Y"),
                     alt.Tooltip("line:N", title="Series"),
                     alt.Tooltip("v:Q", title="Change ('000)", format=",.1f")]))
    return (alt.layer(*layers).properties(height=height, width="container")
            .configure_view(stroke="transparent")
            .configure_axis(**{k: v for k, v in _base(p)["config"]["axis"].items()}))


def _esc_html(s: str) -> str:
    return (s.replace("&", "&amp;").replace("<", "&lt;")
            .replace(">", "&gt;").replace('"', "&quot;"))


def _quarter_label(d: date) -> str:
    return f"{['Mar', 'Jun', 'Sep', 'Dec'][(d.month - 1) // 3]}-{d:%y}"


def wpi_heatmap_table(wpi: dict, shares: dict, p: Palette) -> str:
    """WPI year-ended growth by industry, the latest eight quarters newest first,
    each row coloured on its own scale (row min deep red -> row max dark green),
    as the US sector wage heatmap colours AHE."""
    from core import jobs_wages as jw
    anchor = [d for d, _ in wpi.get("7|TOT", [])]
    if not anchor:
        return ""
    cols = anchor[-jw.HEATMAP_QUARTERS:][::-1]
    head = "".join(f"<th class='h'>{_quarter_label(d)}</th>" for d in cols)
    body = []
    for row in jw.WAGE_ROWS:
        yoy = dict(wpi.get(row.key, []))
        live = [v for v in (yoy.get(d) for d in cols) if v is not None]
        if not live:
            continue
        vmin, vmax = min(live), max(live)
        share = shares.get(row.jobs_key) if row.jobs_key else None
        cls = "agg" if row.level < 2 else ""
        share_td = (f"<td class='sh {cls}'>{share:.0f}%</td>" if share is not None
                    else f"<td class='sh {cls}'>—</td>")
        indent = "&nbsp;&nbsp;" * row.level
        cells = []
        for i, d in enumerate(cols):
            v = yoy.get(d)
            if v is None:
                cells.append("<td class='c na'>—</td>")
                continue
            t = 0.5 if vmax == vmin else (v - vmin) / (vmax - vmin)
            fill = _heat_colour(t)
            tip = f"{_esc_html(row.label)} · {_quarter_label(d)}: {v:.1f}% y/y"
            bold = " bold" if i == 0 else ""
            cells.append(f"<td class='c{bold}' title='{tip}' "
                         f"style='background:{fill};color:{_readable_ink(fill)}'>{v:.1f}</td>")
        body.append(f"<tr>{share_td}<td class='nm {cls}'>{indent}{_esc_html(row.label)}</td>"
                    f"{''.join(cells)}</tr>")
    stops = "".join(f"<span class='g' style='background:{_heat_colour(t)}'></span>"
                    for t in (i / 16 for i in range(17)))
    legend = ("<div class='fomc-heatmap-legend'><span class='gl'>low</span>" + stops
              + "<span class='gl'>high</span><span class='gt'>&nbsp;· colour scaled within "
                "each row (row min → row max)</span></div>")
    return ("<div class='fomc-scroll'><table class='fomc-heatmap'><thead><tr>"
            "<th class='sh'>share of jobs</th>"
            f"<th class='nm'>Industry</th>{head}</tr></thead>"
            f"<tbody>{''.join(body)}</tbody></table></div>{legend}")
