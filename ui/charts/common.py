"""Shared chart plumbing: type scale, palettes, legends, vintage lines."""

from __future__ import annotations

import html
from dataclasses import dataclass
from datetime import date, timedelta

import altair as alt
import pandas as pd
import plotly.graph_objects as go

from ..theme import Palette

LINE_WIDTH = 2
POINT_SIZE = 70
BAR_RADIUS = 4

# Navy line on the capacity-vs-unemployment chart: a moving average of the raw
# (grey) capacity prints, matching the labelled line on the bench chart
# (bench.jpg). Chosen to read clearly on both light and dark surfaces and to
# stay distinct from the grey raw-print line.
MA_BLUE = "#1f4e8c"


# Width the app renders a two-column panel into (the 1600px container split in
# half). Only used to size a legend's bottom margin, so an estimate is fine.
PANEL_WIDTH_PX = 780

# Legend metrics for the horizontal legend parked *under* the plot area.
# Anchoring it to the plot floor (paper y=0, yanchor="top") drew it straight
# over the x tick labels; it must hang off the figure floor instead
# (yref="container", yanchor="bottom"), and the bottom margin has to be tall
# enough for the rows it wraps to.
_LEGEND_ROW_PX = 19        # one wrapped row, incl. tracegroupgap
_LEGEND_SWATCH_PX = 12     # colour chip
_LEGEND_ITEM_GAP_PX = 13   # gap between entries
_LEGEND_CHAR_PX = 6.3      # conservative advance width at 11px
_LEGEND_PAD_PX = 12        # breathing room under the legend
_X_TICK_PX = 28            # x tick labels sitting under the axis
_LEGEND_SAFETY = 0.8       # estimate at 80% of the width -> ~1 row spare


def legend_rows(names: list[str], width_px: float) -> int:
    """Rows a horizontal legend wraps to when it is ``width_px`` wide."""
    if not names:
        return 0
    rows, used = 1, 0.0
    for n in names:
        w = (_LEGEND_SWATCH_PX + _LEGEND_ITEM_GAP_PX
             + _LEGEND_CHAR_PX * len(str(n)))
        if used and used + w > width_px:
            rows += 1
            used = w
        else:
            used += w
    return rows


def legend_bottom_margin(names: list[str], width_px: float) -> int:
    """Bottom margin (px) that clears both the x tick labels and the legend.

    Estimated at a fraction of the real width so a narrower browser column
    wraps into the spare row rather than colliding with the plot.
    """
    return int(_X_TICK_PX
               + legend_rows(names, width_px * _LEGEND_SAFETY) * _LEGEND_ROW_PX
               + _LEGEND_PAD_PX)


def bottom_legend(names: list[str], width_px: float = PANEL_WIDTH_PX
                  ) -> tuple[dict, int]:
    """``(legend config, bottom margin px)`` for a horizontal legend under a plot.

    Returned together on purpose: a legend parked below the plot area is only
    readable if the bottom margin is tall enough for the rows it wraps to, and
    splitting the two is what let ``inflation_trend`` anchor its legend to the
    *plot* floor (paper y=0) and draw it over the x tick labels. ``container``
    + ``yanchor="bottom"`` hangs it off the figure floor instead.
    """
    legend = dict(orientation="h", yref="container", y=0.0, x=0.0,
                  xanchor="left", yanchor="bottom", title=None,
                  itemsizing="constant", font=dict(size=11), tracegroupgap=4)
    return legend, legend_bottom_margin(names, width_px)


@dataclass(frozen=True)
class Vintage:
    """When a chart's data last landed, and when its source next publishes."""

    next_release: date | None = None
    last_modified: date | None = None

    @property
    def line(self) -> str:
        """One horizontal line, or "" when neither date is known."""
        parts = []
        if self.next_release:
            parts.append(f"Next release: {self.next_release:%d %b %Y}")
        if self.last_modified:
            parts.append(f"Last modified: {self.last_modified:%d %b %Y}")
        return "  ·  ".join(parts)


def apply_vintage(fig: go.Figure, vintage: "Vintage | None", p: Palette,
                  top_margin: int = 64) -> go.Figure:
    """Hang a vintage line under a Plotly figure's title, in place."""
    if vintage is None or not vintage.line:
        return fig
    fig.update_layout(
        title=dict(subtitle=dict(text=vintage.line, font=subtitle_font(p))),
        margin=dict(t=top_margin),
    )
    return fig


def vintage_title(text: str, vintage: "Vintage | None", p: Palette,
                  **params) -> alt.TitleParams:
    """The Altair equivalent of :func:`apply_vintage`."""
    opts: dict = dict(fontSize=TITLE_SIZE, fontWeight=TITLE_WEIGHT, color=p.ink, dy=-5,
                      font=FONT, subtitleFont=FONT)
    opts.update(params)
    if vintage is not None and vintage.line:
        opts.update(subtitle=vintage.line, subtitleColor=p.ink_secondary,
                    subtitleFontSize=SUBTITLE_SIZE, subtitlePadding=4, limit=0)
    return alt.TitleParams(text, **opts)


#: The app's two typefaces (.streamlit/config.toml). Plotly charts pick the UI
#: face up from the Streamlit theme; Altair charts render with `theme=None`, so
#: they name it here or fall back to the browser's default sans.
FONT = "Archivo, 'Helvetica Neue', Arial, sans-serif"
FONT_NUM = "'JetBrains Mono', ui-monospace, monospace"

#: One type scale for every chart's own title, whichever library draws it.
#: The title matches the page's sub-heading (.fomc-h2: 0.86rem of a 15px base,
#: semibold), so a chart title never shouts over the section heading above it;
#: the subtitle -- a qualifier, a swatch legend, the vintage line -- sits one
#: step down in the secondary ink. Charts had drifted to five title sizes
#: (12, 13, 14, 15 and 17px); `tests/test_chart_type_scale.py` holds them here.
TITLE_SIZE = 14
TITLE_WEIGHT = 600
SUBTITLE_SIZE = 11


def title_font(p: Palette) -> dict:
    """A Plotly chart title's font."""
    return dict(size=TITLE_SIZE, color=p.ink, weight=TITLE_WEIGHT)


def subtitle_font(p: Palette) -> dict:
    """A Plotly chart subtitle's font."""
    return dict(size=SUBTITLE_SIZE, color=p.ink_secondary)


def _base(p: Palette) -> dict:
    return {
        "config": {
            "background": "transparent",
            "view": {"stroke": "transparent"},
            "axis": {
                "labelColor": p.muted, "titleColor": p.muted,
                "labelFont": FONT, "titleFont": FONT,
                "labelFontSize": 10, "titleFontSize": 10, "titleFontWeight": "normal",
                "gridColor": p.grid, "gridWidth": 1, "domainColor": p.baseline,
                "tickColor": p.baseline, "labelFlush": True,
            },
            "legend": {"labelColor": p.ink_secondary, "titleColor": p.muted,
                       "labelFont": FONT, "titleFont": FONT,
                       "labelFontSize": 10, "titleFontSize": 10},
            "text": {"color": p.ink_secondary, "fontSize": 10, "font": FONT},
        }
    }


def _quarter_start(d) -> date:
    d = pd.Timestamp(d)
    return date(d.year, (d.month - 1) // 3 * 3 + 1, 1)


def _apply(chart: alt.Chart, p: Palette, height: int) -> alt.Chart:
    cfg = _base(p)["config"]
    if isinstance(chart, (alt.VConcatChart, alt.HConcatChart, alt.ConcatChart)):
        return (
            chart
            .configure_view(**cfg["view"])
            .configure_axis(**cfg["axis"])
            .configure_legend(**cfg["legend"])
            .configure_text(**cfg["text"])
        )
    from altair.utils.schemapi import UndefinedType as _Undef
    existing = ({} if isinstance(chart.config, _Undef)
                else chart.config.to_dict())
    merged_view = {**existing.get("view", {}), **cfg["view"]}
    return (
        chart.properties(height=height, width="container")
        .configure_view(**merged_view)
        .configure_axis(**cfg["axis"])
        .configure_legend(**cfg["legend"])
        .configure_text(**cfg["text"])
    )


# ---------------------------------------------------------------------------
# Sector wage-growth heatmap (rendered as an HTML table)
# ---------------------------------------------------------------------------
# The source chart is a TABLE -- columns [share, Component, Jul-26 ... Aug-25]
# (newest first), cells coloured by % y/y. Altair cannot reproduce a
# multi-column table cleanly, so this renders the same thing as an HTML
# table (the app's tables are HTML too), with the source's per-row colour
# scale: each row's own min maps to deep red and its own max to dark green,
# through orange and yellow -- conditional formatting per row, exactly like
# the source image.

# Per-row gradient stops (t = 0..1 within the row's own min..max range),
# sampled from the source image: deep red -> orange -> yellow -> green.
_HEAT_STOPS: tuple[tuple[float, tuple[int, int, int]], ...] = (
    (0.00, (205, 82, 96)),
    (0.25, (220, 145, 115)),
    (0.50, (209, 195, 125)),
    (0.75, (168, 186, 114)),
    (0.90, (92, 142, 92)),
    (1.00, (34, 62, 43)),
)


# ---------------------------------------------------------------------------
# Inflation
# ---------------------------------------------------------------------------
# Five readings of one quarterly CPI. Colours are the eight validated
# categorical slots, taken in slot order per chart and never cycled, so a
# series keeps its hue when a sibling chart shows a different subset.

_EMPTY = pd.DataFrame({"when": pd.Series([], dtype="datetime64[ns]"),
                       "value": pd.Series([], dtype="float64"),
                       "series": pd.Series([], dtype="object")})


def _tidy(named: dict[str, list[tuple[date, float]]], order: list[str] | None = None
          ) -> pd.DataFrame:
    """`{name: [(date, value)]}` -> long form, in a stated series order."""
    rows = [{"when": pd.Timestamp(d), "value": float(v), "series": name}
            for name in (order or list(named))
            for d, v in named.get(name, [])
            if v == v]                      # drop NaN rather than plot a gap
    return pd.DataFrame(rows) if rows else _EMPTY.copy()


def _midday(df: pd.DataFrame, col: str) -> pd.DataFrame:
    """`col` stamped at noon, for a chart that bins it by month or quarter.

    Streamlit hands Vega a naive date shifted by the browser's UTC offset at
    that instant. On a DST-start day the instant is already in summer time, so
    in Sydney 1 Oct 2023 00:00 arrived as 23:00 on 30 Sep and binned into
    September / Q3 -- two periods stacked in one bar, the next left empty.
    Noon is eleven hours from either day boundary; an hour cannot move a bin."""
    if df.empty or col not in df:
        return df
    out = df.copy()
    out[col] = pd.to_datetime(out[col]).dt.normalize() + pd.Timedelta(hours=12)
    return out


def _since(df: pd.DataFrame, start: date | None) -> pd.DataFrame:
    if start is None or df.empty:
        return df
    return df[df["when"] >= pd.Timestamp(start)]


def _time_axis(df: pd.DataFrame, cols: str = "when") -> alt.Axis:
    """X axis fitted to the span actually plotted.

    The history-window selector is only useful if the axis answers it: at 1Y a
    year-only axis prints "2026" four times, and at All a month-year axis is an
    unreadable smear. Short windows get month-year labels, longer history falls
    back to years -- the same rule and the same thresholds the FOMC version
    uses, so a reader switching tabs reads one axis convention.
    """
    if df.empty:
        return alt.Axis(title=None, format="%Y", tickCount=6)
    span = (df[cols].max() - df[cols].min()).days
    if span <= 3 * 366:
        return alt.Axis(title=None, format="%b %Y", tickCount=8, labelAngle=0)
    return alt.Axis(title=None, format="%Y", tickCount=6)


def _lines(df: pd.DataFrame, order: list[str], p: Palette, y_title: str,
           y_format: str = ".1f", zero_rule: bool = False,
           y_domain: tuple[float, float] | None = None,
           colors: dict[str, str] | None = None,
           dashes: dict[str, list[int]] | None = None) -> list[alt.Chart]:
    """A multi-series line chart's layers: optional zero rule, then the lines.

    No Vega legend on any of them. Every caller renders the key underneath with
    `components.legend`, which is what the FOMC version does and what keeps the
    two tabs identical -- and it also stops a legend from eating the plot's
    height, which a bottom-oriented Vega legend does. Identity is still never
    colour alone: the key is always present and the hover readout names the
    series.
    """
    if colors:
        # Caller-supplied per-series colours (e.g. the labour-flows panel),
        # falling back to the categorical cycle for any name not mapped.
        range_ = [colors.get(name, p.categorical[i % len(p.categorical)])
                  for i, name in enumerate(order)]
        scale = alt.Scale(domain=order, range=range_)
    else:
        scale = alt.Scale(domain=order, range=list(p.categorical[:len(order)]))
    # Per-series stroke dash (solid [1, 0] unless a caller overrides). Used by
    # the labour-flows panel to render the flow measures dotted against the
    # solid WPI line.
    dash_range = [(dashes or {}).get(name, [1, 0]) for name in order]
    dash = alt.StrokeDash("series:N", scale=alt.Scale(domain=order, range=dash_range))
    ys = alt.Scale(zero=False) if y_domain is None else alt.Scale(domain=list(y_domain))
    layers: list[alt.Chart] = []
    if zero_rule:
        layers.append(alt.Chart(pd.DataFrame({"y": [0.0]}))
                      .mark_rule(color=p.baseline, strokeWidth=1)
                      .encode(y=alt.Y("y:Q")))
    layers.append(
        alt.Chart(df).mark_line(strokeWidth=LINE_WIDTH, clip=True).encode(
            x=alt.X("when:T", axis=_time_axis(df)),
            y=alt.Y("value:Q", scale=ys, axis=alt.Axis(title=y_title, format=y_format)),
            color=alt.Color("series:N", scale=scale, sort=order, legend=None),
            strokeDash=dash,
            tooltip=[alt.Tooltip("series:N", title=""),
                     alt.Tooltip("when:T", title="quarter", format="%b %Y"),
                     alt.Tooltip("value:Q", title="per cent", format=".2f")]))
    return layers


def _hex_rgb(h: str) -> tuple[float, float, float]:
    """`#rrggbb` -> (r, g, b) in 0..1. Used by app.py's heat-shaded Z cell."""
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) / 255.0 for i in (0, 2, 4))


# ---------------------------------------------------------------------------
# Shared Plotly helpers (consumer, drivers, heat scales) -- from the US app
# ---------------------------------------------------------------------------

_CONSUMER_COLOURS = {
    "light": {"bar": "#bcc3d3", "3m": "#4a5670", "12m": "#9c2743",
              "spending": "#b3bbd0", "income": "#7d1d36", "ex_transfers": "#c0395a",
              "bubble": "#6b7486", "bubble_fill": "rgba(107,116,134,0.07)",
              "star": "#b3223f"},
    "dark": {"bar": "#4c5670", "3m": "#93a4c6", "12m": "#d4415f",
             "spending": "#4a5572", "income": "#e0708a", "ex_transfers": "#f0a3b5",
             "bubble": "#9aa3b7", "bubble_fill": "rgba(154,163,183,0.08)",
             "star": "#e05a75"},
}

#: Title, subtitle and footer geometry shared by the consumer charts, so two of
#: them side by side put their plot areas at the same height.
_CONSUMER_TOP = 78
_CONSUMER_READOUT_PX = 164       # right-hand "latest" block
_BARE_RIGHT_PX = 16              # right margin with no block
_CONSUMER_FOOTER_LINE_PX = 14


def _consumer_colours(p: Palette) -> dict[str, str]:
    return _CONSUMER_COLOURS["dark" if p.mode == "dark" else "light"]


def _monthly_ticks(span_days: int) -> tuple[str, str]:
    """(tick format, dtick) for a monthly chart: Jul-23 / Jan-24 up to four
    years, as in the published charts, then every year, then every other."""
    if span_days <= 400:
        return "%b-%y", "M2"
    if span_days <= 1600:
        return "%b-%y", "M6"
    if span_days <= 2600:
        return "%Y", "M12"
    return "%Y", "M24"


def _swatch_title(title: str, parts: list[tuple[str, str]], sep: str,
                  p: Palette, lead: str = "") -> dict:
    """A title whose subtitle IS the legend: each series named in its colour.

    The published charts carry no legend box at all, and a legend parked under
    the plot is the thing that ends up on the x tick labels.
    """
    names = sep.join(f'<span style="color:{c}"><b>{html.escape(t)}</b></span>'
                     for t, c in parts)
    return dict(text=title, x=0.0, xanchor="left", font=title_font(p),
                subtitle=dict(text=f"{lead}{names}", font=subtitle_font(p)))


def _footer(fig: go.Figure, lines: list[str], p: Palette, below: int = 0) -> int:
    """Source and vintage lines under the x axis; returns the bottom margin.

    `below` is anything else hung under the tick labels first -- an axis title.
    """
    lines = [ln for ln in lines if ln]
    for i, text in enumerate(lines):
        fig.add_annotation(xref="paper", yref="paper", x=0.0, y=0.0,
                           xanchor="left", yanchor="top", showarrow=False,
                           yshift=-(_X_TICK_PX + 4 + below + i * _CONSUMER_FOOTER_LINE_PX),
                           text=html.escape(text), align="left",
                           font=dict(size=10, color=p.muted))
    return _X_TICK_PX + 8 + below + len(lines) * _CONSUMER_FOOTER_LINE_PX


def _readout(fig: go.Figure, heading: str, rows: list[tuple[str, str, str]],
             p: Palette) -> None:
    """The latest print, parked right of the plot: heading, then label/value."""
    fig.add_annotation(xref="paper", yref="paper", x=1.0, y=0.86,
                       xanchor="left", yanchor="bottom", xshift=14,
                       showarrow=False, text=f"<u>{html.escape(heading)}</u>",
                       font=dict(size=13, color=p.ink))
    for i, (label, value, colour) in enumerate(rows):
        y = 0.86 - 0.075 * (i + 1)
        common = dict(xref="paper", yref="paper", x=1.0, y=y, yanchor="bottom",
                      showarrow=False, font=dict(size=12, color=colour))
        fig.add_annotation(xanchor="left", xshift=14, text=html.escape(label), **common)
        fig.add_annotation(xanchor="right", xshift=_CONSUMER_READOUT_PX - 6,
                           text=f"<b>{html.escape(value)}</b>", **common)


def _consumer_empty(fig: go.Figure, text: str, p: Palette, height: int) -> go.Figure:
    fig.add_annotation(text=text, showarrow=False, font=dict(color=p.ink))
    fig.update_layout(height=height, paper_bgcolor=p.surface, plot_bgcolor=p.plane)
    return fig


def _trim_lines(lines, window_start: date | None) -> tuple[dict, list]:
    """Each line's observations inside the window, and the lines left with any.

    Shared by every titled-legend time-series chart, so the window is applied
    the same way in all of them."""
    trimmed = {ln.key: [o for o in ln.observations
                        if window_start is None or o.date >= window_start]
               for ln in lines}
    return trimmed, [ln for ln in lines if trimmed[ln.key]]


def _monthly_frame(fig: go.Figure, p: Palette, height: int, dates: list[date],
                   title: dict, bottom: int, tickformat: str,
                   right: int = _CONSUMER_READOUT_PX, top: int = _CONSUMER_TOP,
                   zero_line: bool = True, hoverformat: str = "%b %Y",
                   pad_days: int = 20) -> None:
    """Axes and layout shared by the titled-legend time-series charts."""
    min_date, max_date = min(dates), max(dates)
    pad = timedelta(days=pad_days)
    if zero_line:
        # A shape counts toward autorange, so it is drawn only where zero
        # belongs on the axis anyway.
        fig.add_shape(type="line", xref="paper", yref="y", x0=0, x1=1, y0=0, y1=0,
                      line=dict(color=p.ink_secondary, width=1.2), layer="above")
    fig.update_layout(
        height=height, title=title,
        paper_bgcolor=p.surface, plot_bgcolor=p.plane,
        font=dict(color=p.ink, size=12),
        margin=dict(l=52, r=right, t=top, b=bottom),
        showlegend=False, hovermode="x unified", bargap=0.35,
    )
    fig.update_yaxes(title=None, gridcolor=p.grid, zeroline=False,
                     ticksuffix="%", tickformat=tickformat)
    xfmt, xdtick = _monthly_ticks((max_date - min_date).days)
    fig.update_xaxes(type="date", tickformat=xfmt, dtick=xdtick,
                     hoverformat=hoverformat, showgrid=False,
                     range=[min_date - pad, max_date + pad])


_DRIVER_COLOURS = {
    "light": {"point_3y": "#b9c0d0", "density_3y": "#4a5670", "umich_5_10": "#9c2743",
              "benefits": "#b9c0d0", "wages": "#4a5670", "total": "#9c2743"},
    "dark": {"point_3y": "#6b7590", "density_3y": "#93a4c6", "umich_5_10": "#d4415f",
             "benefits": "#6b7590", "wages": "#93a4c6", "total": "#d4415f"},
}
#: The pale slate is right for a line behind the others but too faint as type;
#: its name in the subtitle takes this tone instead.
_DRIVER_PALE_INK = {"light": "#98a1b6", "dark": "#8d97b0"}

#: Two subtitle lines in each of the pair, so their plot areas start level.
_DRIVER_TOP = 94
_DRIVER_RIGHT = 20


def _driver_colours(p: Palette) -> tuple[dict[str, str], str]:
    mode = "dark" if p.mode == "dark" else "light"
    return _DRIVER_COLOURS[mode], _DRIVER_PALE_INK[mode]


def _named(text: str, colour: str) -> str:
    return f'<span style="color:{colour}"><b>{html.escape(text)}</b></span>'


def _driver_title(title: str, subtitle: str, p: Palette) -> dict:
    return dict(text=title, x=0.0, xanchor="left", font=title_font(p),
                subtitle=dict(text=subtitle, font=subtitle_font(p)))


def _lerp_hex(a: str, b: str, t: float) -> str:
    ca, cb = _hex_rgb(a), _hex_rgb(b)
    t = min(1.0, max(0.0, t))
    return "#" + "".join(
        f"{round((x + (y - x) * t) * 255):02x}" for x, y in zip(ca, cb))


def _heat_colour(t: float) -> str:
    """t in [0,1] -> RGB hex through the source's red->green gradient."""
    for (t0, c0), (t1, c1) in zip(_HEAT_STOPS, _HEAT_STOPS[1:]):
        if t <= t1:
            k = (t - t0) / (t1 - t0)
            return _lerp_hex("#%02x%02x%02x" % c0, "#%02x%02x%02x" % c1, k)
    return "#%02x%02x%02x" % _HEAT_STOPS[-1][1]


def _readable_ink(fill: str) -> str:
    """Black or white on `fill`, whichever has more contrast."""
    def channel(c: float) -> float:
        return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = (channel(c) for c in _hex_rgb(fill))
    lum = 0.2126 * r + 0.7152 * g + 0.0722 * b
    return "#ffffff" if (1.05 / (lum + 0.05)) >= ((lum + 0.05) / 0.0555) else "#111111"


def _gs_rec_bands(rec: list[tuple[date, float]]) -> pd.DataFrame:
    """Run-length-encode recession months into (start, end) rects."""
    if not rec:
        return pd.DataFrame(columns=["start", "end"])
    runs: list[tuple[date, date]] = []
    cur: date | None = None
    for d, v in rec:
        if v >= 0.5:
            if cur is None:
                cur = d
        elif cur is not None:
            runs.append((cur, d))
            cur = None
    if cur is not None:
        runs.append((cur, rec[-1][0]))
    df = pd.DataFrame(runs, columns=["start", "end"])
    if not df.empty:
        df["start"] = pd.to_datetime(df["start"])
        df["end"] = pd.to_datetime(df["end"])
    return df


def _gs_time_format(dates: list[date]) -> tuple[str, int]:
    """X-axis label format + tick count fitted to the plotted span."""
    if not dates:
        return "%Y", 6
    span = (max(dates) - min(dates)).days
    # A month label on a span of a few weeks prints the same month on every
    # tick (a contract with a week of settlements read "Oct 2026" eight
    # times), so short spans label the day, and the month count caps the ticks
    # so no two land in one month.
    if span <= 92:
        return "%d %b", max(2, min(8, span))
    if span <= 3 * 366:
        return "%b %Y", max(2, min(8, span // 30))
    return "%Y", 6


def _q_label(d: date) -> str:
    return f"{d.year}q{(d.month - 1) // 3 + 1}"
