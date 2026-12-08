"""Plays many possible futures of demand through the batches on a shelf.

Each future (path) is one way the coming days could go: demand from
uncertainty.simulate_demand(). Batches are sold in the server's order (received
first, then expiry); a batch can be sold while received <= day < expiry. Whatever
is left in a batch when it expires is waste.

Time runs in steps: one day each for the first weeks, then a week each, so a
shampoo bottle with two years of shelf life costs no more to simulate than milk.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

DAILY_STEPS = 28
MAX_DAYS = 365
EPS = 1e-9


def steps_until(last_day: int) -> tuple[np.ndarray, np.ndarray]:
    """(start day, length) of each step from today (day 0) to last_day."""
    last_day = int(min(max(last_day, 1), MAX_DAYS))
    starts, lengths = [], []
    day = 0
    while day < last_day:
        length = 1 if day < DAILY_STEPS else min(7, last_day - day)
        starts.append(day)
        lengths.append(length)
        day += length
    return np.array(starts), np.array(lengths)


def step_means(daily: np.ndarray, starts: np.ndarray, lengths: np.ndarray) -> np.ndarray:
    """Forecast per step. Past the end of the daily forecast, its last week's average."""
    tail = float(np.mean(daily[-7:])) if len(daily) else 0.0
    out = np.empty(len(starts))
    for k, (s, n) in enumerate(zip(starts, lengths)):
        days = np.arange(s, s + n)
        inside = days < len(daily)
        out[k] = daily[days[inside]].sum() + tail * (~inside).sum()
    return out


@dataclass
class Outcome:
    sold: np.ndarray      # (paths x batches)
    waste: np.ndarray     # left when the batch expired (within the simulated time)
    left: np.ndarray      # still sellable at the end of the simulated time
    lost: np.ndarray      # (paths,) demand nobody could serve (empty shelf)
    sell_out_step: np.ndarray  # (paths x batches) step the batch ran out, -1 if never


def play(stock: np.ndarray, received: np.ndarray, expiry: np.ndarray, demand: np.ndarray,
         starts: np.ndarray, lengths: np.ndarray, first: int | None = None,
         multiplier: np.ndarray | None = None) -> Outcome:
    """stock/received/expiry: per batch, in selling order (days from today).
    demand: (paths x steps). first: a batch put in front of the others (shelf
    rotation or a discounted batch). multiplier: (paths,) demand multiplier while
    `first` has stock (the discount's sales lift)."""
    n_paths, n_steps = demand.shape
    B = len(stock)
    remaining = np.tile(np.asarray(stock, dtype=float), (n_paths, 1))
    sold = np.zeros((n_paths, B))
    lost = np.zeros(n_paths)
    sell_out = np.full((n_paths, B), -1)
    order = list(range(B))
    if first is not None:
        order = [first] + [j for j in order if j != first]
    for k in range(n_steps):
        mid = starts[k] + lengths[k] / 2
        live = (received <= starts[k]) & (expiry > mid)
        d = demand[:, k].copy()
        boosted = first is not None and multiplier is not None and live[first]
        for j in order:
            if not live[j]:
                continue
            if boosted and j == first:
                # Discounted batch: while it lasts, shoppers buy `multiplier` times as
                # much. Once it runs out, the rest of the step's shoppers buy the
                # other batches at the normal rate (the boost does not carry over).
                want = d * multiplier
                take = np.minimum(remaining[:, j], want)
                with np.errstate(invalid="ignore", divide="ignore"):
                    served = np.where(want > EPS, take / want, 1.0)
                remaining[:, j] -= take
                sold[:, j] += take
                d = d * (1 - served)
                just_out = (remaining[:, j] <= EPS) & (sell_out[:, j] < 0) & (take > 0)
                sell_out[just_out, j] = k
                continue
            take = np.minimum(remaining[:, j], d)
            remaining[:, j] -= take
            sold[:, j] += take
            d -= take
            just_out = (remaining[:, j] <= EPS) & (sell_out[:, j] < 0) & (take > 0)
            sell_out[just_out, j] = k
        lost += d
    end = starts[-1] + lengths[-1] if n_steps else 0
    expired = expiry <= end
    waste = np.where(expired[None, :], remaining, 0.0)
    left = np.where(expired[None, :], 0.0, remaining)
    return Outcome(sold=sold, waste=waste, left=left, lost=lost, sell_out_step=sell_out)
