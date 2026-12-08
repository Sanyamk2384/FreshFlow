"""Daily demand forecasting for every product in every store.

One global model learns from all product-store series at once (a gradient boosted
tree with a Poisson loss). Each series is scaled by its own recent sales level, so
the model learns shapes - weekday, month, salary week, festivals, discounts, price
changes - that carry over between products, while the level keeps each forecast in
its own units (pieces or kg).

Days on which the shelf ran empty are not treated as "low demand": the stock is
replayed from the inventory batches exactly the way the server allocates sales, and
those days are left out of training and of the recent-level features.

Forecasting is direct, not recursive: everything known on the forecast date is frozen,
and "days ahead" plus the target day's calendar are inputs. Feeding forecasts back in
as history compounded small misses into large drifts. The same feature code serves
training (many past forecast dates) and forecasting (today), so the two cannot differ.
"""

from __future__ import annotations

import json
import math
import re
import warnings
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats as sps
from sklearn.ensemble import HistGradientBoostingRegressor

_CALENDAR = json.loads((Path(__file__).with_name("festivals.json")).read_text(encoding="utf-8"))
FESTIVALS = _CALENDAR["festivals"]
TAG_KEYWORDS = {tag: [re.compile(r"\b" + re.escape(w) + r"\b", re.I) for w in words]
                for tag, words in _CALENDAR.get("tagKeywords", {}).items()}
TAG_CATEGORIES = _CALENDAR.get("tagCategories", {})
PRIOR_TRUST = 0.75  # share of a festival's typical effect used before the product's own is known

BACKTEST_DAYS = 28
MIN_HISTORY_FOR_MODEL = 56   # days of data needed before the model is used at all
MIN_LEVEL = 0.05             # floor for a series' sales level (units/day)
DISCOUNT_LEVELS = [10, 15, 20, 25, 30, 40, 50]
EPS = 1e-6
MAX_RATIO = 8.0  # cap on "times the recent level", for features and forecasts


# --------------------------------------------------------------------------- data

@dataclass
class Panel:
    """Daily series on a shared date grid: one row per (product, store)."""
    keys: list            # [(productId, storeId)]
    dates: pd.DatetimeIndex
    qty: np.ndarray       # sold quantity (S x T)
    observed: np.ndarray  # qty with sold-out / empty-shelf days set to NaN (training targets)
    available: np.ndarray  # qty with only empty-shelf days set to NaN (for sales levels)
    discount: np.ndarray  # discount % on the day (S x T)
    price: np.ndarray     # list price, forward filled (S x T)
    category: np.ndarray  # int code per series
    store: np.ndarray     # int code per series
    is_weighed: np.ndarray
    shelf_life: np.ndarray
    first_day: np.ndarray  # index of first sale per series
    categories: list = field(default_factory=list)
    # True where the oldest batch on the shelf was close to its expiry: a discount
    # that day is most likely a clearance markdown, not a promotion.
    near_expiry: np.ndarray | None = None
    # How strongly each series' sales respond to a discount (elasticity, from
    # elasticity.py): used to turn discounted days back into full-price sales.
    response: np.ndarray | None = None
    # Demand: sales, except on sold-out days, where it is the expected demand given
    # that it was at least what sold (see unconstrain). NaN on empty-shelf days.
    demand: np.ndarray | None = None
    # Typical festival effect per series (S x festivals) from its tags, 1 = none:
    # used until the series has been through that festival in the data.
    festival_prior: np.ndarray | None = None


def build_panel(sales: pd.DataFrame, batches: pd.DataFrame, products: pd.DataFrame) -> Panel:
    """sales: productId, storeId, date, qty, revenue, discount (one row per series-day)
    batches: productId, storeId, initial, received, expiry, order (server allocation order)
    products: productId, category, unit, shelfLife"""
    start, end = sales["date"].min(), sales["date"].max()
    dates = pd.date_range(start, end, freq="D")
    T = len(dates)

    keys = sorted(set(zip(sales["productId"], sales["storeId"])))
    index = {k: i for i, k in enumerate(keys)}
    S = len(keys)
    day = ((sales["date"] - start).dt.days).to_numpy()
    row = np.array([index[k] for k in zip(sales["productId"], sales["storeId"])])

    qty = np.zeros((S, T))
    discount = np.zeros((S, T))
    price = np.full((S, T), np.nan)
    np.add.at(qty, (row, day), sales["qty"].to_numpy())
    discount[row, day] = sales["discount"].to_numpy()
    with np.errstate(divide="ignore", invalid="ignore"):
        list_price = sales["revenue"].to_numpy() / (sales["qty"].to_numpy() * (1 - sales["discount"].to_numpy() / 100))
    price[row, day] = np.where(np.isfinite(list_price), list_price, np.nan)
    price = pd.DataFrame(price).ffill(axis=1).bfill(axis=1).to_numpy()

    sold_out, empty, near_expiry = _shelf_masks(keys, qty, dates, batches)
    demand = unconstrain(qty, sold_out, empty)
    observed = qty.copy()
    observed[sold_out | empty] = np.nan
    available = qty.copy()
    available[empty] = np.nan

    info = products.set_index("productId")
    categories = sorted(products["category"].dropna().unique().tolist())
    cat_code = {c: i for i, c in enumerate(categories)}
    stores = sorted({s for _, s in keys})
    store_code = {s: i for i, s in enumerate(stores)}
    category = np.array([cat_code.get(info.at[p, "category"], -1) if p in info.index else -1 for p, _ in keys])
    is_weighed = np.array([1 if p in info.index and info.at[p, "unit"] in ("kg", "g") else 0 for p, _ in keys])
    shelf_life = np.array([float(info.at[p, "shelfLife"]) if p in info.index else np.nan for p, _ in keys])
    first_day = np.argmax(qty > 0, axis=1)

    panel = Panel(keys, dates, qty, observed, available, discount, price, category,
                  np.array([store_code[s] for _, s in keys]), is_weighed, shelf_life, first_day, categories,
                  near_expiry)
    from .elasticity import estimate  # imports this module
    learned = estimate(panel)
    panel.response = np.array([learned.mean[learned.index[p]] for p, _ in keys])
    panel.demand = demand
    names = info["name"] if "name" in info.columns else None
    tags = [product_tags(names.at[p] if names is not None and p in info.index else "",
                         info.at[p, "category"] if p in info.index else "") for p, _ in keys]
    panel.festival_prior = np.array([[_effect(fest, t) for fest in FESTIVALS] for t in tags]).reshape(S, len(FESTIVALS))
    return panel


def product_tags(name, category) -> set:
    """Festival tags from words in a product's name and from its category."""
    name = name if isinstance(name, str) else ""
    tags = {tag for tag, words in TAG_KEYWORDS.items() if any(w.search(name) for w in words)}
    return tags | set(TAG_CATEGORIES.get(category, []))


def _effect(fest: dict, tags: set) -> float:
    effect = 1.0
    for tag in tags:
        effect *= fest["effects"].get(tag, 1.0)
    return effect


UNCONSTRAIN_BLOCK = 28
UNCONSTRAIN_MAX = 2.0   # demand estimate at most this times the block's average sales
UNCONSTRAIN_ALPHA = 0.15  # day-to-day spread assumed when filling in sold-out days (uncertainty.DEFAULT_ALPHA)


def unconstrain(qty: np.ndarray, sold_out: np.ndarray, empty: np.ndarray) -> np.ndarray:
    """Demand behind the sales. On a sold-out day, sales only say demand was at
    least that much; a shop that runs out most days records its stock, not its
    customers, and a forecast built on that keeps the shelf short for ever.

    Per series and 4-week block, fit an average daily demand mu with sold-out days
    treated as "at least" (EM: a sold-out day counts as E[X | X >= sales], see
    _tail_mean), then put that on each sold-out day. When nearly every day sold out
    there is little to go on, so mu is capped at twice the block's average sales.
    Loose (kg) items are treated in 100 g steps."""
    S, T = qty.shape
    out = np.where(empty, np.nan, qty.astype(float))
    if not sold_out.any():
        return out
    for lo in range(0, T, UNCONSTRAIN_BLOCK):
        hi = min(T, lo + UNCONSTRAIN_BLOCK)
        cen = sold_out[:, lo:hi] & ~empty[:, lo:hi]
        rows = np.nonzero(cen.any(axis=1))[0]
        if not len(rows):
            continue
        q = qty[rows, lo:hi].astype(float)
        seen = ~empty[rows, lo:hi]
        c = cen[rows]
        # kg items: work in 100 g units so the count steps are small enough
        scale = np.where((np.abs(q - np.round(q)) > 1e-6).any(axis=1), 10.0, 1.0)[:, None]
        x = q * scale
        n = seen.sum(axis=1)
        avg = np.where(n > 0, np.where(seen, x, 0).sum(axis=1) / np.maximum(n, 1), 0)
        cap = np.maximum(avg * UNCONSTRAIN_MAX, 0.5)
        mu = np.maximum(avg, 0.5)
        for _ in range(25):
            e = _tail_mean(mu[:, None], x)
            filled = np.where(c, e, x)
            new = np.where(n > 0, np.where(seen, filled, 0).sum(axis=1) / np.maximum(n, 1), mu)
            new = np.minimum(new, cap)
            if np.max(np.abs(new - mu)) < 1e-3:
                mu = new
                break
            mu = new
        e = np.minimum(_tail_mean(mu[:, None], x), cap[:, None] * 1.5)
        block = np.where(c, np.maximum(e, x), x) / scale
        out[rows, lo:hi] = np.where(seen, block, np.nan)
    return out


def _tail_mean(mu: np.ndarray, c: np.ndarray, alpha: float = UNCONSTRAIN_ALPHA) -> np.ndarray:
    """E[X | X >= c] for X negative binomial with mean mu and variance mu + alpha mu^2
    (shoppers' days vary more than a Poisson count), c rounded down to a whole count.
    Uses x pmf(x; r, p) = mu pmf(x - 1; r + 1, p), so E[X; X >= k] = mu P(Y >= k - 1)."""
    k = np.floor(c)
    r = 1.0 / alpha
    p = r / (r + np.maximum(mu, 1e-9))
    with np.errstate(invalid="ignore", divide="ignore"):
        num = sps.nbinom.sf(k - 2, r + 1, p)   # P(Y >= k-1), Y ~ NB(r+1, p)
        den = sps.nbinom.sf(k - 1, r, p)       # P(X >= k)
        e = mu * num / den
    # far in the tail the ratio underflows: E[X | X >= k] is then about k
    return np.where(np.isfinite(e) & (den > 1e-12), np.maximum(e, k), k + 0.5)


def _shelf_masks(keys, qty, dates, batches: pd.DataFrame) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(sold_out, empty, near_expiry): the shelf ran out during the day / had nothing
    all day / its oldest batch had under 10% of its life (at least 2 days) left.
    On a sold-out day true demand was higher than sales; on an empty day it is unknown.

    Replays the server's allocation: on day d a batch is on the shelf when
    received <= d < expiry, and sales take from batches in (received, expiry) order.
    Series without any batches (data uploaded without inventory) are never masked."""
    S, T = qty.shape
    mask = np.zeros((S, T), dtype=bool)
    empty = np.zeros((S, T), dtype=bool)
    near = np.zeros((S, T), dtype=bool)
    if batches.empty:
        return mask, empty, near
    start = dates[0]
    b = batches.copy()
    b["r"] = (b["received"] - start).dt.days
    b["e"] = (b["expiry"] - start).dt.days
    b = b.sort_values(["productId", "storeId", "received", "expiry", "order"])
    groups = {k: g for k, g in b.groupby(["productId", "storeId"], sort=False)}

    for i, key in enumerate(keys):
        g = groups.get(key)
        if g is None:
            continue
        r, e = g["r"].to_numpy(), g["e"].to_numpy()
        window = np.maximum(2, np.round(0.1 * (e - r)))
        remaining = g["initial"].to_numpy().astype(float).copy()
        for d in range(T):
            live = np.nonzero((r <= d) & (e > d) & (remaining > EPS))[0]
            if len(live):
                near[i, d] = e[live[0]] - d <= window[live[0]]
            stock = remaining[live].sum()
            sold = qty[i, d]
            if stock <= EPS and sold <= EPS:
                empty[i, d] = True
            elif stock - sold <= EPS and stock + EPS >= sold:
                mask[i, d] = True
            left = sold
            for j in live:  # already in allocation order
                if left <= EPS:
                    break
                take = min(remaining[j], left)
                remaining[j] -= take
                left -= take
    return mask, empty, near


# ----------------------------------------------------------------------- features

def festival_intensity(days: pd.DatetimeIndex) -> np.ndarray:
    """(T x F): 1 on the festival day, ramping up over the days before it."""
    out = np.zeros((len(days), len(FESTIVALS)))
    ordinal = np.array([d.toordinal() for d in days])
    for f, fest in enumerate(FESTIVALS):
        for ds in fest["dates"]:
            offset = date.fromisoformat(ds).toordinal() - ordinal  # days until the festival
            inside = (offset <= fest["before"]) & (offset >= -fest["after"])
            ramp = np.where(offset <= 0, 1.0, 1 - (offset - 1) / (fest["before"] + 1) * 0.6)
            out[:, f] = np.maximum(out[:, f], np.where(inside, ramp, 0))
    return out


def festival_uplifts(Y: np.ndarray, dates_start) -> list[list[tuple[int, np.ndarray]]]:
    """For each festival, each past occurrence in the data: (index of the day after
    its window, per-series uplift = sales in the window / normal sales in the 4 weeks
    before it). NaN where a series had too little data."""
    T = Y.shape[1]
    out = []
    start_ord = pd.Timestamp(dates_start).toordinal()
    for fest in FESTIVALS:
        seen = []
        for ds in fest["dates"]:
            d = date.fromisoformat(ds).toordinal() - start_ord
            lo, hi = d - fest["before"], d + fest["after"] + 1
            if lo - 28 < 0 or hi > T:
                continue
            with warnings.catch_warnings():
                warnings.simplefilter("ignore", RuntimeWarning)
                during = np.nanmean(Y[:, lo:hi], axis=1)
                before = np.nanmean(Y[:, lo - 28:lo], axis=1)
            with np.errstate(invalid="ignore", divide="ignore"):
                uplift = np.where(before > MIN_LEVEL, during / before, np.nan)
            seen.append((hi, np.clip(uplift, 0, MAX_RATIO)))
        out.append(seen)
    return out


def _window_mean(Y: np.ndarray, t: np.ndarray, k: int, min_n: int) -> np.ndarray:
    """Mean of the non-NaN values in Y[:, t-k:t] for each t (columns), NaN if too few."""
    filled = np.nan_to_num(Y)
    seen = (~np.isnan(Y)).astype(float)
    C = np.concatenate([np.zeros((Y.shape[0], 1)), np.cumsum(filled, axis=1)], axis=1)
    N = np.concatenate([np.zeros((Y.shape[0], 1)), np.cumsum(seen, axis=1)], axis=1)
    lo = np.maximum(t - k, 0)
    total = C[:, t] - C[:, lo]
    count = N[:, t] - N[:, lo]
    with np.errstate(invalid="ignore", divide="ignore"):
        return np.where(count >= min_n, total / np.maximum(count, 1), np.nan)


MAX_HORIZON = 35          # training covers 1..35 days ahead (longer forecasts reuse the last step)
ORIGINS_PER_HORIZON = 24  # training forecast dates sampled per horizon
ROW_SAMPLE = 0.6          # share of series kept per sampled date (keeps training fast)

FEATURES = [
    "ahead", "log_level", "avail28", "fest_uplift_seen", "discount", "price_ratio",
    "dow", "salary_week",
    "category", "store", "is_weighed", "shelf_life", "age",
] + [f"fest_{i}" for i in range(len(FESTIVALS))]
CATEGORICAL = ["category", "store", "dow"]
# Not used: month / day-of-year (with one year of data they describe months the
# model has seen once, and it extrapolated badly) and the day of the month (with the
# weekday it fingerprints single training dates).


def origin_stats(Y: np.ndarray, A: np.ndarray, P: np.ndarray, origins: np.ndarray, dates_start,
                 D: np.ndarray | None = None, response: np.ndarray | None = None) -> dict:
    """What is known on each forecast date (S x O). The level - average daily sales
    over the last 4 weeks of days that had stock - scales every forecast for that
    series; the model only learns multipliers on top of it. (Momentum features were
    tried and dropped: with one year of history they chased seasonal trends.)

    Discounted days count at what they would have sold at full price (sales divided
    by the product's learned discount response): a shop that marks a product down
    most days would otherwise teach the model that the marked-down rate is normal,
    and every forecast at full price would be too high."""
    if D is not None and response is not None:
        A = A * (1 - np.clip(D, 0, 90) / 100) ** response[:, None]
    m7 = _window_mean(A, origins, 7, 2)
    level = _window_mean(A, origins, 28, 10)
    for fallback in (_window_mean(A, origins, 56, 10), _window_mean(A, origins, 91, 10), m7):
        level = np.where(np.isnan(level), fallback, level)
    # Not stocked for 3 months (out of season, delisted): forecast nothing.
    stocked = ~np.isnan(level)
    level = np.maximum(np.nan_to_num(level, nan=MIN_LEVEL), MIN_LEVEL)
    median_price = np.nanmedian(P, axis=1, keepdims=True)
    return {
        "level": level,
        "stocked": stocked,
        "avail28": _window_mean((~np.isnan(Y)).astype(float), origins, 28, 1),
        "price_ratio": np.clip(P[:, np.maximum(origins - 1, 0)] / median_price, 0.5, 2.0),
        "uplifts": festival_uplifts(Y, dates_start),
    }


def pair_features(panel: Panel, Y: np.ndarray, D: np.ndarray, stats: dict, origins: np.ndarray,
                  h: int) -> tuple[pd.DataFrame, np.ndarray, np.ndarray]:
    """Features for forecasting day origin+h-1 from each origin (all series).
    Returns the frame (series-major), each row's level, and the target day indices."""
    S, O = Y.shape[0], len(origins)
    t = origins + h - 1
    day_dates = pd.DatetimeIndex(panel.dates[0] + pd.to_timedelta(t, unit="D"))

    fest = festival_intensity(day_dates)
    # This product's own jump at the same festival last time (if the data has it),
    # weighted by how strong the festival is on the target day.
    seen_uplift = np.zeros((S, O))  # 0 = no extra jump known
    for f, occurrences in enumerate(stats["uplifts"]):
        active = fest[:, f] > 0
        if not active.any():
            continue
        for j, o in enumerate(origins):
            if not active[j]:
                continue
            past = [u for end, u in occurrences if end <= o]
            if past:
                seen_uplift[:, j] += np.nan_to_num(fest[j, f] * (past[-1] - 1))
    dow = day_dates.dayofweek.to_numpy()
    rep = lambda v: np.repeat(v[:, None], O, axis=1)  # per-series -> S x O
    tile = lambda v: np.tile(v[None, :], (S, 1))       # per-day -> S x O
    level = stats["level"]

    # Days ahead in coarse steps: recent swings fade with distance, but exact day
    # counts would be learned from too few training dates.
    ahead = 0 if h == 1 else 1 if h <= 3 else 2 if h <= 7 else 3 if h <= 14 else 4
    cols = {
        "ahead": np.full((S, O), ahead),
        "log_level": np.log(level),
        "avail28": stats["avail28"],
        "fest_uplift_seen": seen_uplift,
        "discount": D[:, t],
        "price_ratio": stats["price_ratio"],
        "dow": tile(dow),
        "salary_week": tile((day_dates.day.to_numpy() <= 7).astype(float)),
        "category": rep(panel.category),
        "store": rep(panel.store),
        "is_weighed": rep(panel.is_weighed),
        "shelf_life": rep(panel.shelf_life),
        "age": origins[None, :] - panel.first_day[:, None],
    }
    for f in range(fest.shape[1]):
        cols[f"fest_{f}"] = tile(fest[:, f])
    frame = pd.DataFrame({k: np.asarray(v, dtype=float).ravel() for k, v in cols.items()})
    return frame[FEATURES], level.ravel(), t


def _new_model() -> HistGradientBoostingRegressor:
    return HistGradientBoostingRegressor(
        loss="poisson",
        learning_rate=0.06,
        max_iter=400,
        max_leaf_nodes=31,
        min_samples_leaf=300,
        l2_regularization=1.0,
        categorical_features=[FEATURES.index(c) for c in CATEGORICAL],
        # More discount can only mean more sales, never fewer.
        monotonic_cst=[1 if f == "discount" else 0 for f in FEATURES],
        early_stopping=True,
        validation_fraction=0.1,
        n_iter_no_change=25,
        random_state=42,
    )


def _targets(panel: Panel, until: int) -> np.ndarray:
    """What the model learns to forecast: demand (sold-out days estimated)."""
    return (panel.demand if panel.demand is not None else panel.observed)[:, :until]


def _levels(panel: Panel, until: int) -> np.ndarray:
    return (panel.demand if panel.demand is not None else panel.available)[:, :until]


def train(panel: Panel, until: int) -> HistGradientBoostingRegressor | None:
    """Learn to forecast 1..MAX_HORIZON days ahead from past forecast dates.
    Only targets before `until` on which demand was actually seen are used."""
    rng = np.random.default_rng(7)
    Y, D = _targets(panel, until), panel.discount[:, :until]
    candidates = np.arange(28, until)
    if len(candidates) == 0:
        return None
    stats_all = origin_stats(Y, _levels(panel, until), panel.price[:, :until], candidates, panel.dates[0],
                             panel.discount[:, :until], panel.response)
    frames, targets, weights = [], [], []
    for h in range(1, MAX_HORIZON + 1):
        valid = np.nonzero(candidates + h - 1 < until)[0]
        if len(valid) == 0:
            continue
        pick = np.sort(rng.choice(valid, size=min(ORIGINS_PER_HORIZON, len(valid)), replace=False))
        stats = {k: (v if k == "uplifts" else v[:, pick]) for k, v in stats_all.items()}
        X, level, t = pair_features(panel, Y, D, stats, candidates[pick], h)
        y = Y[:, t].ravel()
        keep = ~np.isnan(y) & (candidates[pick][None, :] > panel.first_day[:, None]).ravel()
        keep &= rng.random(len(y)) < ROW_SAMPLE
        frames.append(X[keep])
        targets.append(y[keep] / level[keep])
        weights.append(level[keep])
    if not frames or sum(len(f) for f in frames) < 500:
        return None
    model = _new_model()
    model.fit(pd.concat(frames, ignore_index=True), np.concatenate(targets), sample_weight=np.concatenate(weights))
    return model


def forecast(panel: Panel, model, origin: int, horizon: int, discount: float = 0.0) -> np.ndarray:
    """Daily forecast (S x horizon) for the days from index `origin`, using only the
    history before it. `discount` is the % assumed on every future day."""
    S = panel.qty.shape[0]
    Y = _targets(panel, origin)
    D = np.concatenate([panel.discount[:, :origin], np.full((S, horizon), float(discount))], axis=1)
    o = np.array([origin])
    stats = origin_stats(Y, _levels(panel, origin), panel.price[:, :origin], o, panel.dates[0],
                         panel.discount[:, :origin], panel.response)
    out = np.zeros((S, horizon))
    prior = festival_boost(panel, stats["uplifts"], origin, horizon)
    for h in range(1, horizon + 1):
        X, level, _ = pair_features(panel, Y, D, stats, o, h)
        # No model yet: recent average. The multiplier is capped so a product
        # coming back from a near-zero level can't explode.
        pred = level if model is None else np.clip(model.predict(X), 0, MAX_RATIO) * level
        out[:, h - 1] = np.where(stats["stocked"][:, 0], np.maximum(pred * prior[:, h - 1], 0), 0.0)
    return out


def festival_boost(panel: Panel, uplifts, origin: int, horizon: int) -> np.ndarray:
    """(S x horizon) multiplier for festivals the series has not been through in the
    data: the festival's typical effect for its tags (festivals.json), ramped like the
    calendar and trusted at PRIOR_TRUST. A series with its own past uplift for that
    festival gets 1 (the model uses its own number)."""
    S = panel.qty.shape[0]
    out = np.ones((S, horizon))
    if panel.festival_prior is None:
        return out
    days = pd.date_range(panel.dates[0] + pd.Timedelta(days=int(origin)), periods=horizon, freq="D")
    fest = festival_intensity(days)  # horizon x F
    for f in range(fest.shape[1]):
        if not (fest[:, f] > 0).any():
            continue
        past = [u for end, u in uplifts[f] if end <= origin]
        known = ~np.isnan(past[-1]) if past else np.zeros(S, dtype=bool)
        effect = np.where(known, 1.0, panel.festival_prior[:, f])
        out *= 1 + (effect[:, None] - 1) * fest[None, :, f] * PRIOR_TRUST
    return out


# ------------------------------------------------------------------------ results

def _wape(actual: np.ndarray, predicted: np.ndarray) -> float | None:
    ok = ~np.isnan(actual)
    total = np.abs(actual[ok]).sum()
    return None if total <= 0 else float(np.abs(actual[ok] - predicted[ok]).sum() / total)


def _bias(actual: np.ndarray, predicted: np.ndarray) -> float | None:
    ok = ~np.isnan(actual)
    total = actual[ok].sum()
    return None if total <= 0 else float((predicted[ok].sum() - total) / total)


def backtest(panel: Panel) -> tuple[dict, np.ndarray, np.ndarray] | None:
    """Hide the last 28 days, forecast them, and compare with simple baselines.
    Returns (metrics, forecast, actual) - the last two (S x 28) also tell how far
    real sales scatter around the forecast (see uncertainty.py)."""
    T = panel.qty.shape[1]
    cutoff = T - BACKTEST_DAYS
    if cutoff < MIN_HISTORY_FOR_MODEL:
        return None
    model = train(panel, cutoff)
    pred = forecast(panel, model, cutoff, BACKTEST_DAYS)
    actual = panel.observed[:, cutoff:]

    t = np.array([cutoff])
    flat = _window_mean(panel.observed, t, 28, 1)
    flat = np.repeat(np.nan_to_num(flat), BACKTEST_DAYS, axis=1)
    weekday = np.zeros_like(pred)
    for h in range(BACKTEST_DAYS):
        lags = [panel.observed[:, cutoff - k + (h % 7)] for k in (7, 14, 21, 28)]
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", RuntimeWarning)
            weekday[:, h] = np.nan_to_num(np.nanmean(np.stack(lags), axis=0))

    # What matters for waste is the total sold before a batch expires, so also
    # score weekly totals per series.
    def weekly(a):
        a = np.where(np.isnan(actual), np.nan, a)
        return np.stack([np.nansum(a[:, w * 7:(w + 1) * 7], axis=1) for w in range(BACKTEST_DAYS // 7)], axis=1)

    act_week = weekly(actual)
    score = lambda p: {
        "dailyWape": _wape(actual, p),
        "weeklyWape": _wape(act_week, weekly(p)),
        "bias": _bias(actual, p),
    }
    metrics = {
        "holdoutDays": BACKTEST_DAYS,
        "holdoutStart": panel.dates[cutoff].date().isoformat(),
        "model": score(pred),
        "baselines": {
            "last28DayAverage": score(flat),
            "sameWeekdayLast4Weeks": score(weekday),
        },
    }
    return metrics, pred, actual


def discount_lift(panel: Panel, model, origin: int, base: np.ndarray) -> list[dict]:
    """How much more sells per day at each discount, by category (from the model)."""
    if model is None:
        return []
    horizon = 7
    rows = []
    base7 = base[:, :horizon].sum(axis=1)
    lifts = {}
    for pct in DISCOUNT_LEVELS:
        with_discount = forecast(panel, model, origin, horizon, discount=pct).sum(axis=1)
        with np.errstate(invalid="ignore", divide="ignore"):
            lifts[pct] = np.where(base7 > EPS, with_discount / base7, np.nan)
    for code, name in enumerate(panel.categories):
        members = panel.category == code
        if not members.any():
            continue
        best = 1.0
        levels = []
        for pct in DISCOUNT_LEVELS:
            values = lifts[pct][members]
            values = values[np.isfinite(values)]
            m = float(np.median(values)) if len(values) else 1.0
            best = max(best, m)  # never less lift for a bigger discount
            levels.append({"discount": pct, "multiplier": round(best, 3)})
        rows.append({"category": name, "lifts": levels})
    return rows


def run(sales: pd.DataFrame, batches: pd.DataFrame, products: pd.DataFrame, horizon: int,
        evaluate: bool = True, lifts: bool = True) -> dict:
    panel = build_panel(sales, batches, products)
    T = panel.qty.shape[1]
    model = train(panel, T) if T >= MIN_HISTORY_FOR_MODEL else None
    daily = forecast(panel, model, T, horizon)
    history_days = T - panel.first_day
    tested = backtest(panel) if evaluate and model is not None else None
    return {
        "panel": panel,
        "model": model,
        "forecastStartDate": (panel.dates[-1] + timedelta(days=1)).date(),
        "daily": daily,
        "historyDays": history_days,
        "usedModel": model is not None,
        "metrics": tested[0] if tested else None,
        "holdout": (tested[1], tested[2]) if tested else None,
        "discountLift": discount_lift(panel, model, T, daily) if lifts else [],
        "trainingDays": int(T),
    }
