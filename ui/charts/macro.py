"""Macro tab charts and the kill-criteria sparkline."""

from __future__ import annotations

from datetime import date

import altair as alt
import pandas as pd

from ..theme import Palette
from .common import (
    LINE_WIDTH,
    _apply,
    _gs_rec_bands,
    _midday,
    _quarter_start,
)


def sparkline(observations, threshold: float | None, triggered: bool,
              p: Palette, height: int = 80) -> alt.LayerChart:
    """Single-series line with an optional threshold rule."""
    df = pd.DataFrame([{"date": o.date, "value": o.value} for o in observations])
    colour = p.critical if triggered else p.ink_secondary

    line = (
        alt.Chart(df).mark_line(strokeWidth=LINE_WIDTH)
        .encode(
            x=alt.X("date:T", axis=alt.Axis(title=None, format="%b %y", tickCount=4)),
            # "~g": a series that sits flat on zero (the AONIA gap) gave Vega an
            # empty domain, and its default format printed "0.000000".
            y=alt.Y("value:Q", axis=alt.Axis(title=None, format="~g"),
                    scale=alt.Scale(zero=False)),
            color=alt.value(colour),
            tooltip=[alt.Tooltip("date:T", title="date"),
                     alt.Tooltip("value:Q", format=".2f", title="value")],
        )
    )
    layers = [line]
    if threshold is not None:
        rule = alt.Chart(pd.DataFrame({"y": [threshold]})).mark_rule(
            color=p.critical, strokeWidth=1, strokeDash=[4, 3]).encode(y="y:Q")
        layers.append(rule)
    return _apply(alt.layer(*layers), p, height)


# ---------------------------------------------------------------------------
# Macro dashboard  (Westpac CIO "Australian Macroeconomic Indicators")
# ---------------------------------------------------------------------------
# One fixed colour per group, reused by the dot table and the momentum bars so
# a group reads the same in both. Blue->red is the app's diverging pair; the
# other three are desaturated neutrals so the eye groups by row block, not hue.
MACRO_GROUP_ORDER = ("Labour Market", "Inflation", "Housing", "Consumer",
                     "Cyclical Economic Indicators")


def _macro_group_colours(p: Palette) -> dict[str, str]:
    return {
        "Labour Market": p.positive,
        "Inflation": p.negative,
        "Housing": p.accent,
        "Consumer": p.warning,
        "Cyclical Economic Indicators": p.ink_secondary,
    }


def _macro_time_format(dates: list[date]) -> tuple[str, int]:
    if not dates:
        return "%Y", 6
    return ("%b %Y", 8) if (max(dates) - min(dates)).days <= 3 * 366 else ("%Y", 6)


#: One row of the Macro tab's table, px (C.table's 26.2px row) and its header.
#: The dot plot is drawn on the same grid so each dot sits beside its row.
MACRO_ROW_PX = 26.2
MACRO_HEAD_PX = 23.4


def macro_dots(readings, p: Palette, groups=None, total: float | None = None,
               tints: dict[str, str] | None = None) -> alt.LayerChart:
    """The 'Australian Macroeconomic Indicators' dot plot: every indicator as a
    z-score of its own 2000-2020 momentum distribution, on one axis.

    Drawn row for row beside the table: one band per table row, the group
    rows tinted as the table tints them and carrying the group's own z (a
    diamond), the Total last. A dumbbell per row where a live series carries
    history: the faint dot is the score three and six months ago, the filled
    dot is now, the rule between is the travel. Colour is the sign of the
    current score (blue = stronger than average, red = weaker).
    """
    by_group = {g.group: g for g in (groups or [])}
    tints = tints or {}
    order, rows, seg, heads = [], [], [], []
    group_order = list(dict.fromkeys(r.indicator.group for r in readings))
    for grp in group_order:
        key = f"g:{grp}"
        order.append(key)
        gz = by_group[grp].z if grp in by_group else None
        heads.append({"key": key, "tint": tints.get(grp, "rgba(137,135,129,0.10)"),
                      "z": gz, "label": grp,
                      "sign": "up" if (gz or 0) >= 0 else "down"})
        for r in readings:
            if r.indicator.group != grp:
                continue
            key = f"i:{r.indicator.label}"
            order.append(key)
            if not r.ok:
                continue
            rows.append({
                "key": key, "label": r.indicator.label, "group": grp, "z": r.z,
                "sign": "up" if r.z >= 0 else "down",
                "last": r.last, "mean": r.hist_mean,
                "as_of": r.as_of.isoformat() if r.as_of else "",
                "kind": "live" if r.live else "seed",
            })
            z3, z6 = r.z_prev
            if z3 is not None:
                seg.append({"key": key, "z": z6 if z6 is not None else z3,
                            "z2": r.z, "sign": rows[-1]["sign"]})
    order.append("t:Total")
    heads.append({"key": "t:Total", "tint": "rgba(0,0,0,0)", "z": total, "label": "Total",
                  "sign": "up" if (total or 0) >= 0 else "down"})
    plot_h = round(MACRO_ROW_PX * len(order))
    if not rows:
        return _apply(alt.layer(alt.Chart(pd.DataFrame({"x": []})).mark_point()), p, plot_h)
    df, sdf, hdf = pd.DataFrame(rows), pd.DataFrame(seg), pd.DataFrame(heads)

    zs = [abs(v) for v in list(df["z"]) + [h["z"] for h in heads if h["z"] is not None]]
    dom = max(2.5, min(4.5, max(zs) + 0.3))
    x_scale = alt.Scale(domain=[-dom, dom])
    sign_scale = alt.Scale(domain=["up", "down"], range=[p.positive, p.negative])
    # No row labels: the table beside names every row on the same line, and
    # repeating them here cost the plot its width in a half-width column.
    y_enc = alt.Y("key:N", sort=order, scale=alt.Scale(domain=order, paddingInner=0,
                                                         paddingOuter=0),
                  axis=None)
    x_enc = alt.X("z:Q", scale=x_scale, axis=alt.Axis(
        title="z vs 2000–2020   weaker ← → stronger",
        values=[-3, -2, -1, 0, 1, 2, 3]))

    layers = [
        alt.Chart(hdf).mark_rect().encode(y=y_enc, color=alt.Color("tint:N", scale=None)),
        alt.Chart(pd.DataFrame({"x": [0]})).mark_rule(
            color=p.baseline, strokeWidth=1).encode(x="x:Q"),
    ]
    if not sdf.empty:
        layers.append(alt.Chart(sdf).mark_rule(strokeWidth=2, opacity=0.4).encode(
            y=y_enc, x=alt.X("z:Q", scale=x_scale, title=None), x2="z2:Q",
            color=alt.Color("sign:N", scale=sign_scale, legend=None)))
        layers.append(alt.Chart(sdf).mark_point(
            filled=True, size=40, color=p.surface, strokeWidth=1.4).encode(
            y=y_enc, x=alt.X("z:Q", scale=x_scale, title=None),
            stroke=alt.Color("sign:N", scale=sign_scale, legend=None)))
    layers.append(alt.Chart(df).mark_point(
        filled=True, size=95, stroke=p.surface, strokeWidth=1.4).encode(
        y=y_enc, x=x_enc,
        color=alt.Color("sign:N", scale=sign_scale, legend=None),
        tooltip=[alt.Tooltip("label:N", title="indicator"),
                 alt.Tooltip("group:N", title="group"),
                 alt.Tooltip("z:Q", format="+.2f", title="z-score"),
                 alt.Tooltip("last:Q", format=".2f", title="latest transform"),
                 alt.Tooltip("mean:Q", format=".2f", title="2000–2020 mean"),
                 alt.Tooltip("as_of:N", title="as of"),
                 alt.Tooltip("kind:N", title="source")]))
    scored = hdf[hdf["z"].notna()]
    if not scored.empty:
        layers.append(alt.Chart(scored).mark_point(
            shape="diamond", filled=True, size=110, stroke=p.surface, strokeWidth=1.2).encode(
            y=y_enc, x=alt.X("z:Q", scale=x_scale, title=None),
            color=alt.Color("sign:N", scale=sign_scale, legend=None),
            tooltip=[alt.Tooltip("label:N", title="group"),
                     alt.Tooltip("z:Q", format="+.2f", title="mean z")]))
    # fit-x: the width follows the column, but the height is the PLOT's, so
    # each band is exactly one table row (a plain "fit" takes the axis and
    # padding out of the bands and the rows drift).
    chart = alt.layer(*layers).properties(
        padding={"top": MACRO_HEAD_PX, "bottom": 4, "left": 4, "right": 10},
        autosize=alt.AutoSizeParams(type="fit-x", contains="padding"))
    return _apply(chart, p, plot_h)


def macro_momentum(history, p: Palette, height: int = 340,
                   window_start: "date | None" = None,
                   recessions: "list[tuple[date, float]] | None" = None,
                   ) -> alt.LayerChart:
    """The 'Momentum Signal': each group's contribution to the Total as a
    stacked bar per quarter, with the Total itself as a line on top.

    The bars sum to the Total by construction -- each group contributes its
    members' mean z times its share of the reporting count -- so the line is
    never anything the stack does not already show; it is there so the aggregate
    reads at a glance without adding the segments by eye. Built only from
    indicators with a wired history, so a group with no free feed (Housing,
    currently) sits the chart out.
    """
    gcol = _macro_group_colours(p)
    rows, tot = [], []
    for pt in history:
        if window_start is not None and pt.month < window_start:
            continue
        for g, v in pt.contributions.items():
            rows.append({"month": pt.month, "group": g, "contrib": v})
        tot.append({"month": pt.month, "total": pt.total})
    if not rows:
        return _apply(alt.layer(alt.Chart(pd.DataFrame({"x": []})).mark_bar()),
                      p, height)
    df, tdf = pd.DataFrame(rows), pd.DataFrame(tot)
    # One bar per quarter, filling its quarter's band: the latest reading in
    # each quarter wins (the history pins a final point to the freshest month,
    # which would otherwise stack a second bar on that quarter).
    keep = set(tdf.groupby(tdf["month"].map(_quarter_start))["month"].max())
    df, tdf = df[df["month"].isin(keep)], tdf[tdf["month"].isin(keep)]

    xfmt, xticks = _macro_time_format(list(tdf["month"]))
    df, tdf = _midday(df, "month"), _midday(tdf, "month")
    axis = alt.Axis(title=None, format=xfmt, tickCount=xticks)
    x_enc = alt.X("month:T", timeUnit="yearquarter", axis=axis)
    x_mid = alt.X("month:T", timeUnit="yearquarter", bandPosition=0.5, axis=axis)
    present = [g for g in MACRO_GROUP_ORDER if g in set(df["group"])]
    grp_scale = alt.Scale(domain=present, range=[gcol[g] for g in present])

    bands = None
    if recessions:
        rec = [(d, v) for d, v in recessions if window_start is None or d >= window_start]
        rdf = _gs_rec_bands(rec)
        if not rdf.empty:
            bands = (alt.Chart(rdf).mark_rect(opacity=0.12, color="#7f7f7f")
                     .encode(x="start:T", x2="end:T"))

    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
        color=p.baseline, strokeWidth=1).encode(y="y:Q")
    bars = alt.Chart(df).mark_bar(width=alt.RelativeBandSize(0.82)).encode(
        x=x_enc,
        y=alt.Y("contrib:Q", stack="zero",
                axis=alt.Axis(title="group contribution to Total z", format="+.1f")),
        color=alt.Color("group:N", scale=grp_scale,
                        legend=alt.Legend(title=None, orient="bottom",
                                          direction="horizontal", labelFontSize=10)),
        order=alt.Order("group:N"),
        tooltip=[alt.Tooltip("month:T", title="data to", format="%b %Y"),
                 alt.Tooltip("group:N", title="group"),
                 alt.Tooltip("contrib:Q", format="+.2f", title="contribution")])
    line = alt.Chart(tdf).mark_line(strokeWidth=2, color=p.ink,
                                    interpolate="monotone").encode(
        x=x_mid, y="total:Q",
        tooltip=[alt.Tooltip("month:T", title="data to", format="%b %Y"),
                 alt.Tooltip("total:Q", format="+.2f", title="Total z")])
    layers = ([bands] if bands is not None else []) + [zero, bars, line]
    return _apply(alt.layer(*layers), p, height)
