"""Nowcast of the labour dashboard's provisional month: the indicators a month
still waits on, estimated from the ones that have printed.

The FOMC app's method, on Australian timing. The Labour Force prints a month
about six weeks after it starts, and the views that read the indicators
together (`core.labor.complete_month`) wait for the slowest of the rest:

* the job vacancy survey -- quarterly, dated on its mid-quarter month
  (Feb, May, Aug, Nov) and published about five weeks on, so for three weeks
  after each of those months' Labour Force the month waits on it;
* the Wage Price Index -- quarterly, dated on the quarter's last month and
  published mid-way through the second month after, so each quarter-end month
  waits on it for about a month after its Labour Force;
* the NAB survey where its pasted capacity reading is behind, and the gross
  flows in the week between the Labour Force and its detail.

Once more than `GATE` of the live indicators have printed a month, it is shown
with each missing one estimated -- and drawn dotted wherever it appears --
rather than holding the whole picture a quarter's survey behind.

One small regression per missing indicator, fit on its own history and on its
own clock -- a month for a monthly series, a quarter for a quarterly one:

    dx_T = a + b * dx_(T-1) + c * B_T + e_T

* dx_(T-1) -- its own last change: the month before, or the survey before.
* B_T -- breadth: the mean move of the indicators that HAVE printed, each in
  its own standard units and signed so up is tighter, averaged over the months
  since the indicator's last reading (one month; a quarterly survey's three).
  One number and nothing to weight.

A quarterly survey cannot be fit month by month: the dashboard carries each
reading across the two months after it (`ui.sources._quarter_fill`), so two of
every three monthly changes are zeros the survey never measured, and a
regression on them is a regression on the carry. It is fit on its survey
months alone, survey to survey. A carried month the dashboard still waits on is
not estimated at all: it is the survey before it, printed or estimated,
exactly as the dashboard will carry it.

The move B reads is each indicator's NEWS: the change in a level, the one-month
change of a 12-month-change row, and for a quarterly survey its change on the
survey before, in its survey month only.

The estimate is the last reading plus the fitted change. Its error spread, the
residual RMS of the last five years, turns into an expected vote for the
diffusion index: the probability the indicator tightened, a tie inside the
published precision counting a half. The index is linear in its votes, so this
is the index's unbiased estimate.

Discontinued and stalled rows (`core.labor.gating_months`) are neither waited
on nor estimated. `backtest` replays the shipped code month by month on the
months before each one. Pure: no I/O.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date

import numpy as np

from . import labor

#: Share of the live indicators that must have printed before a month is
#: nowcast. Half, not the FOMC app's 60%: the Labour Force is nine of the 15 to
#: 21 live rows, and a month's other early prints (NAB, Westpac-MI, a carried
#: quarterly survey) are at most five, so a month is under a third printed
#: before the Labour Force and over 55% after it in every mix of what is live.
#: 60% sat exactly on a vacancy-survey month's count with the gross flows live.
GATE = 0.50

#: The pandemic months, left out of every fit, scale and replay.
SHOCK_START = date(2020, 3, 1)
SHOCK_END = date(2020, 12, 31)

#: Observations of residuals the error spread is read from: the last five
#: years, by the indicator's own clock.
SIGMA_ROWS = {1: 60, 3: 20}

#: Fewest fitted observations before an indicator is estimated at all.
MIN_FIT_ROWS = {1: 60, 3: 24}

#: Fewest news observations before a printed indicator counts in the breadth.
MIN_SCALE_ROWS = 24

#: Fewest printed indicators the breadth of a past month is averaged over.
MIN_BREADTH_SHARE = 0.5

#: Precisions a published level is tested against, coarsest first.
_DECIMALS = range(0, 4)

#: Gauss-Hermite nodes for an estimate not on a published grid.
_NODES = 16


def _index(d: date) -> int:
    return d.year * 12 + d.month - 1


def _month(i: int) -> date:
    return date(i // 12, i % 12 + 1, 1)


def _phi(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def expected_vote(move: float, sd: float, quantum: float = 0.0) -> float:
    """The expected diffusion vote of an estimated move, already signed so up
    is tighter: 1 tightened, 0 cooled, a half for a published tie.

    A value published to `quantum` ties when the true move rounds to nothing,
    so with the move ~ N(move, sd^2) the vote's expectation is
    P(move > q/2) + P(|move| <= q/2) / 2, which folds into the mean of the
    normal CDF at the two half-quantum edges."""
    if sd <= 0.0:
        return 1.0 if move > quantum / 2 else 0.0 if move < -quantum / 2 else 0.5
    return 0.5 * (_phi((move - quantum / 2) / sd) + _phi((move + quantum / 2) / sd))


def _quantum(values: np.ndarray) -> float:
    """The precision a series is published to (0.1 for a vacancy rate), or 0
    when it is not on a grid -- a ratio, or a rate built from flows."""
    vals = values[np.isfinite(values)][-120:]
    for d in _DECIMALS:
        scaled = vals * 10 ** d
        if vals.size and np.all(np.abs(scaled - np.round(scaled)) < 1e-6):
            return 10.0 ** -d
    return 0.0


@dataclass(frozen=True)
class Fit:
    """One indicator's regression, for the method card."""
    key: str
    const: float
    own: float          # b, on its own last change
    breadth: float      # c, on the breadth since its last reading
    sd: float           # error spread of one change
    n: int              # observations fitted
    step: int = 1       # months per observation: 1, or 3 for a quarterly survey


@dataclass(frozen=True)
class Estimate:
    """One missing indicator in one provisional month."""
    key: str
    month: date
    value: float        # the estimated value, in the units the dashboard ranks
    change: float       # its expected change on the month before
    change_sd: float    # error spread of that change
    level_sd: float     # error spread of the value: every estimated reading compounds
    quantum: float      # published precision; a tie inside it is a half vote
    direction: int      # +1 high is tighter, -1 high is more slack
    carried: bool = False   # a quarterly survey's carried month: the survey before it

    def vote_change(self) -> float:
        """Expected month-over-month vote."""
        return expected_vote(self.change * self.direction, self.change_sd, self.quantum)

    def vote_against(self, prior: float) -> float:
        """Expected vote against a printed value, e.g. the year-ago one."""
        return expected_vote((self.value - prior) * self.direction, self.level_sd,
                             self.quantum)

    def outcomes(self) -> tuple[np.ndarray, np.ndarray]:
        """(values the print may land on, their probabilities). On a published
        grid, every grid point within four error spreads; off one, Gauss-Hermite
        nodes of the normal."""
        mu, sd, q = self.value, self.level_sd, self.quantum
        if sd <= 0.0:
            return np.array([mu]), np.array([1.0])
        if q > 0.0:
            ks = np.arange(math.floor((mu - 4 * sd) / q), math.ceil((mu + 4 * sd) / q) + 1)
            xs = ks * q
            w = np.array([_phi((x + q / 2 - mu) / sd) - _phi((x - q / 2 - mu) / sd) for x in xs])
        else:
            nodes, w = np.polynomial.hermite_e.hermegauss(_NODES)
            xs = mu + sd * nodes
        return xs, w / w.sum()

    def value_band(self, cover: float = 0.68) -> tuple[float, float]:
        """The central `cover` of the prints it may land on."""
        xs, w = self.outcomes()
        return _central(xs, w, cover)

    def _percentiles(self, pool: list[float]) -> tuple[np.ndarray, np.ndarray]:
        xs, w = self.outcomes()
        pct = np.array([labor.percentile_rank(pool + [float(x)], float(x)) for x in xs])
        return (pct if self.direction > 0 else 100.0 - pct), w

    def percentile(self, pool: list[float]) -> float:
        """The expected slack percentile of the print, each possible print
        ranked as it will be -- against the printed `pool` plus itself.

        Not the percentile of the point estimate: a rate quoted to 0.1 sits on
        deep tie clusters (vacancies have been 2.1-2.3% of the labour force for
        years), so the percentile jumps between neighbouring prints and a point
        estimate falls on one side of a jump by chance."""
        pct, w = self._percentiles(pool)
        return float(pct @ w)

    def percentile_band(self, pool: list[float], cover: float = 0.68) -> tuple[float, float]:
        """The central `cover` of the print's percentile distribution."""
        return _central(*self._percentiles(pool), cover)


def _central(xs: np.ndarray, w: np.ndarray, cover: float) -> tuple[float, float]:
    """The central `cover` of a discrete distribution: values `xs`, weights `w`."""
    order = np.argsort(xs)
    xs, cum = xs[order], np.cumsum(w[order])
    tail = (1.0 - cover) / 2
    return (float(xs[min(len(xs) - 1, np.searchsorted(cum, tail))]),
            float(xs[min(len(xs) - 1, np.searchsorted(cum, 1.0 - tail))]))


@dataclass(frozen=True)
class Nowcast:
    months: tuple[date, ...]                        # provisional months, oldest first
    estimates: dict[str, dict[date, Estimate]]      # by indicator key, then month
    printed: int                                    # live indicators printed for the newest month
    total: int                                      # live indicators (`labor.gating_months`)
    breadth: dict[date, float]                      # B for each provisional month
    fits: dict[str, Fit]                            # newest month's fit, by indicator key

    @property
    def month(self) -> date:
        """The newest provisional month -- the one the dashboard shows."""
        return self.months[-1]

    @property
    def first(self) -> date:
        return self.months[0]

    def estimate(self, key: str, month: date) -> Estimate | None:
        return self.estimates.get(key, {}).get(month)

    def keys(self, month: date | None = None) -> list[str]:
        """Indicators estimated in `month` (default the newest), in dashboard order."""
        when = month or self.month
        return [i.key for i in labor.INDICATORS if when in self.estimates.get(i.key, {})]

    def modelled(self, month: date | None = None) -> list[str]:
        """`keys`, less the quarterly surveys only carried into `month`."""
        when = month or self.month
        return [k for k in self.keys(when) if not self.estimates[k][when].carried]

    def is_provisional(self, month: date) -> bool:
        return month >= self.first


class _Panel:
    """Every indicator on one monthly grid: the value the dashboard ranks, its
    change over its own step (a month, or a quarter for a quarterly survey; a
    skipped observation leaves a gap, never a longer change), and the news it
    carries for the breadth."""

    def __init__(self, data: dict[str, list[tuple[date, float]]], change_months: int):
        level = labor._indicator_series(data, change_months, None)
        monthly = labor._indicator_series(data, 1, None)
        self.keys = [i.key for i in labor.INDICATORS if i.key in level]
        dates = [d for k in self.keys for d in level[k]]
        self.lo = _index(min(dates))
        n = _index(max(dates)) - self.lo + 1
        k = len(self.keys)
        self.X = np.full((n, k), np.nan)
        self.D = np.full_like(self.X, np.nan)
        self.N = np.full_like(self.X, np.nan)
        self.shock = np.zeros((n, k), bool)
        self.step = np.array([labor.BY_KEY[key].step for key in self.keys], int)
        self.survey = np.ones((n, k), bool)
        hit = np.array([SHOCK_START <= self.month(t) <= SHOCK_END for t in range(n)])
        for j, key in enumerate(self.keys):
            ind = labor.BY_KEY[key]
            s = ind.step
            for d, v in level[key].items():
                self.X[_index(d) - self.lo, j] = v
            self.D[s:, j] = self.X[s:, j] - self.X[:-s, j]
            self.survey[:, j] = [ind.is_survey_month(self.month(t)) for t in range(n)]
            # A change is out if any month it spans is.
            for back in range(s + 1):
                self.shock[back:, j] |= hit[:n - back]
            if ind.transform in ("diff3", "pct3"):
                for d, v in monthly.get(key, {}).items():
                    self.N[_index(d) - self.lo, j] = v
            else:
                # A quarterly survey's news arrives in its survey month; its
                # carried months add none.
                self.N[:, j] = np.where(self.survey[:, j], self.D[:, j], np.nan)
        self.direction = np.array([labor.BY_KEY[key].direction for key in self.keys], float)
        self.col = {key: j for j, key in enumerate(self.keys)}

    def month(self, t: int) -> date:
        return _month(self.lo + t)

    def row(self, d: date) -> int:
        return _index(d) - self.lo

    def breadth(self, printed: list[int], end: int) -> np.ndarray:
        """B for every month: the mean signed, standardised news of `printed`.
        Each indicator's unit is the robust spread of its news up to `end`, so
        the scale never reads past the months being fitted."""
        cols = []
        for j in printed:
            hist = self.N[:end + 1, j]
            hist = hist[np.isfinite(hist) & ~self.shock[:end + 1, j]]
            if hist.size < MIN_SCALE_ROWS:
                continue
            scale = 1.4826 * float(np.median(np.abs(hist - np.median(hist))))
            if not scale > 0:
                scale = float(np.std(hist))
            if scale > 0:
                cols.append((self.direction[j] * self.N[:, j] / scale, self.step[j]))
        if not cols:
            return np.full(self.X.shape[0], np.nan)
        z = np.column_stack([c for c, _ in cols])
        count = np.isfinite(z).sum(axis=1)
        with np.errstate(invalid="ignore", divide="ignore"):
            mean = np.nansum(z, axis=1) / count
        # The quorum counts the monthly columns: a quarterly survey reports one
        # month in three, so it cannot be expected every month.
        monthly = sum(1 for _, s in cols if s == 1) or len(cols)
        mean[count < max(1, MIN_BREADTH_SHARE * monthly)] = np.nan
        return mean

    def regressor(self, b: np.ndarray, j: int) -> np.ndarray:
        """The breadth each of indicator j's changes is fit on: B averaged over
        the months since its last reading -- the month itself, or a quarterly
        survey's three. NaN where any of them is."""
        s = int(self.step[j])
        if s == 1:
            return b
        out = np.full_like(b, np.nan)
        for t in range(s - 1, len(b)):
            out[t] = float(np.mean(b[t - s + 1:t + 1]))
        return out


def _fit(panel: _Panel, j: int, b: np.ndarray, end: int) -> Fit | None:
    """Regress indicator j's change on its last change and the breadth, over
    its own observations up to `end`."""
    s = int(panel.step[j])
    t = np.arange(2 * s, end + 1)
    if t.size == 0:
        return None
    br = panel.regressor(b, j)
    y, lag, x = panel.D[t, j], panel.D[t - s, j], br[t]
    ok = (np.isfinite(y) & np.isfinite(lag) & np.isfinite(x)
          & panel.survey[t, j] & ~panel.shock[t, j])
    if ok.sum() < MIN_FIT_ROWS[s]:
        return None
    X = np.column_stack([np.ones(ok.sum()), lag[ok], x[ok]])
    coef, *_ = np.linalg.lstsq(X, y[ok], rcond=None)
    resid = y[ok] - X @ coef
    n = len(resid)
    sd = math.sqrt(float(np.mean(resid[-SIGMA_ROWS[s]:] ** 2)) * n / (n - X.shape[1]))
    return Fit(panel.keys[j], float(coef[0]), float(coef[1]), float(coef[2]), sd, n, s)


def nowcast(data: dict[str, list[tuple[date, float]]],
            change_months: int = labor.CHANGE_MONTHS,
            gate: float = GATE) -> Nowcast | None:
    """Estimate every indicator the provisional months still wait on, or None
    when there is no month past the complete one with more than `gate` of the
    live indicators printed.

    `data` is the published cut (`labor.as_published`): nothing it reads was
    out after the as-of. The provisional months run from the month after the
    last complete one to the newest month past the gate -- usually one month,
    two while the Wage Price Index holds a quarter-end month back.
    """
    if not data:
        return None
    complete = labor.complete_month(data, change_months)
    if complete is None:
        return None
    months = labor.gating_months(data, change_months)
    total = len(months)

    def printed(m: date) -> int:
        return sum(1 for have in months.values() if have >= m)

    provisional, m = [], labor.month_after(complete)
    while printed(m) > gate * total and printed(m) < total:
        provisional.append(m)
        m = labor.month_after(m)
    if not provisional:
        return None

    panel = _Panel(labor.through_month(data, provisional[-1]), change_months)
    end = panel.row(complete)
    estimates: dict[str, dict[date, Estimate]] = {}
    step_changes: dict[str, dict[date, float]] = {}
    fits: dict[str, Fit] = {}
    breadth: dict[date, float] = {}
    # Per indicator, the error state carried from one estimated reading to the
    # next on its own clock: (change error variance, value error variance,
    # their covariance).
    state: dict[str, tuple[float, float, float]] = {}

    def value_at(key: str, j: int, t: int) -> tuple[float, Estimate | None]:
        est = estimates.get(key, {}).get(panel.month(t))
        return (est.value, est) if est else (float(panel.X[t, j]), None)

    for when in provisional:
        t = panel.row(when)
        have = [panel.col[k] for k, mm in months.items() if mm >= when and k in panel.col]
        b = panel.breadth(have, end)
        breadth[when] = float(b[t])
        for key in panel.keys:
            if key not in months or months[key] >= when:
                continue
            ind, j = labor.BY_KEY[key], panel.col[key]
            quantum = _quantum(panel.X[:end + 1, j])
            before, before_est = value_at(key, j, t - 1)
            if not ind.is_survey_month(when):
                # A carried month: the survey before it, exactly as the
                # dashboard will carry it once that survey has printed.
                if not math.isfinite(before):
                    continue
                estimates.setdefault(key, {})[when] = Estimate(
                    key=key, month=when, value=before, change=0.0, change_sd=0.0,
                    level_sd=before_est.level_sd if before_est else 0.0,
                    quantum=quantum, direction=ind.direction, carried=True)
                continue
            fit = _fit(panel, j, b, end)
            x = panel.regressor(b, j)[t]
            if fit is None or not math.isfinite(x):
                continue
            s = fit.step
            fits[key] = fit
            level, prior = value_at(key, j, t - s)
            last = (step_changes[key][panel.month(t - s)] if prior is not None
                    else panel.D[t - s, j])
            if not math.isfinite(level):
                continue
            step_change = fit.const + fit.own * (last if math.isfinite(last) else 0.0) \
                + fit.breadth * x
            value = level + step_change
            # e_T = b e_(T-1) + eps_T, and the value's error sums the e's.
            ve, vl, c = state.get(key, (0.0, 0.0, 0.0))
            ve_new = fit.own ** 2 * ve + fit.sd ** 2
            vl_new = vl + ve_new + 2 * fit.own * c
            state[key] = (ve_new, vl_new, fit.own * c + ve_new)
            step_changes.setdefault(key, {})[when] = step_change
            change = value - before if math.isfinite(before) else step_change
            estimates.setdefault(key, {})[when] = Estimate(
                key=key, month=when, value=float(value), change=float(change),
                change_sd=math.sqrt(ve_new), level_sd=math.sqrt(vl_new),
                quantum=quantum, direction=ind.direction)
    if not estimates:
        return None
    return Nowcast(months=tuple(provisional), estimates=estimates,
                   printed=printed(provisional[-1]), total=total,
                   breadth=breadth, fits=fits)


# ------------------------------------------------------------------ backtest

@dataclass(frozen=True)
class Score:
    """One indicator's out-of-sample record."""
    key: str
    n: int
    rmse: float             # the model's change error
    rmse_no_change: float   # carrying the last reading forward
    brier: float            # month-over-month vote, the model
    brier_no_change: float  # the same, no change (a vote of a half)

    @property
    def gain(self) -> float:
        """Error cut against no change, as a fraction (0.10 = 10% lower)."""
        return 1.0 - self.rmse / self.rmse_no_change if self.rmse_no_change else 0.0


@dataclass(frozen=True)
class Backtest:
    start: date
    end: date
    months: int
    scores: tuple[Score, ...]
    #: RMSE of the provisional month's diffusion share, pp, unsmoothed, by
    #: basis: (this nowcast, the printed indicators alone, no-change votes).
    headline: dict[str, tuple[float, float, float]]


def _vote(move: float) -> float:
    return 1.0 if move > 0 else 0.0 if move < 0 else 0.5


def _share(votes: list[float]) -> float:
    return 100.0 * sum(votes) / len(votes)


def backtest(data: dict[str, list[tuple[date, float]]], held_out: tuple[str, ...],
             start: date = date(2006, 1, 1), end: date | None = None,
             change_months: int = labor.CHANGE_MONTHS) -> Backtest | None:
    """Replay the nowcast month by month: each month, hold back the indicators
    of `held_out` that would be estimated in it -- a monthly one every month, a
    quarterly survey in its survey months, the only months it is ever modelled
    -- fit on the months before, and score the estimate against the print. The
    same `_fit` and breadth the live estimate uses.

    On today's vintage: revisions since first print are in both sides of the
    fit, so it is a pseudo-real-time check, not a real-time one."""
    panel = _Panel(data, change_months)
    cols = [panel.col[k] for k in held_out if k in panel.col]
    if not cols:
        return None
    last = panel.row(end) if end else panel.X.shape[0] - 1
    errs = {j: [] for j in cols}
    base = {j: [] for j in cols}
    briers = {j: [] for j in cols}
    brier0 = {j: [] for j in cols}
    heads = {"mom": [], "yoy": []}
    tested = []
    for t in range(max(13, panel.row(start)), last + 1):
        held = [j for j in cols if panel.survey[t, j]]
        if not held or any(panel.shock[t, j] or not math.isfinite(panel.D[t, j])
                           for j in held):
            continue
        have = [j for j in range(len(panel.keys))
                if j not in held and math.isfinite(panel.X[t, j])]
        b = panel.breadth(have, t - 1)
        fits = {j: _fit(panel, j, b, t - 1) for j in held}
        xs = {j: panel.regressor(b, j)[t] for j in held}
        if any(f is None for f in fits.values()) or not all(map(math.isfinite, xs.values())):
            continue
        tested.append(t)
        printed = {"mom": [], "yoy": []}    # votes of the indicators in hand
        votes = {"mom": [], "yoy": []}      # (printed, estimated, no-change) votes
        for j in range(len(panel.keys)):
            if not math.isfinite(panel.X[t, j]):
                continue
            sgn = panel.direction[j]
            moves = {"mom": panel.X[t, j] - panel.X[t - 1, j],
                     "yoy": panel.X[t, j] - panel.X[t - 12, j]}
            if j not in held:
                for basis, move in moves.items():
                    if math.isfinite(move):
                        printed[basis].append(_vote(move * sgn))
                continue
            f, s = fits[j], int(panel.step[j])
            lag = panel.D[t - s, j]
            step_change = f.const + f.own * (lag if math.isfinite(lag) else 0.0) + f.breadth * xs[j]
            value = panel.X[t - s, j] + step_change
            q = _quantum(panel.X[:t, j])
            est = {"mom": expected_vote((value - panel.X[t - 1, j]) * sgn, f.sd, q),
                   "yoy": expected_vote((value - panel.X[t - 12, j]) * sgn, f.sd, q)}
            flat = {"mom": 0.5,
                    "yoy": expected_vote((panel.X[t - 1, j] - panel.X[t - 12, j]) * sgn, f.sd, q)}
            for basis, move in moves.items():
                if math.isfinite(move) and math.isfinite(est[basis]):
                    votes[basis].append((_vote(move * sgn), est[basis], flat[basis]))
            errs[j].append(panel.D[t, j] - step_change)
            base[j].append(panel.D[t, j])
            actual = _vote(moves["mom"] * sgn) if math.isfinite(moves["mom"]) else 0.5
            briers[j].append((est["mom"] - actual) ** 2)
            brier0[j].append((0.5 - actual) ** 2)
        for basis, mine in printed.items():
            if not mine:
                continue
            truth = _share(mine + [v[0] for v in votes[basis]])
            heads[basis].append((_share(mine + [v[1] for v in votes[basis]]) - truth,
                                 _share(mine) - truth,
                                 _share(mine + [v[2] for v in votes[basis]]) - truth))
    if not tested:
        return None

    def rms(v) -> float:
        return math.sqrt(float(np.mean(np.square(v)))) if len(v) else float("nan")

    scores = tuple(Score(panel.keys[j], len(errs[j]), rms(errs[j]), rms(base[j]),
                         float(np.mean(briers[j])) if briers[j] else float("nan"),
                         float(np.mean(brier0[j])) if brier0[j] else float("nan"))
                   for j in cols)
    headline = {basis: tuple(rms([row[i] for row in rows]) for i in range(3))
                for basis, rows in heads.items() if rows}
    return Backtest(panel.month(tested[0]), panel.month(tested[-1]), len(tested),
                    scores, headline)
