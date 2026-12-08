"""Replays the last weeks of a demo account three ways, on the same customers, to
measure what following FreshFlow's suggestions would have changed.

    python replay.py --persona bulk-buyer            # last 91 days
    python replay.py --persona fresh-corner --days 63
    python replay.py --persona mega-mart --products 60   # a random subset (faster)
    python replay.py --persona bulk-buyer --worst 8      # also list the worst product-stores
    python replay.py --persona fresh-corner --trace DAI-004:FC-01   # FreshFlow's daily view of one

Uses the generated files in sample-data/users/<id>/ and their truth.json.gz (the
true average demand of every product, store and day, and each product's true
response to discounts). The history before the window is the real generated
data; from the first replayed day on, each policy runs the store itself:

- owner:   the owner's own habits, as the generator simulates them (their order
           sizes, their markdown style)
- rules:   common fixed shelf-life rules: re-order 2 weeks' average sales, mark
           down near expiry by a fixed schedule
- freshflow: the daily suggestions followed: orders (on the product's order days),
           batch discounts / selling first, and donating what is still left. For
           products with no sales in the last 4 weeks (new, or back in season) the
           report asks the owner to order by eye, so there the owner's habit is used.

All three see the same customers: every product-store-day has fixed random
numbers, so a day that is busy for one policy is busy for all. Planned promotions
and price tests are left out for all three, and so are moves between stores, so
the comparison is about ordering and clearing stock. Deliveries arrive the morning
they are ordered, as in the generated data; the supplier misses the same deliveries
for every policy. Lost sales are only counted on days the product could be
ordered or still had stock (not before a launch, after it was dropped, or when the
shop was closed).

Prints a table and writes replay-results/<persona>.json.
"""

from __future__ import annotations

import argparse
import gzip
import json
import time
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from scipy import stats

from app import elasticity as elasticity_model
from app.data import DEPARTMENT_OF
from app.decisions import Context, Engine, shelf_group
from app.forecasting import build_panel, forecast, run, train
from app.uncertainty import estimate_spread

ROOT = Path(__file__).resolve().parent
USERS = ROOT.parent / "sample-data" / "users"
REFRESH_DAYS = 7      # forecast refreshed weekly
RETRAIN_DAYS = 28     # model retrained every 4 weeks
COUNT_SHAPE = 8       # generator's day-to-day spread for counts (gamma-Poisson)
SOLD_OUT_BUMP = 1.3   # generator's owner remembers a sold-out day as 30% more
TRACE = None          # (sku, store) from --trace


# ------------------------------------------------------------------ inputs

def load(persona: str, keep_products: int | None, seed: int):
    folder = USERS / persona
    truth = json.load(gzip.open(folder / "truth.json.gz"))
    products = pd.read_csv(folder / "products.csv", dtype={"sku": str, "barcode": str})
    sales = pd.concat([pd.read_csv(f) for f in sorted((folder / "sales").glob("*.csv"))], ignore_index=True)
    inventory = pd.concat([pd.read_csv(f) for f in sorted((folder / "inventory").glob("*.csv"))], ignore_index=True)
    sales["date"] = pd.to_datetime(sales["date"])
    inventory["received_date"] = pd.to_datetime(inventory["received_date"])
    inventory["expiry_date"] = pd.to_datetime(inventory["expiry_date"])
    if keep_products:
        rng = np.random.default_rng(seed)
        skus = sorted(products["sku"])
        chosen = set(rng.choice(skus, size=min(keep_products, len(skus)), replace=False))
        products = products[products["sku"].isin(chosen)]
        sales = sales[sales["sku"].isin(chosen)]
        inventory = inventory[inventory["sku"].isin(chosen)]
        truth["series"] = [s for s in truth["series"] if s["sku"] in chosen]
    return truth, products, sales, inventory


@dataclass
class Batch:
    id: str
    received: int          # day index
    expiry: int
    qty: float
    remaining: float
    discount: float = 0.0  # today's suggested discount (freshflow) / markdown
    first: bool = False    # put in front (sell first)
    donate: bool = False   # planned donation of what is left


@dataclass
class Series:
    key: tuple
    product: dict
    mean: np.ndarray        # true demand per day (no discount)
    elasticity: float
    review: int             # owner's days between orders
    over: float             # owner's over-ordering factor
    orderable: str = ""     # per day: 1 can order, 0 cannot, s out of season
    batches: list = field(default_factory=list)
    sales: list = field(default_factory=list)   # (day, qty, revenue, discount)
    receipts: list = field(default_factory=list)  # (day, qty, expiry)
    next_review: int = 0
    seen: dict = field(default_factory=dict)    # day -> sales as the owner remembers them
    season_from: int = 0    # first day back in season (the owner's memory starts here)
    lost: float = 0.0       # demand not served (units)
    unsold_cost: float = 0.0  # left at expiry, at cost


@dataclass
class Totals:
    received: float = 0.0
    received_cost: float = 0.0
    sold: float = 0.0
    revenue: float = 0.0
    wasted: float = 0.0
    wasted_cost: float = 0.0
    donated: float = 0.0
    donated_cost: float = 0.0
    lost: float = 0.0
    lost_margin: float = 0.0
    demand: float = 0.0
    deliveries: int = 0
    end_stock_cost: float = 0.0
    start_stock_cost: float = 0.0
    by_group: dict = field(default_factory=dict)   # shelf-life group -> [demand, lost, wasted cost]


# ------------------------------------------------------------------ the store

def safety_days(shelf_life):
    return 0.35 if shelf_life <= 4 else 1 if shelf_life <= 15 else 4 if shelf_life <= 180 else 7


def standard_markdown(product, days_left):
    life = product["shelfLife"]
    window = 1 if life <= 4 else 2 if life <= 15 else 7 if life <= 90 else round(life * 0.08)
    if days_left > window:
        return 0
    base = [20, 30, 40] if product["department"] == "Fresh" else [10, 15, 25]
    return base[min(2, window - days_left)]


def late_deep_markdown(product, days_left):
    life = product["shelfLife"]
    window = 1 if life <= 15 else 3 if life <= 90 else 10
    if days_left > window:
        return 0
    return 50 if days_left <= -(-window // 2) else 40


class Store:
    """One policy's copy of the store: stock, orders, sales."""

    def __init__(self, name, series, start, days, noise, habits):
        self.name = name
        self.series = series
        self.start = start
        self.days = days
        self.noise = noise
        self.habits = habits
        self.t = Totals()

    def day_demand(self, s: Series, t: int, multiplier: float) -> float:
        mean = s.mean[t] * multiplier
        u, g = self.noise[s.key][0][t], self.noise[s.key][1][t]
        if mean <= 0:
            return 0.0
        if s.product["unit"] in ("kg", "g"):
            shape = max(1.5, mean * 1.5)
            return round(float(stats.gamma.ppf(u, shape) / shape * mean), 3)
        return float(stats.poisson.ppf(u, mean * g))

    def deliver(self, s: Series, t: int, qty: float) -> bool:
        """False when nothing came (not orderable, or the supplier missed it)."""
        if qty <= 0 or (s.orderable and s.orderable[t] != "1"):
            return False
        if self.noise[s.key][2][t] < self.habits.get("missedDeliveries", 0):
            s.next_review = t + 1  # supplier did not come: try again tomorrow
            return False
        p = s.product
        life_u = self.noise[s.key][3][t]
        if p["department"] == "Fresh":
            life = p["shelfLife"] - (1 if life_u < 0.2 else 0)
        else:
            life = max(3, round(p["shelfLife"] * (0.55 + 0.4 * life_u)))
        b = Batch(f"R{t}-{s.key[0]}-{s.key[1]}", t, t + max(1, int(life)), qty, qty)
        s.batches.append(b)
        s.receipts.append((t, qty, b.expiry))
        self.t.received += qty
        self.t.received_cost += qty * p["cost"]
        self.t.deliveries += 1
        return True

    def sell(self, s: Series, t: int):
        live = [b for b in s.batches if b.remaining > 1e-9 and b.received <= t < b.expiry]
        live.sort(key=lambda b: (not b.first, b.discount == 0, b.received, b.expiry))
        p = s.product
        front = live[0] if live else None
        pct = front.discount if front else 0.0
        multiplier = (1 - pct / 100) ** -s.elasticity if pct else 1.0
        base_demand = self.day_demand(s, t, 1.0)
        want = self.day_demand(s, t, multiplier) if pct else base_demand
        if s.orderable[t] == "0" and not live:
            return  # discontinued / not launched / closed, and nothing left: no sale to lose
        self.t.demand += base_demand
        g = self.t.by_group.setdefault(shelf_group(p["shelfLife"])[0], [0.0, 0.0, 0.0])
        g[0] += base_demand
        sold_total, revenue = 0.0, 0.0
        left = want
        for b in live:
            if left <= 1e-9:
                break
            take = min(b.remaining, left)
            b.remaining -= take
            price = p["price"] * (1 - b.discount / 100)
            revenue += take * price
            sold_total += take
            left -= take
            if b is front and pct and b.remaining <= 1e-9:
                # the boost ends with the discounted batch: the rest of the day's
                # shoppers buy at the normal rate
                left = left / multiplier
        lost = max(0.0, left)
        g[1] += lost
        self.t.sold += sold_total
        self.t.revenue += revenue
        self.t.lost += lost
        s.lost += lost
        self.t.lost_margin += lost * (p["price"] - p["cost"])
        if sold_total > 0:
            s.sales.append((t, sold_total, revenue, pct))
        # as in the generator: a day that sold out is remembered as a bit more
        s.seen[t] = max(sold_total * SOLD_OUT_BUMP, sold_total + 1) if lost > 1e-9 else sold_total

    def expire(self, s: Series, t: int):
        for b in s.batches:
            if b.expiry == t + 1 and b.remaining > 1e-9:
                cost = b.remaining * s.product["cost"]
                s.unsold_cost += cost
                if b.donate:
                    self.t.donated += b.remaining
                    self.t.donated_cost += cost
                else:
                    self.t.wasted += b.remaining
                    self.t.wasted_cost += cost
                    self.t.by_group.setdefault(shelf_group(s.product["shelfLife"])[0], [0.0, 0.0, 0.0])[2] += cost
                b.remaining = 0.0
        s.batches = [b for b in s.batches if b.remaining > 1e-9 or b.expiry > t + 1]

    def habit_order(self, s: Series, t: int, review: int, over: float):
        """Re-order recent sales x (days until the next order + a buffer). Before
        there are 7 days to go by (new, or back in season) the owner guesses: the
        replay uses the true demand for that guess."""
        if t < s.next_review or s.orderable[t] != "1":
            return
        p = s.product
        s.next_review = t + review
        avg = self.recent_avg(s, t)
        plan = avg if avg is not None else s.mean[t]
        qty = plan * (review + safety_days(p["shelfLife"])) * over - self.stock(s, t)
        qty = max(1, round(qty)) if p["unit"] == "kg" else int(np.ceil(qty))
        self.deliver(s, t, qty)

    def stock(self, s: Series, t: int) -> float:
        return sum(b.remaining for b in s.batches if b.received <= t < b.expiry)

    def recent_avg(self, s: Series, t: int) -> float | None:
        days = [d for d in range(max(0, t - 14, s.season_from), t)]
        if len(days) < 7:
            return None
        return sum(s.seen.get(d, 0.0) for d in days) / len(days)

    def end(self):
        for s in self.series.values():
            self.t.end_stock_cost += sum(b.remaining for b in s.batches if b.expiry > self.days) * s.product["cost"]


# ------------------------------------------------------------------ policies

class Habit(Store):
    """Owner or fixed rules: re-order recent sales x (days between orders + buffer)."""

    def __init__(self, *a, over: bool, markdown, **k):
        super().__init__(*a, **k)
        self.over = over
        self.markdown = markdown

    def morning(self, t):
        for s in self.series.values():
            p = s.product
            if s.orderable[t] == "s":
                s.season_from = t + 1
            self.habit_order(s, t, s.review if self.over else rules_review(p["shelfLife"]),
                             s.over if self.over else 1.0)
            for b in s.batches:
                b.discount = 0.0
            live = sorted([b for b in s.batches if b.remaining > 1e-9 and b.received <= t < b.expiry],
                          key=lambda b: (b.received, b.expiry))
            if live:
                live[0].discount = self.markdown(p, live[0].expiry - t)


def rules_review(shelf_life):
    return 1 if shelf_life <= 4 else 2 if shelf_life <= 7 else 3 if shelf_life <= 15 else 7 if shelf_life <= 45 else 10 if shelf_life <= 180 else 14


class FreshFlow(Store):
    """Follows the daily suggestions."""

    def __init__(self, *a, base_date, products, stores, history, inventory, spread, **k):
        super().__init__(*a, **k)
        self.base_date = base_date
        self.products = products
        self.stores = stores
        self.history_sales = history      # real sales before the window (frame)
        self.history_batches = inventory  # real deliveries before the window (frame)
        self.spread = spread
        self.model = None
        self.panel = None
        self.fc = None
        self.fc_day = None
        self.learned = None
        self.review_of = {}
        self.engine_seconds = 0.0

    def frames(self, t):
        """Sales and deliveries so far (real history + this policy's replayed days)."""
        # only the replayed days: the history before them is already in history_sales
        rows = [(k[0], k[1], self.base_date + timedelta(days=d), q, r, pct)
                for k, s in self.series.items() for d, q, r, pct in s.sales if d >= self.start]
        sim = pd.DataFrame(rows, columns=["productId", "storeId", "date", "qty", "revenue", "discount"])
        sim["date"] = pd.to_datetime(sim["date"])
        sales = pd.concat([self.history_sales, sim], ignore_index=True) if len(sim) else self.history_sales
        brow = [(k[0], k[1], q, self.base_date + timedelta(days=d), self.base_date + timedelta(days=e), f"r{d}")
                for k, s in self.series.items() for d, q, e in s.receipts if d >= self.start]
        sim_b = pd.DataFrame(brow, columns=["productId", "storeId", "initial", "received", "expiry", "order"])
        for c in ("received", "expiry"):
            sim_b[c] = pd.to_datetime(sim_b[c])
        batches = pd.concat([self.history_batches, sim_b], ignore_index=True)
        return sales, batches

    def refresh(self, t):
        sales, batches = self.frames(t)
        frame = pd.DataFrame({"productId": list(self.products), "name": [p["name"] for p in self.products.values()], "category": [p["category"] for p in self.products.values()],
                              "unit": [p["unit"] for p in self.products.values()],
                              "shelfLife": [p["shelfLife"] for p in self.products.values()]})
        self.panel = build_panel(sales, batches, frame)
        T = self.panel.qty.shape[1]
        if self.model is None or (t % RETRAIN_DAYS == 0):
            self.model = train(self.panel, T)
            self.learned = elasticity_model.estimate(self.panel)
        self.fc = forecast(self.panel, self.model, T, 35 + REFRESH_DAYS)
        self.index_of = {k: i for i, k in enumerate(self.panel.keys)}
        self.fc_day = t
        self.alpha = np.array([self.spread.get(k, (0.15, 0.25))[0] for k in self.panel.keys])
        self.sigma = np.array([self.spread.get(k, (0.15, 0.25))[1] for k in self.panel.keys])

    def morning(self, t):
        if self.fc is None or t - self.fc_day >= REFRESH_DAYS:
            self.refresh(t)
        today = self.base_date + timedelta(days=t)
        offset = t - self.fc_day
        batches, receipts = [], {}
        lookup = {}
        for k, s in self.series.items():
            for b in s.batches:
                if b.remaining > 1e-9 and b.expiry > t - 14:
                    batches.append({"batchId": b.id, "productId": k[0], "storeId": k[1], "remaining": b.remaining,
                                    "initial": b.qty, "received": self.base_date + timedelta(days=b.received),
                                    "expiry": self.base_date + timedelta(days=b.expiry)})
                    lookup[b.id] = b
                b.discount, b.first = 0.0, False
            receipts[k] = [{"initial": q, "received": self.base_date + timedelta(days=d),
                            "expiry": self.base_date + timedelta(days=e)} for d, q, e in s.receipts[-4:]]
        products = {pid: {**p, "leadTimeDays": 0} for pid, p in self.products.items()}
        ctx = Context(panel=self.panel, daily=self.fc[:, offset:], forecast_start=today, today=today,
                      alpha=self.alpha, sigma=self.sigma, elasticity=self.learned, products=products,
                      stores=self.stores, batches=batches, recent_receipts=receipts,
                      rng=np.random.default_rng(1000 + t), with_prices=False)
        # No sales in the last 4 weeks (new, or back in season): the report asks the
        # owner to order these by eye, so they follow their own habit.
        recent = self.panel.qty[:, -28:].sum(axis=1) > 0
        by_eye = {k for k in self.series if k not in self.index_of or not recent[self.index_of[k]]}
        for k in by_eye:
            s = self.series[k]
            if s.orderable[t] == "s":
                s.season_from = t + 1
            self.habit_order(s, t, s.review, s.over)
        started = time.perf_counter()
        out = Engine(ctx).run()
        self.engine_seconds += time.perf_counter() - started
        if TRACE:
            k = TRACE
            st, i = out["states"].get(k), self.index_of.get(k)
            if st is not None and i is not None:
                o = [x for x in out["suggestions"] if (x["productId"], x["storeId"]) == k]
                print(f"   t{t - self.start:3d} fc {self.fc[i, offset]:6.1f} true {self.series[k].mean[t]:6.1f} "
                      f"stock {st.stock:6.1f} a {self.alpha[i]:.2f} s {self.sigma[i]:.2f} | "
                      + "; ".join(f"{x['type']} {x['details'].get('quantity', '')} {x['details'].get('discount', '')}" for x in o))
        for sug in out["suggestions"]:
            key = (sug["productId"], sug["storeId"])
            s = self.series.get(key)
            if s is None:
                continue
            kind = sug["type"]
            if kind == "order" and key in by_eye:
                continue
            if kind == "order":
                state = out["states"][key]
                review = state.review
                start = self.review_of.setdefault(key, t)
                if (t - start) % review == 0 and not self.deliver(s, t, sug["details"]["quantity"]):
                    self.review_of[key] = t + 1  # missed or closed: order again the next day
            elif kind in ("discount", "rotate") and sug["batchId"] in lookup:
                b = lookup[sug["batchId"]]
                b.first = True
                b.discount = float(sug["details"].get("discount") or 0)
                if sug["details"].get("donateQuantity"):
                    b.donate = True
            elif kind == "donate" and sug["batchId"] in lookup:
                lookup[sug["batchId"]].donate = True


# ------------------------------------------------------------------ run

def starting_stock(inventory, sales, start):
    """Batches on the shelf on the first replayed day: real deliveries, with the real
    sales before it taken oldest first (the server's order)."""
    out = {}
    inv = inventory[inventory["received_date"] < start].sort_values(["received_date", "expiry_date", "batch_id"])
    sold = sales[sales["date"] < start].groupby(["sku", "store_code", "date"])["quantity_sold"].sum()
    by_series = {}
    for row in inv.itertuples():
        by_series.setdefault((row.sku, row.store_code), []).append(
            {"id": row.batch_id, "r": row.received_date, "e": row.expiry_date, "q": float(row.quantity_received),
             "left": float(row.quantity_received)})
    for (sku, store, day), qty in sold.items():
        left = qty
        for b in by_series.get((sku, store), []):
            if left <= 1e-9:
                break
            if b["r"] <= day < b["e"] and b["left"] > 1e-9:
                take = min(b["left"], left)
                b["left"] -= take
                left -= take
    for key, items in by_series.items():
        out[key] = [b for b in items if b["left"] > 1e-9 and b["e"] > start]
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--persona", required=True)
    ap.add_argument("--days", type=int, default=91)
    ap.add_argument("--products", type=int, default=None, help="replay a random subset of products")
    ap.add_argument("--seed", type=int, default=5)
    ap.add_argument("--worst", type=int, default=0, help="list the N product-stores each policy did worst on")
    ap.add_argument("--trace", default=None, help="SKU:STORE - print FreshFlow's forecast and suggestions for it every day")
    args = ap.parse_args()
    global TRACE
    TRACE = tuple(args.trace.split(":")) if args.trace else None

    started = time.perf_counter()
    truth, products_csv, sales, inventory = load(args.persona, args.products, args.seed)
    end = pd.Timestamp(truth["end"])
    start = end - pd.Timedelta(days=int(args.days))
    base = pd.Timestamp(truth["start"])
    day0 = (start - base).days
    days = (end - base).days  # replay runs day0 .. days-1

    products = {}
    for row in products_csv.itertuples():
        products[row.sku] = {"sku": row.sku, "name": row.name, "category": row.category,
                             "department": DEPARTMENT_OF.get(row.category, "Packaged"), "unit": row.unit,
                             "cost": float(row.cost_price), "price": float(row.selling_price),
                             "shelfLife": float(row.shelf_life)}
    stores = {s["store"]: {"name": s["store"], "code": s["store"]} for s in truth["series"]}

    # history before the window, in the model's frame format
    hist = sales[sales["date"] < start]
    hist_sales = pd.DataFrame({"productId": hist["sku"], "storeId": hist["store_code"], "date": hist["date"],
                               "qty": hist["quantity_sold"].astype(float), "revenue": hist["revenue"].astype(float),
                               "discount": hist["discount_applied"].astype(float)})
    hb = inventory[inventory["received_date"] < start]
    hist_batches = pd.DataFrame({"productId": hb["sku"], "storeId": hb["store_code"],
                                 "initial": hb["quantity_received"].astype(float), "received": hb["received_date"],
                                 "expiry": hb["expiry_date"], "order": hb["batch_id"]})
    frame = pd.DataFrame({"productId": list(products), "name": [p["name"] for p in products.values()], "category": [p["category"] for p in products.values()],
                          "unit": [p["unit"] for p in products.values()],
                          "shelfLife": [p["shelfLife"] for p in products.values()]})

    # forecast spread from the backtest on the history (as the app does)
    res = run(hist_sales, hist_batches, frame, 35, evaluate=True, lifts=False)
    alpha, sigma = estimate_spread(res["panel"], res["holdout"])
    spread = {k: (float(alpha[i]), float(sigma[i])) for i, k in enumerate(res["panel"].keys)}
    learned = elasticity_model.estimate(res["panel"])

    # fixed random numbers per product-store-day, shared by every policy
    rng = np.random.default_rng(args.seed)
    noise = {}
    for s in truth["series"]:
        key = (s["sku"], s["store"])
        n = len(s["mean"])
        noise[key] = (rng.uniform(0.001, 0.999, n), rng.gamma(COUNT_SHAPE, 1 / COUNT_SHAPE, n),
                      rng.uniform(0, 1, n), rng.uniform(0, 1, n))
    stock0 = starting_stock(inventory, sales, start)

    def fresh_series():
        out = {}
        for s in truth["series"]:
            key = (s["sku"], s["store"])
            if s["sku"] not in products:
                continue
            ser = Series(key, products[s["sku"]], np.array(s["mean"], dtype=float),
                         truth["products"][s["sku"]]["elasticity"], int(s["reviewDays"]), float(s["overOrder"]),
                         s.get("orderable", "1" * len(s["mean"])))
            for b in stock0.get(key, []):
                ser.batches.append(Batch(b["id"], (b["r"] - base).days, (b["e"] - base).days, b["q"], b["left"]))
            recent = hist[(hist["sku"] == s["sku"]) & (hist["store_code"] == s["store"]) & (hist["date"] >= start - pd.Timedelta(days=14))]
            ser.sales = [((d - base).days, float(q), float(r), float(pct)) for d, q, r, pct in
                         zip(recent["date"], recent["quantity_sold"], recent["revenue"], recent["discount_applied"])]
            ser.seen = {d: q for d, q, _, _ in ser.sales}
            off = [d for d in range(max(0, day0 - 14), day0) if ser.orderable[d] == "s"]
            ser.season_from = off[-1] + 1 if off else 0
            rec = hb[(hb["sku"] == s["sku"]) & (hb["store_code"] == s["store"])].tail(4)
            ser.receipts = [((r - base).days, float(q), (e - base).days) for r, q, e in
                            zip(rec["received_date"], rec["quantity_received"], rec["expiry_date"])]
            ser.next_review = day0
            out[key] = ser
        return out

    habits = truth["habits"]
    owner_md = {"standard": standard_markdown, "lateDeep": late_deep_markdown, "none": lambda p, d: 0}[habits["markdown"]]
    policies = {
        "owner": Habit("owner", fresh_series(), day0, days, noise, habits, over=True, markdown=owner_md),
        "rules": Habit("rules", fresh_series(), day0, days, noise, habits, over=False, markdown=standard_markdown),
        "freshflow": FreshFlow("freshflow", fresh_series(), day0, days, noise, habits,
                               base_date=base.date(), products=products, stores=stores,
                               history=hist_sales, inventory=hist_batches, spread=spread),
    }
    for p in policies.values():
        p.t.start_stock_cost = sum(b.remaining * s.product["cost"] for s in p.series.values() for b in s.batches)
        for t in range(day0, days):
            p.morning(t)
            for s in p.series.values():
                p.sell(s, t)
            for s in p.series.values():
                p.expire(s, t)
        p.end()
        if args.worst:
            for s in sorted(p.series.values(), key=lambda s: -(s.lost * (s.product["price"] - s.product["cost"]) + s.unsold_cost))[:args.worst]:
                print(f"    {s.key[0]}@{s.key[1]}: lost {s.lost:.0f} {s.product['unit']}, unsold Rs {s.unsold_cost:,.0f}, "
                      f"true demand {s.mean[day0:days].mean():.1f}/day, deliveries {[round(q, 1) for d, q, _ in s.receipts if d >= day0][:10]}")
        print(f"  {p.name}: done ({time.perf_counter() - started:.0f}s)")

    # ---- results
    def row(p):
        t = p.t
        unsold = t.wasted_cost + t.donated_cost
        profit = t.revenue - t.received_cost + t.end_stock_cost - t.start_stock_cost
        return {
            "received": round(t.received, 1), "sold": round(t.sold, 1),
            "wasted": round(t.wasted, 1), "wastedCost": round(t.wasted_cost),
            "donated": round(t.donated, 1), "donatedCost": round(t.donated_cost),
            "unsoldAtExpiryCost": round(unsold),
            "wastePctOfReceived": round(100 * (t.wasted + t.donated) / t.received, 2) if t.received else None,
            "lostSales": round(t.lost, 1), "lostMargin": round(t.lost_margin),
            "fillRate": round(100 * (1 - t.lost / t.demand), 2) if t.demand else None,
            "revenue": round(t.revenue), "grossProfit": round(profit), "deliveries": t.deliveries,
            "byShelfLife": {g: {"fillRate": round(100 * (1 - v[1] / v[0]), 1) if v[0] else None,
                                "wastedCost": round(v[2])} for g, v in sorted(t.by_group.items())},
        }
    results = {name: row(p) for name, p in policies.items()}
    true_e = np.array([truth["products"].get(pid, {}).get("elasticity", np.nan) for pid in learned.products])
    ok = ~np.isnan(true_e)
    summary = {
        "persona": args.persona,
        "window": {"from": start.date().isoformat(), "to": (end - pd.Timedelta(days=1)).date().isoformat(), "days": args.days},
        "series": len(policies["owner"].series),
        "policies": results,
        "elasticity": {
            "products": int(ok.sum()),
            "meanAbsError": round(float(np.mean(np.abs(learned.mean[ok] - true_e[ok]))), 3),
            "correlation": round(float(np.corrcoef(learned.mean[ok], true_e[ok])[0, 1]), 3) if ok.sum() > 2 else None,
        },
        "engineSeconds": round(policies["freshflow"].engine_seconds, 1),
        "runSeconds": round(time.perf_counter() - started, 1),
    }
    out = ROOT / "replay-results"
    out.mkdir(exist_ok=True)
    (out / f"{args.persona}.json").write_text(json.dumps(summary, indent=2))

    print(f"\n{args.persona}: {summary['window']['from']} -> {summary['window']['to']}, {summary['series']} product-stores")
    cols = [("Unsold at expiry (cost)", "unsoldAtExpiryCost", "Rs"), ("  of which donated", "donatedCost", "Rs"),
            ("Waste % of received", "wastePctOfReceived", "%"), ("Lost sales (margin)", "lostMargin", "Rs"),
            ("Fill rate", "fillRate", "%"), ("Revenue", "revenue", "Rs"), ("Gross profit", "grossProfit", "Rs"),
            ("Deliveries", "deliveries", "")]
    print(f"  {'':28s}" + "".join(f"{n:>14s}" for n in results))
    for label, k, unit in cols:
        vals = "".join(f"{(f'{results[n][k]:,}' if results[n][k] is not None else '-'):>14s}" for n in results)
        print(f"  {label:28s}{vals}  {unit}")
    for g in ("ultra", "short", "medium", "long"):
        vals = "".join(f"{(str(results[n]['byShelfLife'].get(g, {}).get('fillRate', '-'))):>14s}" for n in results)
        print(f"  {'Fill rate, ' + g:28s}{vals}  %")
    print(f"  learned elasticity vs truth: MAE {summary['elasticity']['meanAbsError']}, correlation {summary['elasticity']['correlation']}")


if __name__ == "__main__":
    main()
