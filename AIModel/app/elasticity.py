"""How strongly each product's sales respond to a discount, learned from its sales.

Model: a discount d multiplies sales by (1 - d)^-e. e (the elasticity) is
different for every product: medicine barely reacts (e < 1), impulse snacks and
shampoo brands react strongly (e of 3 or more). It decides whether a discount
earns money, so it is measured per product, not assumed.

How: every day a product was discounted is compared with normal (undiscounted)
days of the same weekday a few weeks around it, in the same store. The log of
"sold / normal" against -log(1 - d) gives e for that product. Days right after a
discount are not used as "normal": shoppers who stocked up buy less then, which
would make discounts look stronger than they are. That after-dip is measured on
its own (pull_forward).

Few discount days measure e badly, so each product's value is pulled towards its
category (empirical Bayes): a product never discounted gets the category's value
with a wide uncertainty, which the report shows as "not known yet - test it".
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass

import numpy as np

from .forecasting import festival_intensity

DEPARTMENT_PRIOR = 1.8      # elasticity when a whole category has no discount history
PRIOR_SD = 0.9              # how unsure that guess is
CATEGORY_SPREAD = 0.6       # how much products of one category differ from each other
E_MAX = 6.0
BASE_OFFSETS = (14, 21, 28, 35)   # same weekday, at least two weeks from the discount


@dataclass
class Elasticity:
    mean: np.ndarray        # per product (index into `products`)
    sd: np.ndarray
    discount_days: np.ndarray   # discounted days seen (all stores)
    levels: np.ndarray          # distinct discount levels seen
    pull_forward: np.ndarray    # share of normal sales lost in the week after a discount
    products: list              # productIds, in the order above
    index: dict                 # productId -> row


def _baseline(Y: np.ndarray, clean: np.ndarray, t: int) -> np.ndarray:
    """Normal sales per series around day t: mean of clean same-weekday days."""
    T = Y.shape[1]
    cols = [t + s * o for o in BASE_OFFSETS for s in (-1, 1) if 0 <= t + s * o < T]
    if not cols:
        return np.full(Y.shape[0], np.nan)
    vals = np.where(clean[:, cols], Y[:, cols], np.nan)
    count = (~np.isnan(vals)).sum(axis=1)
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        mean = np.nanmean(vals, axis=1)
    return np.where(count >= 2, mean, np.nan)


def _fit(x: np.ndarray, y: np.ndarray, b: np.ndarray) -> tuple[float, float]:
    """Solve sum(y) = sum(b * exp(e * x)) for e (bisection; the right side grows
    with e). Variance from the Poisson information, scaled by the overdispersion."""
    target = y.sum()
    lo, hi = -2.0, E_MAX + 2
    for _ in range(50):
        mid = (lo + hi) / 2
        if (b * np.exp(mid * x)).sum() < target:
            lo = mid
        else:
            hi = mid
    e = (lo + hi) / 2
    mu = b * np.exp(e * x)
    info = (mu * x * x).sum()
    phi = max(1.0, float(((y - mu) ** 2 / np.maximum(mu, 0.1)).sum() / max(len(y) - 1, 1)))
    # x2: the "normal" level is itself an average of a few noisy days. Checked
    # against the sample data's hidden truth: the 90% range then holds the true
    # value about 9 times in 10.
    return e, (2 * phi / info if info > 0 else np.inf)


def estimate(panel) -> Elasticity:
    Y = panel.observed            # NaN on sold-out / empty days
    D = panel.discount
    S, T = Y.shape
    fest = festival_intensity(panel.dates).max(axis=1) > 0.3   # festival days distort both sides

    # "Clean" baseline days: observed, no discount, no festival, not within 7 days
    # after a discount.
    disc = D > 0.5
    after = np.zeros_like(disc)
    for k in range(1, 8):
        after[:, k:] |= disc[:, :-k]
    clean = ~np.isnan(Y) & ~disc & ~after & ~fest[None, :]

    products = sorted({p for p, _ in panel.keys})
    index = {p: i for i, p in enumerate(products)}
    row_product = np.array([index[p] for p, _ in panel.keys])
    P = len(products)
    obs = [[] for _ in range(P)]   # (x, sold, normal) per discounted day
    levels = [set() for _ in range(P)]
    dip_sum = np.zeros(P)
    dip_n = np.zeros(P)

    for t in range(T):
        if fest[t]:
            continue
        rows = np.nonzero(disc[:, t] & ~np.isnan(Y[:, t]))[0]
        if len(rows) == 0:
            continue
        base = _baseline(Y, clean, t)
        for i in rows:
            b = base[i]
            if np.isnan(b) or b < 0.2:
                continue
            j = row_product[i]
            obs[j].append((-np.log(1 - D[i, t] / 100), Y[i, t], b))
            levels[j].add(int(round(D[i, t] / 5) * 5))

    # After-dip: the 7 days after a discount ends, against normal sales.
    for i in range(S):
        d = disc[i]
        ends = np.nonzero(d[:-1] & ~d[1:])[0] + 1
        for e in ends:
            window = range(e, min(T, e + 7))
            base = _baseline(Y[i:i + 1], clean[i:i + 1], e)[0]
            if np.isnan(base) or base < 0.2:
                continue
            vals = [Y[i, t] for t in window if not np.isnan(Y[i, t]) and not d[t]]
            if len(vals) < 3:
                continue
            dip_sum[row_product[i]] += 1 - np.mean(vals) / base
            dip_n[row_product[i]] += 1

    # Per product: e such that the discounted days' total sales match normal sales
    # times the lift (a Poisson regression with the normal level as offset; unlike
    # averaging log ratios this is not dragged down by noisy small counts).
    e_hat = np.full(P, np.nan)
    var_hat = np.full(P, np.inf)
    n = np.array([len(o) for o in obs], dtype=float)
    for j in range(P):
        if len(obs[j]) < 2:
            continue
        x, y, b = (np.array(v) for v in zip(*obs[j]))
        e_hat[j], var_hat[j] = _fit(x, y, b)
    # Category priors from the products that have data.
    cat_of_product = np.full(P, -1)
    for i, (pid, _) in enumerate(panel.keys):
        cat_of_product[index[pid]] = panel.category[i]
    mean = np.zeros(P)
    sd = np.zeros(P)
    for c in np.unique(cat_of_product):
        members = cat_of_product == c
        ok = members & np.isfinite(var_hat) & (n >= 3)
        if ok.sum() >= 3:
            w = 1 / (var_hat[ok] + CATEGORY_SPREAD ** 2)
            prior = float(np.sum(w * e_hat[ok]) / np.sum(w))
            prior_sd = max(CATEGORY_SPREAD, float(np.sqrt(1 / np.sum(w))))
        else:
            prior, prior_sd = DEPARTMENT_PRIOR, PRIOR_SD
        own_prec = np.where(np.isfinite(var_hat[members]), 1 / var_hat[members], 0)
        prec = own_prec + 1 / prior_sd ** 2
        mean[members] = (own_prec * np.nan_to_num(e_hat[members]) + prior / prior_sd ** 2) / prec
        sd[members] = np.sqrt(1 / prec)

    with np.errstate(invalid="ignore", divide="ignore"):
        # Pull-forward pulled towards 0 (no dip) until several promotions show it.
        pull = np.where(dip_n > 0, dip_sum / (dip_n + 3), 0.0)
    return Elasticity(
        mean=np.clip(mean, 0, E_MAX),
        sd=sd,
        discount_days=n,
        levels=np.array([len(s) for s in levels]),
        pull_forward=np.clip(pull, 0, 0.6),
        products=products,
        index=index,
    )


def lift(e: np.ndarray | float, discount_pct: float) -> np.ndarray | float:
    """Sales multiplier for a discount, given elasticity e."""
    return np.power(1 - discount_pct / 100, -np.asarray(e))
