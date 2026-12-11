"""Curve tab: the priced path, contract and spread histories, BBSW basis."""

from __future__ import annotations

import math
from datetime import date

import altair as alt
import pandas as pd

from ..theme import Palette
from .common import (
    BAR_RADIUS,
    LINE_WIDTH,
    POINT_SIZE,
    Vintage,
    _apply,
    _gs_time_format,
    _midday,
    _since,
    _time_axis,
    vintage_title,
)


def priced_path(steps, spot: float, p: Palette, height: int = 240) -> alt.LayerChart:
    """The market's own path: implied policy rate meeting by meeting.

    Step interpolation, because that is literally what the instrument is -- the
    rate holds flat between meetings and jumps on the effective date. Per-meeting
    steps are direct-labelled and coloured by sign; the line itself stays neutral
    so it never competes with the aqua "your estimate" rule used elsewhere.

    A step solved off a stale or ambiguous contract is drawn differently -- a
    dashed line into it and a hollow dot -- rather than with the same solid
    confidence as a clean read. The ladder table already flags these with "!"
    or "~"; the chart has to agree with it, not just the headline Terminal and
    Peak numbers, which already exclude these steps (see `StripPath.reliable_steps`).
    """
    rows = [{"x": "spot", "order": -1, "rate": spot, "step": 0.0,
             "cum": 0.0, "label": "", "reliable": True, "label_colour": "muted"}]
    for i, s in enumerate(steps):
        rows.append({
            "x": s.meeting.end.strftime("%b %y"), "order": i, "rate": s.r_after,
            "step": s.step_bp, "cum": s.cum_bp,
            "label": (f"{s.step_bp:+.0f}" if abs(s.step_bp) >= 0.5 else "")
                     + ("" if s.reliable else " !"),
            "reliable": s.reliable,
            # A nested alt.condition() (reliable ? sign-colour : muted) isn't
            # valid in this Altair version -- precompute the category instead,
            # same idiom as the "sign" field in ev_curve().
            "label_colour": ("positive" if s.step_bp >= 0 else "negative")
                            if s.reliable else "muted",
        })
    df = pd.DataFrame(rows)
    order = alt.SortField("order")

    # A single mark_line cannot switch stroke style partway through, so the
    # solid-to-dashed transition is two layers sharing one boundary row: solid
    # runs through the last reliable point, dashed picks up from there.
    last_reliable = df.loc[df["reliable"], "order"].max()
    solid_df = df[df["order"] <= last_reliable]
    dashed_df = df[df["order"] >= last_reliable]

    x_enc = alt.X("x:N", sort=order, axis=alt.Axis(title=None, labelAngle=-45))
    y_enc = alt.Y("rate:Q", axis=alt.Axis(title="implied policy rate (%)", format=".2f"),
                 scale=alt.Scale(zero=False, nice=True))

    solid_line = (
        alt.Chart(solid_df).mark_line(strokeWidth=LINE_WIDTH, interpolate="step-after")
        .encode(x=x_enc, y=y_enc, color=alt.value(p.ink_secondary))
    )
    layers = [solid_line]
    if len(dashed_df) > 1:
        layers.append(
            alt.Chart(dashed_df)
            .mark_line(strokeWidth=LINE_WIDTH, interpolate="step-after", strokeDash=[4, 3])
            .encode(x=alt.X("x:N", sort=order), y="rate:Q", color=alt.value(p.muted))
        )

    tooltip = [alt.Tooltip("x:N", title="meeting"),
               alt.Tooltip("rate:Q", format=".3f", title="rate after (%)"),
               alt.Tooltip("step:Q", format="+.1f", title="step (bp)"),
               alt.Tooltip("cum:Q", format="+.1f", title="cumulative (bp)"),
               alt.Tooltip("reliable:N", title="reliable")]

    reliable_df = df[df["reliable"]]
    layers.append(
        alt.Chart(reliable_df).mark_point(
            filled=True, size=POINT_SIZE - 20, stroke=p.surface, strokeWidth=1.5,
        ).encode(
            x=alt.X("x:N", sort=order), y="rate:Q",
            color=alt.condition(alt.datum.step >= 0, alt.value(p.positive), alt.value(p.negative)),
            tooltip=tooltip,
        )
    )
    unreliable_df = df[~df["reliable"]]
    if len(unreliable_df):
        layers.append(
            alt.Chart(unreliable_df).mark_point(
                filled=False, size=POINT_SIZE - 20, strokeWidth=1.5,
            ).encode(
                x=alt.X("x:N", sort=order), y="rate:Q",
                stroke=alt.condition(alt.datum.step >= 0, alt.value(p.positive), alt.value(p.negative)),
                tooltip=tooltip,
            )
        )

    layers.append(
        alt.Chart(df).mark_text(align="center", dy=-11, fontSize=10, fontWeight="bold")
        .encode(
            x=alt.X("x:N", sort=order), y="rate:Q", text="label:N",
            color=alt.Color("label_colour:N", legend=None, scale=alt.Scale(
                domain=["positive", "negative", "muted"],
                range=[p.positive, p.negative, p.muted])),
        )
    )
    layers.insert(0, alt.Chart(pd.DataFrame({"y": [spot]})).mark_rule(
        color=p.baseline, strokeWidth=1, strokeDash=[4, 3]).encode(y="y:Q"))

    return _apply(alt.layer(*layers), p, height)


def contract_history_chart(history: list[tuple[date, float]], code: str,
                           p: Palette,
                           moves_bp: list[tuple[date, float]] | None = None,
                           implied: bool = False,
                           height: int = 220) -> alt.LayerChart:
    """Daily settlement history for one ASX contract, from the snapshots the
    app accrues (`data.asx_snapshots`) -- the US chart, fed by our own marks
    because the exchange publishes none."""
    df = pd.DataFrame(history, columns=["date", "price"]).dropna()
    df["rate"] = 100.0 - df["price"]
    show_moves = bool(moves_bp)
    if show_moves:
        df["moves"] = df["date"].map(dict(moves_bp))
        df = df.dropna(subset=["moves"])
    xfmt, xticks = _gs_time_format(list(df["date"]))

    tooltip = [alt.Tooltip("date:T", title="Date", format="%d %b %Y")]
    if show_moves:
        tooltip.append(alt.Tooltip("moves:Q", title="Priced (bp)", format="+.1f"))
    tooltip += [alt.Tooltip("rate:Q", title="Implied %", format=".3f"),
                alt.Tooltip("price:Q", title="Price", format=".4f")]

    line = (
        alt.Chart(df)
        .mark_line(strokeWidth=LINE_WIDTH, interpolate="monotone", color=p.positive)
        .encode(
            x=alt.X("date:T", axis=alt.Axis(title=None, format=xfmt,
                                            tickCount=xticks, labelColor=p.muted,
                                            gridColor=p.grid)),
            y=alt.Y("moves:Q" if show_moves else "price:Q",
                    axis=alt.Axis(title="Policy move priced (bp)" if show_moves
                                        else "Price",
                                  format="+.0f" if show_moves else ".3f",
                                  titleColor=p.muted, labelColor=p.muted,
                                  gridColor=p.grid),
                    scale=alt.Scale(nice=True, padding=0.05, zero=False)),
            tooltip=tooltip,
        )
    )
    layers = [line]
    if show_moves and not df.empty:
        lo, hi = float(df["moves"].min()), float(df["moves"].max())
        if lo <= 0 <= hi:
            layers.insert(0, alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
                color=p.baseline, strokeWidth=1, strokeDash=[4, 3]).encode(y="y:Q"))

    tail = ("move priced vs the cash rate target (bp)" if show_moves
            else "daily settlement")
    return _apply(
        alt.layer(*layers).properties(
            title=vintage_title(f"{code} — {tail}", None, p, limit=0)),
        p, height)


def instrument_history(history: list[tuple[date, float]],
                       curve: list[tuple[date, float]],
                       p: Palette, start: date | None = None,
                       vintage: "Vintage | None" = None,
                       title: str = "", height: int = 240) -> alt.LayerChart:
    """The rate a contract settles against, against the strip quoted today.

    The ASX feed carries no price history for either strip -- `days` is
    accepted but inert (see `data.asx`) -- so there is nothing to read a
    contract's own past PRICE off. What is available, keyless and daily, is
    the RBA's own published rate each contract settles ON: AONIA for IB,
    whose fix is the simple average of it across the delivery month, and
    3-month BBSW for IR, whose fix IS a single BBSW print. Both lines are
    therefore read directly off their own source rather than approximated
    from the other instrument. `curve` is the strip quoted today, one point
    per contract's own delivery month (which sits in the future relative to
    `history`), so the join is the actual cross-check: does the curve
    continue from where the rate has actually been printing, or has it
    already gapped away from it.

    `history` must be non-empty -- callers hold the chart back rather than
    invoke this on nothing, the same convention every other chart here uses.
    """
    hist_df = pd.DataFrame([{"when": pd.Timestamp(d), "value": float(v)}
                            for d, v in history])
    hist_df = _since(hist_df, start)
    curve_df = pd.DataFrame([{"when": pd.Timestamp(d), "value": float(v)}
                             for d, v in curve])
    axis_df = (pd.concat([hist_df[["when"]], curve_df[["when"]]], ignore_index=True)
              if len(curve_df) else hist_df)

    layers = [
        alt.Chart(hist_df).mark_line(strokeWidth=LINE_WIDTH, clip=True).encode(
            x=alt.X("when:T", axis=_time_axis(axis_df)),
            y=alt.Y("value:Q", axis=alt.Axis(title="%", format=".2f"),
                   scale=alt.Scale(zero=False)),
            color=alt.value(p.ink_secondary),
            tooltip=[alt.Tooltip("when:T", title="date"),
                     alt.Tooltip("value:Q", format=".3f", title="rate (%)")],
        )
    ]
    if len(curve_df):
        layers.append(
            alt.Chart(curve_df)
            .mark_line(strokeWidth=LINE_WIDTH, strokeDash=[4, 3], clip=True)
            .encode(x="when:T", y="value:Q", color=alt.value(p.accent))
        )
        layers.append(
            alt.Chart(curve_df).mark_point(
                filled=True, size=POINT_SIZE - 20, color=p.accent,
                stroke=p.surface, strokeWidth=1.5,
            ).encode(
                x="when:T", y="value:Q",
                tooltip=[alt.Tooltip("when:T", title="contract month"),
                         alt.Tooltip("value:Q", format=".3f", title="implied %")],
            )
        )

    chart = alt.layer(*layers)
    if title:
        chart = chart.properties(title=vintage_title(title, vintage, p))
    return _apply(chart, p, height)


def bbsw_basis(periods, p: Palette, height: int = 200) -> alt.LayerChart:
    """BBSW/OIS basis per bill contract: what IR prices, less the IB path.

    Only windows the IB strip actually covers are plotted. Bars rather
    than a line, because these are independent readings on separate contracts,
    not a continuous curve -- connecting them would imply a path between fix
    dates that no instrument here quotes.
    """
    df = pd.DataFrame([
        {"code": s.code, "order": i, "basis": s.basis_bp,
         "label": f"{s.basis_bp:+.1f}"}
        for i, s in enumerate(periods)
    ])
    order = alt.SortField("order")

    bars = (
        alt.Chart(df).mark_bar(cornerRadiusEnd=BAR_RADIUS, size=26)
        .encode(
            x=alt.X("code:N", sort=order, axis=alt.Axis(title=None, labelAngle=0)),
            y=alt.Y("basis:Q", axis=alt.Axis(title="IR less IB path (bp)")),
            color=alt.condition(alt.datum.basis >= 0, alt.value(p.positive), alt.value(p.negative)),
            opacity=alt.value(0.85),
            tooltip=[alt.Tooltip("code:N", title="contract"),
                     alt.Tooltip("basis:Q", format="+.2f", title="basis (bp)")],
        )
    )
    labels = (
        alt.Chart(df).mark_text(align="center", dy=-8, fontSize=10, fontWeight="bold")
        .encode(
            x=alt.X("code:N", sort=order), y="basis:Q", text="label:N",
            color=alt.condition(alt.datum.basis >= 0, alt.value(p.positive), alt.value(p.negative)),
        )
    )
    zero = alt.Chart(pd.DataFrame({"y": [0]})).mark_rule(
        color=p.baseline, strokeWidth=1).encode(y="y:Q")

    return _apply(alt.layer(zero, bars, labels), p, height)


# ------------------------------------------------- meeting-spread history

#: Fewest kept closes before the spread history draws its mean and sigma
#: washes -- `core.meeting_spreads.Z_MIN_POINTS`, the z-scores' own floor.
SPREAD_SIGMA_MIN = 10


def spread_history_chart(series: list[tuple[date, float]], p: Palette,
                         now: tuple[date, float] | None = None,
                         decisions: tuple[date, ...] = (),
                         height: int = 200) -> alt.LayerChart:
    """One cell of the meeting-spread matrix through time, in bp, off the
    settlements the app keeps (`data.asx_snapshots`): the kept closes over the
    window's mean and its 1 and 2 sigma washes, a dashed rule at each RBA
    decision inside the window, the zero line when the range crosses it, and
    today's live cell as an amber dot, which the kept closes do not have yet.
    The US chart, without its right-hand sigma axis. Dates stamp at noon
    (`_midday`) so a DST-start day cannot slip a close onto the day before."""
    df = pd.DataFrame(series, columns=["date", "bp"])
    xs = list(df["date"]) + ([now[0]] if now else [])
    xfmt, xticks = _gs_time_format(xs)
    df = _midday(df, "date")
    x = alt.X("date:T", axis=alt.Axis(title=None, format=xfmt, tickCount=xticks,
                                      labelColor=p.muted, gridColor=p.grid))
    y = alt.Y("bp:Q", axis=alt.Axis(title="bp", format="+.0f", titleColor=p.muted,
                                    labelColor=p.muted, gridColor=p.grid),
              scale=alt.Scale(nice=True, padding=0.06, zero=False))
    tips = [alt.Tooltip("date:T", title="Date", format="%d %b %Y"),
            alt.Tooltip("bp:Q", title="Spread (bp)", format="+.2f")]
    layers = []
    vals = list(df["bp"]) + ([now[1]] if now else [])
    if vals and min(vals) <= 0 <= max(vals):
        layers.append(alt.Chart(pd.DataFrame({"bp": [0.0]})).mark_rule(
            color=p.baseline, strokeWidth=1, strokeDash=[4, 3]).encode(y="bp:Q"))
    if len(df) >= SPREAD_SIGMA_MIN:
        mu, sd = float(df["bp"].mean()), float(df["bp"].std(ddof=1))
        if sd and not math.isnan(sd):
            bands = pd.DataFrame({"bp": [mu - 2 * sd, mu - sd], "hi": [mu + 2 * sd, mu + sd]})
            layers.append(alt.Chart(bands).mark_rect(color=p.positive, opacity=0.08).encode(
                y=alt.Y("bp:Q", title="bp"), y2="hi:Q"))
            layers.append(alt.Chart(pd.DataFrame({"bp": [mu]})).mark_rule(
                color=p.positive, strokeWidth=1, strokeDash=[3, 3], opacity=0.6).encode(
                y=alt.Y("bp:Q", title="bp")))
    marks = [d for d in decisions if xs and min(xs) <= d <= max(xs)]
    if marks:
        dec = _midday(pd.DataFrame({"date": marks, "t": ["RBA"] * len(marks)}), "date")
        layers.append(alt.Chart(dec).mark_rule(
            color=p.muted, strokeWidth=1, strokeDash=[2, 3]).encode(x="date:T"))
        layers.append(alt.Chart(dec).mark_text(
            align="left", dx=3, fontSize=9, color=p.muted, baseline="top").encode(
            x="date:T", y=alt.value(2), text="t:N"))
    layers.append(alt.Chart(df).mark_line(
        strokeWidth=LINE_WIDTH, interpolate="monotone", color=p.positive,
        point=alt.OverlayMarkDef(size=18, color=p.positive)).encode(x=x, y=y, tooltip=tips))
    if now is not None:
        dot = _midday(pd.DataFrame({"date": [now[0]], "bp": [now[1]]}), "date")
        layers.append(alt.Chart(dot).mark_point(
            filled=True, size=46, color=p.select, stroke=p.surface, strokeWidth=1).encode(
            x="date:T", y="bp:Q",
            tooltip=[alt.Tooltip("date:T", title="Live", format="%d %b %Y"),
                     alt.Tooltip("bp:Q", title="Spread (bp)", format="+.2f")]))
    return _apply(alt.layer(*layers), p, height)
