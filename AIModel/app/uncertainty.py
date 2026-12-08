"""How far real sales scatter around the forecast, and simulated futures.

Sales are not a straight line: a product that sells "2 a day" sells 0 on some days
and 5 on others, and some whole weeks run slow or busy. Two numbers per product and
store describe that, both measured on the 28 days the backtest hid from the model:

Festival and discount days are left out: both are forecast or measured
separately, and counting their extra sales as noise makes everyday orders
far too cautious.

- alpha (day-to-day spread): sales on a day follow a negative binomial around the
  forecast, variance = mean + alpha * mean^2. alpha = 0 is plain Poisson.
- sigma (week-to-week drift): the whole level can run above or below the forecast
  for a while; one lognormal factor per simulated future, with log-sd sigma.

Four weeks per series is too little to measure either on its own, so each series'
value is pulled towards its category's (more data, less pull).

simulate_demand() draws many possible futures from the forecast with this spread;
decisions.py plays those futures through the batches on the shelf.
"""

from __future__ import annotations

import warnings

import numpy as np

DEFAULT_ALPHA = 0.15
DEFAULT_SIGMA = 0.25
NEW_SERIES_SIGMA = 0.45   # under 4 weeks of history: the level itself is a guess
ALPHA_MAX = 3.0
SIGMA_MAX = 1.0
PRIOR_DAYS = 56           # how much a category's value counts, in days of data
PRIOR_WEEKS = 8


def _series_alpha(actual: np.ndarray, pred: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Method of moments, per series: (alpha, number of days used)."""
    ok = ~np.isnan(actual) & (pred > 1e-6)
    a = np.where(ok, actual, 0.0)
    m = np.where(ok, pred, 0.0)
    excess = ((a - m) ** 2 - m).sum(axis=1)
    scale = (m ** 2).sum(axis=1)
    with np.errstate(invalid="ignore", divide="ignore"):
        alpha = np.where(scale > 1e-6, excess / scale, np.nan)
    return np.clip(alpha, 0, ALPHA_MAX), ok.sum(axis=1)


def _series_sigma(actual: np.ndarray, pred: np.ndarray, alpha: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Week-level drift beyond what day-to-day noise explains: (sigma, weeks used)."""
    weeks = actual.shape[1] // 7
    logs, noise, used = [], [], []
    for w in range(weeks):
        a = actual[:, w * 7:(w + 1) * 7]
        p = pred[:, w * 7:(w + 1) * 7]
        ok = ~np.isnan(a)
        A = np.where(ok, a, 0).sum(axis=1)
        P = np.where(ok, p, 0).sum(axis=1)
        P2 = np.where(ok, p ** 2, 0).sum(axis=1)
        good = (ok.sum(axis=1) >= 4) & (P > 0.5)
        logs.append(np.where(good, np.log((A + 0.5) / (P + 0.5)), np.nan))
        # variance of log(A/P) that daily noise alone would cause
        with np.errstate(invalid="ignore", divide="ignore"):
            noise.append(np.where(good, (P + np.nan_to_num(alpha) * P2) / (P + 0.5) ** 2, np.nan))
        used.append(good)
    L = np.stack(logs, axis=1)
    N = np.stack(noise, axis=1)
    n = np.stack(used, axis=1).sum(axis=1)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        mean_sq = np.nanmean(L ** 2, axis=1)  # around 0: bias counts as drift too
        excess = mean_sq - np.nanmean(N, axis=1)
    sigma = np.sqrt(np.clip(np.nan_to_num(excess, nan=DEFAULT_SIGMA ** 2), 0, SIGMA_MAX ** 2))
    return np.where(n >= 2, sigma, np.nan), n


def _shrink(values: np.ndarray, n: np.ndarray, groups: np.ndarray, prior_n: float, default: float) -> np.ndarray:
    """Pull each series' value towards its group's typical value."""
    out = np.full(len(values), default, dtype=float)
    for g in np.unique(groups):
        members = groups == g
        v = values[members]
        w = n[members]
        ok = ~np.isnan(v) & (w > 0)
        group_value = float(np.average(v[ok], weights=w[ok])) if ok.sum() >= 3 else default
        own = np.where(ok, v, group_value)
        out[members] = (w * own + prior_n * group_value) / (w + prior_n)
    return out


def estimate_spread(panel, holdout) -> tuple[np.ndarray, np.ndarray]:
    """(alpha, sigma) per series. Without a backtest (too little history),
    defaults; young series get extra level uncertainty."""
    S = panel.qty.shape[0]
    history = panel.qty.shape[1] - panel.first_day
    if holdout is None:
        alpha = np.full(S, DEFAULT_ALPHA)
        sigma = np.full(S, DEFAULT_SIGMA)
    else:
        pred, actual = holdout
        # Festival days are forecast with their own uplift and missed by more; left
        # in, one Diwali week reads as months of everyday noise.
        from .forecasting import festival_intensity
        days = panel.dates[-actual.shape[1]:]
        festive = festival_intensity(days).max(axis=1) > 0
        if festive.sum() <= actual.shape[1] - 14:
            actual = np.where(festive[None, :], np.nan, actual)
        # The forecast is for the normal price; days on discount sell more by design
        # (that response is measured separately, in elasticity.py).
        discounted = panel.discount[:, -actual.shape[1]:] > 0
        actual = np.where(discounted, np.nan, actual)
        a, n_days = _series_alpha(actual, pred)
        alpha = _shrink(a, n_days, panel.category, PRIOR_DAYS, DEFAULT_ALPHA)
        s, n_weeks = _series_sigma(actual, pred, alpha)
        sigma = _shrink(s, n_weeks, panel.category, PRIOR_WEEKS, DEFAULT_SIGMA)
    sigma = np.where(history < 28, np.maximum(sigma, NEW_SERIES_SIGMA), sigma)
    return np.clip(alpha, 0, ALPHA_MAX), np.clip(sigma, 0.05, SIGMA_MAX)


def simulate_demand(mean: np.ndarray, alpha: float, sigma: float, weighed: bool, n: int,
                    rng: np.random.Generator, step_days: np.ndarray | None = None) -> np.ndarray:
    """Possible futures: (n x steps) demand. `mean` is the forecast per step; a step
    can cover several days (step_days), in which case its noise is that of a sum of
    days. One level factor per future makes slow and busy weeks stick together."""
    steps = len(mean)
    days = np.ones(steps) if step_days is None else np.asarray(step_days, dtype=float)
    level = rng.lognormal(-sigma ** 2 / 2, sigma, size=(n, 1)) if sigma > 0 else np.ones((n, 1))
    mu = np.maximum(mean[None, :] * level, 0)
    # alpha for a sum of d days with the same alpha is alpha / d
    a = alpha / days[None, :]
    if weighed:
        # loose items: a sum of many customers' weighed purchases (gamma)
        a = a + 0.67 / np.maximum(mu, 0.05) / days[None, :]
        shape = 1 / np.maximum(a, 1e-6)
        with np.errstate(invalid="ignore", divide="ignore"):
            out = rng.gamma(shape, np.where(mu > 0, mu / shape, 0))
        return np.where(mu > 0, out, 0.0)
    lam = mu
    if alpha > 0:
        shape = 1 / np.maximum(a, 1e-6)
        with np.errstate(invalid="ignore", divide="ignore"):
            lam = np.where(mu > 0, rng.gamma(shape, np.where(mu > 0, mu / shape, 1.0)), 0.0)
    return rng.poisson(lam).astype(float)
