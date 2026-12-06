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
import warnings
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingRegressor

FESTIVALS = json.loads((Path(__file__).with_name("festivals.json")).read_text(encoding="utf-8"))["festivals"]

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

    sold_out, empty = _shelf_masks(keys, qty, dates, batches)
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

    return Panel(keys, dates, qty, observed, available, discount, price, category,
                 np.array([store_code[s] for _, s in keys]), is_weighed, shelf_life, first_day, categories)


def _shelf_masks(keys, qty, dates, batches: pd.DataFrame) -> tuple[np.ndarray, np.ndarray]:
    """(sold_out, empty): the shelf ran out during the day / had nothing all day.
    On a sold-out day true demand was higher than sales; on an empty day it is unknown.

    Replays the server's allocation: on day d a batch is on the shelf when
    received <= d < expiry, and sales take from batches in (received, expiry) order.
    Series without any batches (data uploaded without inventory) are never masked."""
    S, T = qty.shape
    mask = np.zeros((S, T), dtype=bool)
    empty = np.zeros((S, T), dtype=bool)
    if batches.empty:
        return mask, empty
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
        remaining = g["initial"].to_numpy().astype(float).copy()
        for d in range(T):
            live = np.nonzero((r <= d) & (e > d) & (remaining > EPS))[0]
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
    return mask, empty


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


def origin_stats(Y: np.ndarray, A: np.ndarray, P: np.ndarray, origins: np.ndarray, dates_start) -> dict:
    """What is known on each forecast date (S x O). The level - average daily sales
    over the last 4 weeks of days that had stock - scales every forecast for that
    series; the model only learns multipliers on top of it. (Momentum features were
    tried and dropped: with one year of history they chased seasonal trends.)"""
    m7 = _window_mean(A, origins, 7, 2)
    m28 = _window_mean(A, origins, 28, 10)
    m56 = _window_mean(A, origins, 56, 10)
    m91 = _window_mean(A, origins, 91, 10)
    level = m28
    for fallback in (m56, m91, m7):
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


def train(panel: Panel, until: int) -> HistGradientBoostingRegressor | None:
    """Learn to forecast 1..MAX_HORIZON days ahead from past forecast dates.
    Only targets before `until` on which demand was actually seen are used."""
    rng = np.random.default_rng(7)
    Y, D = panel.observed[:, :until], panel.discount[:, :until]
    candidates = np.arange(28, until)
    if len(candidates) == 0:
        return None
    stats_all = origin_stats(Y, panel.available[:, :until], panel.price[:, :until], candidates, panel.dates[0])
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
    Y = panel.observed[:, :origin]
    D = np.concatenate([panel.discount[:, :origin], np.full((S, horizon), float(discount))], axis=1)
    o = np.array([origin])
    stats = origin_stats(Y, panel.available[:, :origin], panel.price[:, :origin], o, panel.dates[0])
    out = np.zeros((S, horizon))
    for h in range(1, horizon + 1):
        X, level, _ = pair_features(panel, Y, D, stats, o, h)
        # No model yet: recent average. The multiplier is capped so a product
        # coming back from a near-zero level can't explode.
        pred = level if model is None else np.clip(model.predict(X), 0, MAX_RATIO) * level
        out[:, h - 1] = np.where(stats["stocked"][:, 0], np.maximum(pred, 0), 0.0)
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


def backtest(panel: Panel) -> dict | None:
    """Hide the last 28 days, forecast them, and compare with simple baselines."""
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
    return {
        "holdoutDays": BACKTEST_DAYS,
        "holdoutStart": panel.dates[cutoff].date().isoformat(),
        "model": score(pred),
        "baselines": {
            "last28DayAverage": score(flat),
            "sameWeekdayLast4Weeks": score(weekday),
        },
    }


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
        evaluate: bool = True) -> dict:
    panel = build_panel(sales, batches, products)
    T = panel.qty.shape[1]
    model = train(panel, T) if T >= MIN_HISTORY_FOR_MODEL else None
    daily = forecast(panel, model, T, horizon)
    history_days = T - panel.first_day
    return {
        "panel": panel,
        "forecastStartDate": (panel.dates[-1] + timedelta(days=1)).date(),
        "daily": daily,
        "historyDays": history_days,
        "usedModel": model is not None,
        "metrics": backtest(panel) if evaluate and model is not None else None,
        "discountLift": discount_lift(panel, model, T, daily),
        "trainingDays": int(T),
    }
