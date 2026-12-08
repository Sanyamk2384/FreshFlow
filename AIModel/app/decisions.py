"""Turns the forecast into suggestions for the store owner. Nothing here changes a
price or places an order: every result is a suggestion with its reason, how sure
the system is, and what it expects to happen, so the owner can decide (and the
next report can check how it turned out).

For every product in every store:

1. Order: how much to order now (newsvendor). The forecast's possible futures
   are played through the stock on the shelf; what the shelf cannot cover
   between the delivery arriving and the next one is what the order must cover.
   How much of that range to cover depends on which mistake costs more for this
   product: running out (lost margin and an unhappy customer) or having stock
   left (waste for bread, almost nothing for shampoo).
2. Batches at risk: the share of possible futures in which a batch still has
   stock at its expiry. For those, the options (sell it first, a discount at each
   level, move it to another store, donate what is left) are compared on the same
   futures by the money they bring in, and the best one is suggested.
3. Price: with enough sales at different prices, the discount that earns the most
   profit (often none); with too little, a short test to learn it.

How much data a product has decides what kind of suggestion it gets: numbers it
can back up ("enough"), estimates from similar products ("some"), or steps to
collect data ("little").
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta

import numpy as np

from .elasticity import lift
from .simulate import play, step_means, steps_until
from .uncertainty import simulate_demand

PATHS = 300
DISCOUNTS = [5, 10, 15, 20, 25, 30, 40, 50]
PRICE_LEVELS = [0, 5, 10, 15, 20]
MIN_MARGIN = 0.10            # everyday prices stay at least 10% above cost
GOODWILL = 0.15              # a stockout also costs some of the customer's goodwill (share of price)
DROPPED_DAYS = 28
# Fresh food that lasts a week or less (milk, bread, curd, vegetables, meat) sells
# within its day or two: only suggest how much to order. No discount, donation,
# move, price or "take off the shelf" to-dos; leftovers are thrown out at expiry
# (the server writes them off) and the order quantity is what keeps them small.
# Same value as server/src/utils/batchStatus.js ORDER_ONLY_SHELF_LIFE.
ORDER_ONLY_DAYS = 7            # no sales this long and nothing on the shelf: the shop stopped selling it
MIN_SERVICE = 0.75          # lowest chance of not running out an order aims for
HOLDING_PER_MONTH = 0.015    # cost of keeping a unit on the shelf a month (share of cost)
DISPOSAL = 0.05              # cost of throwing a unit away (share of cost)
RECENT_EXPIRED_DAYS = 7
MIN_RISK_VALUE = 50          # Rs at cost: smaller expected waste is not worth the owner's time
MIN_GAIN = 40                # Rs: a discount must bring in at least this much more
MIN_DONATION_VALUE = 75      # Rs at cost

# Shelf-life groups: (max shelf life in days, lead time, days between orders)
GROUPS = [
    ("ultra", 3, 1, 1),
    ("short", 30, 1, 2),
    ("medium", 365, 3, 7),
    ("long", 10 ** 6, 5, 14),
]
GROUP_LABEL = {"ultra": "Ultra-fresh", "short": "Short life", "medium": "Medium life", "long": "Long life"}


def shelf_group(shelf_life: float) -> tuple[str, int, int]:
    for name, limit, lead, review in GROUPS:
        if shelf_life <= limit:
            return name, lead, review
    return GROUPS[-1][0], GROUPS[-1][2], GROUPS[-1][3]


def data_level(history_days: int) -> str:
    if history_days >= 56:
        return "enough"
    if history_days >= 14:
        return "some"
    return "little"


# ------------------------------------------------------------------ formatting

def inr(value: float) -> str:
    """₹ with Indian digit grouping: 1,23,456."""
    value = round(float(value))
    sign = "-" if value < 0 else ""
    s = str(abs(int(value)))
    if len(s) > 3:
        head, tail = s[:-3], s[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        s = ",".join(parts) + "," + tail
    return f"{sign}Rs {s}"


def price_text(value: float) -> str:
    """A shelf price: paise only where they matter."""
    return f"Rs {value:.2f}" if value < 100 and abs(value - round(value)) > 0.004 else f"Rs {value:.0f}"


def qty_text(q: float, unit: str) -> str:
    if unit in ("kg", "g"):
        return f"{q:.1f} kg" if unit == "kg" else f"{q:.0f} g"
    q = round(q)
    return f"{q:.0f}" + (" pc" if q == 1 else " pcs")


def round_order(q: float, unit: str) -> float:
    if unit == "kg":
        return round(q * 2) / 2
    if unit == "g":
        return round(q / 50) * 50
    return float(np.ceil(q - 0.25))


def negligible(quantity: float, unit: str) -> float:
    return max(0.05 if unit in ("kg", "g") else 0.5, 0.02 * quantity)


def confidence(level: str, chance: float | None = None) -> str:
    if level == "little":
        return "Low"
    if level == "some":
        return "Medium" if chance is None or chance >= 0.7 else "Low"
    if chance is None or chance >= 0.8:
        return "High"
    return "Medium" if chance >= 0.6 else "Low"


# ------------------------------------------------------------------ inputs

@dataclass
class Context:
    panel: object
    daily: np.ndarray           # S x H forecast from forecast_start
    forecast_start: date
    today: date
    alpha: np.ndarray
    sigma: np.ndarray
    elasticity: object
    products: dict              # productId -> {sku, name, category, unit, cost, price, shelfLife, leadTimeDays}
    stores: dict                # storeId -> {name, code}
    batches: list               # on the shelf or recently expired: {batchId, productId, storeId, remaining, initial, received, expiry}
    recent_receipts: dict       # (productId, storeId) -> [{received, initial, expiry}] last 120 days
    rng: np.random.Generator = field(default_factory=lambda: np.random.default_rng(11))
    with_prices: bool = True    # everyday price suggestions (the replay leaves them out)


@dataclass
class SeriesState:
    key: tuple
    product: dict
    store_id: str
    group: str
    lead: int
    review: int
    level: str
    history_days: int
    mean_daily: float           # forecast, next 28 days
    stock: float                # sellable now
    cover_days: float | None
    at_risk_value: float = 0.0  # expected waste at cost, batches on the shelf
    expired_value: float = 0.0


# ------------------------------------------------------------------ engine

class Engine:
    def __init__(self, ctx: Context):
        self.ctx = ctx
        p = ctx.panel
        self.index = {k: i for i, k in enumerate(p.keys)}
        # Simulations start where the sales data ends: if the newest sales are not
        # uploaded yet, the stock on record is still higher than what is on the shelf.
        self.origin = min(ctx.today, ctx.forecast_start)
        self.lag = (ctx.today - self.origin).days          # days between origin and today
        self.offset = max(0, (self.origin - ctx.forecast_start).days)
        self.suggestions: list[dict] = []
        self.states: dict[tuple, SeriesState] = {}
        self.by_series: dict[tuple, list] = {}
        for b in ctx.batches:
            self.by_series.setdefault((b["productId"], b["storeId"]), []).append(b)

    # -- helpers
    def day(self, d) -> int:
        return (d - self.origin).days

    def date_of(self, day: int) -> date:
        return self.origin + timedelta(days=int(day))

    def forecast_for(self, i: int) -> np.ndarray:
        return self.ctx.daily[i, self.offset:] if i is not None else np.zeros(1)

    def add(self, s: dict):
        self.suggestions.append(s)

    # -- main
    def run(self) -> dict:
        ctx = self.ctx
        keys = set(self.by_series) | set(self.index)
        for key in sorted(keys):
            pid, sid = key
            product = ctx.products.get(pid)
            if product is None or sid not in ctx.stores:
                continue
            self.series(key, product)
        self.transfers()
        return {"suggestions": self.suggestions, "states": self.states}

    def series(self, key, product):
        ctx = self.ctx
        pid, sid = key
        i = self.index.get(key)
        group, lead, review = shelf_group(product["shelfLife"])
        if product.get("leadTimeDays") is not None:
            lead = int(product["leadTimeDays"])
        history = int(ctx.panel.qty.shape[1] - ctx.panel.first_day[i]) if i is not None else 0
        level = data_level(history)
        daily = self.forecast_for(i)
        mean_daily = float(np.mean(daily[:28])) if len(daily) else 0.0
        unit = product["unit"]

        batches = sorted(self.by_series.get(key, []), key=lambda b: (b["received"], b["expiry"], b["batchId"]))
        live = [b for b in batches if self.day(b["expiry"]) > 0 and b["remaining"] > 0]
        expired = [b for b in batches if self.day(b["expiry"]) <= 0 and b["remaining"] > 0]
        stock = float(sum(b["remaining"] for b in live if self.day(b["received"]) <= 0))
        state = SeriesState(key, product, sid, group, lead, review, level, history, mean_daily, stock,
                            stock / mean_daily if mean_daily > 1e-3 else None)
        self.states[key] = state

        order_only = product["shelfLife"] <= ORDER_ONLY_DAYS
        recent = [b for b in expired if -(b["expiry"] - ctx.today).days <= RECENT_EXPIRED_DAYS]
        if recent and order_only:
            state.expired_value += sum(b["remaining"] for b in recent) * product["cost"]
        elif recent:
            qty = sum(b["remaining"] for b in recent)
            value = qty * product["cost"]
            state.expired_value += value
            ids = ", ".join(b["batchId"] for b in recent[:3]) + (f" and {len(recent) - 3} more" if len(recent) > 3 else "")
            dates = sorted(b["expiry"] for b in recent)
            when = f"on {dates[0]:%d %b}" if dates[0] == dates[-1] else f"between {dates[0]:%d %b} and {dates[-1]:%d %b}"
            self.add(self.base(state, "remove_expired", value,
                               title=f"Take {qty_text(qty, unit)} of {product['name']} off the shelf",
                               reason=(f"Expired {when} (batch{'es' if len(recent) > 1 else ''} {ids}). "
                                       f"Record it as waste: {inr(value)} at cost."),
                               conf="High",
                               details={"quantity": round(qty, 3), "batches": [b["batchId"] for b in recent],
                                        "expiryDate": dates[-1].isoformat()}))

        if i is None:
            # Stock but no sales recorded at this store: nothing to forecast from.
            if live:
                self.add(self.base(state, "data_step", 0,
                                   title=f"{product['name']}: stock but no sales recorded",
                                   reason="Check it is on the shelf and that its sales are recorded under the right SKU.",
                                   conf="Low", details={"quantity": stock}))
            return

        sold = np.flatnonzero(np.nan_to_num(ctx.panel.qty[i]) > 0)
        idle = int(ctx.panel.qty.shape[1] - 1 - sold[-1]) if len(sold) else history
        if idle >= DROPPED_DAYS and not live:
            # Not sold for weeks and none on the shelf: the owner stopped stocking it.
            # Ordering it from its old sales would bring back what they dropped.
            self.add(self.base(state, "data_step", 0, title=f"{product['name']}: not sold for {idle} days",
                               reason="Left out of the orders.", conf="High",
                               details={"kind": "dropped", "idleDays": idle}))
            return

        alpha, sigma = float(ctx.alpha[i]), float(ctx.sigma[i])
        weighed = unit in ("kg", "g")
        if live and not order_only:
            self.batch_risk(state, live, daily, alpha, sigma, weighed)
        if mean_daily > 0.02:
            self.order(state, live, daily, alpha, sigma, weighed)
            if level == "enough" and ctx.with_prices and not order_only:
                self.price(state, daily)

    def base(self, state: SeriesState, kind: str, value: float, title: str, reason: str, conf: str,
             details: dict | None = None, expected: dict | None = None, batch: dict | None = None) -> dict:
        pid, sid = state.key
        key = f"{kind}:{sid}:{pid}" + (f":{batch['batchId']}" if batch else "")
        return {
            "key": key,
            "type": kind,
            "storeId": sid,
            "productId": pid,
            "batchId": batch["batchId"] if batch else None,
            "sku": state.product["sku"],
            "productName": state.product["name"],
            "category": state.product["category"],
            "unit": state.product["unit"],
            "group": state.group,
            "dataLevel": state.level,
            "value": round(float(value), 2),
            "title": title,
            "reason": reason,
            "confidence": conf,
            "details": details or {},
            "expected": expected or {},
        }

    # -- 1. ordering
    def order(self, state: SeriesState, live, daily, alpha, sigma, weighed):
        p = state.product
        unit, cost, price = p["unit"], p["cost"], p["price"]
        lead = state.lead + self.lag
        review = state.review
        life = self.delivery_life(state)
        horizon = lead + review + min(life, 120)
        starts, lengths = steps_until(horizon)
        demand = simulate_demand(step_means(daily, starts, lengths), alpha, sigma, weighed, PATHS,
                                 self.ctx.rng, lengths)
        stock = np.array([b["remaining"] for b in live]) if live else np.zeros(0)
        recv = np.array([self.day(b["received"]) for b in live]) if live else np.zeros(0)
        exp = np.array([self.day(b["expiry"]) for b in live]) if live else np.zeros(0)
        window = (starts >= lead) & (starts < lead + review)

        # what the current stock cannot serve while this delivery is the newest one
        if len(stock):
            unmet = self.lost_by_step(stock, recv, exp, demand, starts, lengths)[:, window].sum(axis=1)
        else:
            unmet = demand[:, window].sum(axis=1)

        under = price - cost + GOODWILL * price
        over = cost * min(1.0, max(0.05, review / max(life, 1))) + cost * HOLDING_PER_MONTH * review / 30
        # However thin the margin, aim to have stock on at least 3 days in 4: shoppers
        # who find the shelf empty go elsewhere for more than this one item. (A
        # higher floor for fresh items, 85%, was tried in the replays: 1-2 points
        # more fill rate for about 60% more waste and less profit.)
        ratio = float(np.clip(under / (under + over), MIN_SERVICE, 0.97))
        q = float(np.quantile(unmet, ratio))
        sells_in_life = demand[:, (starts >= lead) & (starts < lead + life)].sum(axis=1)
        cap = float(np.quantile(sells_in_life, 0.9))
        q = round_order(max(0.0, min(q, cap)), unit)

        mean_review = float(demand[:, window].sum(axis=1).mean())
        floor = max(1.0 if unit == "pcs" or unit == "pack" else 0.5, 0.25 * mean_review)
        usual = self.usual_order(state)
        cover = state.cover_days

        if q < floor:
            # Enough on the shelf. For long-life stock far beyond need: say so.
            if state.group in ("medium", "long") and cover and cover > max(3 * (state.lead + review), 45) and state.stock > 0:
                excess = state.stock - state.mean_daily * (state.lead + review) * 2
                self.add(self.base(
                    state, "pause_order", max(0.0, excess) * cost * 0.02,
                    title=f"Pause orders of {p['name']}",
                    reason=(f"Stock of {qty_text(state.stock, unit)} covers about {cover:.0f} days "
                            f"({cover / 30:.1f} months) at the forecast {qty_text(state.mean_daily * 7, unit)} a week."
                            + (f" Your usual order is {qty_text(usual, unit)}." if usual else "")),
                    conf=confidence(state.level),
                    details={"stock": state.stock, "coverDays": round(cover, 1), "usualOrder": usual},
                    expected={"coverDays": round(cover, 1)},
                ))
            return

        # how it would go with this order
        with_order = play(np.append(stock, q), np.append(recv, lead), np.append(exp, lead + life),
                          demand, starts, lengths)
        short = float(np.mean(unmet > q + 1e-9))
        waste_new = float(with_order.waste[:, -1].mean())
        arrive = self.date_of(lead)
        reason = (f"Expected sales from the delivery ({arrive:%d %b}) to the next one {review} day"
                  f"{'s' if review > 1 else ''} later: {qty_text(mean_review, unit)}. On the shelf now: "
                  f"{qty_text(state.stock, unit)}.")
        if usual:
            change = (q - usual) / usual if usual > 0 else 0
            if abs(change) >= 0.15:
                reason += f" That is {'more' if change > 0 else 'less'} than your usual {qty_text(usual, unit)} ({change:+.0%})."
        reason += f" Chance of running out before the next delivery: {short:.0%}."
        if waste_new > negligible(q, unit):
            reason += f" Expected left at expiry: {qty_text(waste_new, unit)}."
        title = f"Order {qty_text(q, unit)} of {p['name']}"
        if state.level == "little":
            title += " (estimate)"
        self.add(self.base(
            state, "order", q * (price - cost) + waste_new * cost,
            title=title, reason=reason,
            conf=confidence(state.level, 1 - short if state.group != "ultra" else None),
            details={"quantity": q, "arrives": arrive.isoformat(), "leadDays": state.lead, "reviewDays": review,
                     "usualOrder": usual, "serviceTarget": round(ratio, 2)},
            expected={"stockoutChance": round(short, 3), "wasteOfOrder": round(waste_new, 3),
                      "salesUntilNext": round(mean_review, 2),
                      "windowEnd": self.date_of(lead + 2).isoformat()},
        ))

    def lost_by_step(self, stock, recv, exp, demand, starts, lengths) -> np.ndarray:
        """Unserved demand per step (paths x steps) with only the current stock."""
        n_paths, n_steps = demand.shape
        remaining = np.tile(stock.astype(float), (n_paths, 1))
        lost = np.zeros((n_paths, n_steps))
        for k in range(n_steps):
            live = (recv <= starts[k]) & (exp > starts[k] + lengths[k] / 2)
            d = demand[:, k].copy()
            for j in np.nonzero(live)[0]:
                take = np.minimum(remaining[:, j], d)
                remaining[:, j] -= take
                d -= take
            lost[:, k] = d
        return lost

    def delivery_life(self, state: SeriesState) -> int:
        """Shelf life a new delivery usually arrives with (packaged goods come part used)."""
        receipts = self.ctx.recent_receipts.get(state.key, [])
        lives = [(r["expiry"] - r["received"]).days for r in receipts]
        if lives:
            return max(1, int(np.median(lives)))
        return max(1, int(state.product["shelfLife"]))

    def usual_order(self, state: SeriesState) -> float | None:
        receipts = sorted(self.ctx.recent_receipts.get(state.key, []), key=lambda r: r["received"])[-4:]
        if not receipts:
            return None
        return round(float(np.median([r["initial"] for r in receipts])), 3)

    # -- 2. batches at risk
    def batch_risk(self, state: SeriesState, live, daily, alpha, sigma, weighed):
        p = state.product
        unit, cost, price = p["unit"], p["cost"], p["price"]
        stock = np.array([b["remaining"] for b in live], dtype=float)
        recv = np.array([self.day(b["received"]) for b in live])
        exp = np.array([self.day(b["expiry"]) for b in live])
        if self.clearly_safe(stock, exp, daily):
            return
        starts, lengths = steps_until(int(exp.max()))
        demand = simulate_demand(step_means(daily, starts, lengths), alpha, sigma, weighed, PATHS,
                                 self.ctx.rng, lengths)
        none = play(stock, recv, exp, demand, starts, lengths)
        e_row = self.ctx.elasticity.index.get(state.key[0])
        e_mean = float(self.ctx.elasticity.mean[e_row]) if e_row is not None else 1.8
        e_sd = float(self.ctx.elasticity.sd[e_row]) if e_row is not None else 0.9
        e_draws = np.clip(self.ctx.rng.normal(e_mean, e_sd, PATHS), 0, None)

        def value(out, first=None, pct=0.0):
            revenue = out.sold.sum(axis=1) * price
            if first is not None and pct:
                revenue -= out.sold[:, first] * price * pct / 100
            return revenue + out.left.sum(axis=1) * price * 0.9 - out.waste.sum(axis=1) * cost * DISPOSAL

        v_none = value(none)
        risky = []
        for j, b in enumerate(live):
            w = none.waste[:, j]
            neg = negligible(b["remaining"], unit)
            chance = float(np.mean(w > neg))
            expected = float(w.mean())
            state.at_risk_value += expected * cost
            if expected > neg and chance >= 0.2 and expected * cost >= MIN_RISK_VALUE:
                risky.append((j, chance, expected))
        risky.sort(key=lambda r: exp[r[0]])

        for j, chance, expected in risky[:2]:
            b = live[j]
            days_left = int(exp[j]) - self.lag
            options = []
            if j != 0:
                out = play(stock, recv, exp, demand, starts, lengths, first=j)
                options.append(("rotate", 0, out, value(out, j, 0)))
            max_pct = 30 if days_left > 60 else 50
            for pct in DISCOUNTS:
                if pct > max_pct:
                    break
                out = play(stock, recv, exp, demand, starts, lengths, first=j, multiplier=lift(e_draws, pct))
                options.append(("discount", pct, out, value(out, j, pct)))
            gains = [(float((v - v_none).mean()), kind, pct, out) for kind, pct, out, v in options]
            gain, kind, pct, out = max(gains, key=lambda g: g[0]) if gains else (0.0, None, 0, none)
            batch_value = b["remaining"] * price
            neg = negligible(b["remaining"], unit)
            acted = kind is not None and gain >= max(MIN_GAIN, 0.02 * batch_value)
            if not acted:
                kind, pct, out, gain = None, 0, none, 0.0
                if state.group in ("medium", "long") and days_left > 45:
                    continue  # far from expiry and nothing pays yet: keep watching
            after = float(out.waste[:, j].mean())
            clears = float(np.mean(out.waste[:, j] <= neg))
            expires = b["expiry"]
            common = {"quantity": b["remaining"], "expiryDate": expires.isoformat(), "daysLeft": days_left,
                      "wasteChance": round(chance, 3)}
            expected_block = {"wasteNoAction": round(expected, 3), "wasteAfter": round(after, 3),
                              "gain": round(gain, 2), "clearChance": round(clears, 3),
                              "windowEnd": expires.isoformat(),
                              "elasticity": round(e_mean, 2), "elasticitySd": round(e_sd, 2)}
            # What is likely to be left even so: plan to give it away while still good.
            donate = None
            # Raw meat and fish near expiry cannot be given away safely.
            donatable = not (p["category"] == "Eggs & Meat" and unit in ("kg", "g"))
            if donatable and after > neg and days_left >= 1 and after * cost >= MIN_DONATION_VALUE:
                left = max(float(np.median(out.waste[:, j])), after)
                food = p.get("department") in ("Fresh", "Packaged")
                lead_days = 1 if state.group in ("ultra", "short") else (7 if food else 30)
                when = expires - timedelta(days=min(lead_days, max(0, days_left - 1)))
                donate = {"donateQuantity": round(left, 3), "donateBy": when.isoformat()}
            known = "learned from its sales" if e_sd < 0.45 else "estimated from similar products"
            if acted:
                if kind == "rotate":
                    title = f"Sell {p['name']} batch {b['batchId']} first"
                    reason = (f"{chance:.0%} chance that about {qty_text(expected, unit)} is left when it expires on "
                              f"{expires:%d %b}. Putting it in front of the newer stock is enough in most futures.")
                else:
                    sale_price = price * (1 - pct / 100)
                    title = f"Discount {p['name']} batch {b['batchId']} by {pct}%"
                    front = " and in front of the newer stock" if len(live) > 1 else ""
                    reason = (f"{chance:.0%} chance that about {qty_text(expected, unit)} ({inr(expected * cost)} at cost) "
                              f"is left on {expires:%d %b}. At {price_text(sale_price)} (from {price_text(price)}){front}, "
                              f"expected leftover drops to {qty_text(after, unit)}; about {inr(gain)} more "
                              f"money in. How shoppers react to discounts on it is {known}.")
                    if sale_price < cost * (1 + MIN_MARGIN):
                        reason += " Below the normal minimum margin, allowed because it would otherwise go to waste."
                if donate:
                    reason += (f" Donate what is left (about {qty_text(donate['donateQuantity'], unit)}) by "
                               f"{date.fromisoformat(donate['donateBy']):%d %b}.")
                self.add(self.base(state, kind, gain + expected * cost, title=title, reason=reason,
                                   conf=confidence(state.level, clears), batch=b,
                                   details={**common, "discount": pct, **(donate or {})},
                                   expected=expected_block))
            elif donate:
                self.add(self.base(
                    state, "donate", donate["donateQuantity"] * cost,
                    title=f"Donate about {qty_text(donate['donateQuantity'], unit)} of {p['name']} by "
                          f"{date.fromisoformat(donate['donateBy']):%d %b}",
                    reason=(f"About {qty_text(after, unit)} of batch {b['batchId']} is likely to be left at expiry "
                            f"({expires:%d %b}) and no discount would sell enough of it to pay. Give it away while it "
                            "is still good."),
                    conf=confidence(state.level), batch=b,
                    details={**common, "quantity": donate["donateQuantity"], "donateBy": donate["donateBy"]},
                    expected=expected_block,
                ))

    @staticmethod
    def clearly_safe(stock, exp, daily) -> bool:
        """No simulation needed: even a slow future sells every batch well before
        its expiry. Checked on the forecast with a wide margin (half the demand,
        minus three standard deviations)."""
        cum = np.cumsum(np.concatenate([daily, np.full(400, float(np.mean(daily[-7:])) if len(daily) else 0.0)]))
        ahead = np.cumsum(stock)  # selling order: older batches first
        for j, e in enumerate(exp):
            demand = cum[min(int(e), len(cum)) - 1] if e > 0 else 0.0
            slow = 0.5 * demand - 3 * np.sqrt(max(demand, 1.0))
            if ahead[j] > slow:
                return False
        return True

    # -- moving stock between stores (after every series is done)
    def transfers(self):
        ctx = self.ctx
        by_product: dict[str, list] = {}
        for key, st in self.states.items():
            by_product.setdefault(key[0], []).append(st)
        for s in list(self.suggestions):
            if s["type"] not in ("discount", "donate", "rotate") or s["batchId"] is None:
                continue
            others = [st for st in by_product.get(s["productId"], []) if st.store_id != s["storeId"]]
            if not others:
                continue
            days_left = s["details"]["daysLeft"]
            if days_left < 3:
                continue
            leftover = s["expected"]["wasteNoAction"]
            best = None
            for st in others:
                spare = st.mean_daily * (days_left - 1) - st.stock
                if spare > 0 and (best is None or spare > best[1]):
                    best = (st, spare)
            if best is None:
                continue
            st, spare = best
            qty = round_order(min(leftover, 0.7 * spare), s["unit"])
            if qty < max(3 if s["unit"] == "pcs" else 1, negligible(s["details"]["quantity"], s["unit"])):
                continue
            product = ctx.products[s["productId"]]
            gain = qty * product["price"] * 0.8
            if s["type"] == "discount" and gain < s["expected"]["gain"]:
                continue
            to_name = ctx.stores[st.store_id]["name"]
            self.add({
                **s,
                "key": f"transfer:{s['storeId']}:{s['productId']}:{s['batchId']}",
                "type": "transfer",
                "value": round(gain, 2),
                "title": f"Move {qty_text(qty, s['unit'])} of {s['productName']} to {to_name}",
                "reason": (f"Batch {s['batchId']} is likely to have {qty_text(leftover, s['unit'])} left at expiry here, "
                           f"while {to_name} is forecast to sell about {qty_text(spare, s['unit'])} more than it has "
                           f"before then. Sold there at full price instead of discounted or wasted."),
                "details": {**s["details"], "quantity": qty, "toStoreId": st.store_id, "toStoreName": to_name},
            })

    # -- 3. everyday price
    def price(self, state: SeriesState, daily):
        ctx = self.ctx
        p = state.product
        cost, price, unit = p["cost"], p["price"], p["unit"]
        if price <= cost:
            return
        if any(s["type"] in ("discount", "rotate") and s["storeId"] == state.store_id and s["productId"] == state.key[0]
               for s in self.suggestions):
            return  # already being cleared
        if state.cover_days is not None and state.cover_days < 5:
            return  # too little on the shelf to change the price now
        row = ctx.elasticity.index.get(state.key[0])
        if row is None:
            return
        e_mean, e_sd = float(ctx.elasticity.mean[row]), float(ctx.elasticity.sd[row])
        pull = float(ctx.elasticity.pull_forward[row])
        mu = float(np.mean(daily[:14])) if len(daily) else 0.0
        if mu <= 0.05:
            return
        e = np.clip(ctx.rng.normal(e_mean, e_sd, 2000), 0, None)

        def weekly_profit(pct):
            if price * (1 - pct / 100) < cost * (1 + MIN_MARGIN):
                return None
            units = 7 * mu * lift(e, pct)
            profit = units * (price * (1 - pct / 100) - cost)
            if pct:
                profit = profit - pull * 7 * mu * (price - cost)  # shoppers buy less the week after
            return profit

        profits = {pct: weekly_profit(pct) for pct in PRICE_LEVELS}
        profits = {k: v for k, v in profits.items() if v is not None}
        if len(profits) < 2:
            return
        base = profits[0]
        best = max(profits, key=lambda k: profits[k].mean())
        i = self.index[state.key]
        recent = ctx.panel.discount[i, -56:].copy()
        if ctx.panel.near_expiry is not None:
            recent[ctx.panel.near_expiry[i, -56:]] = 0  # clearance markdowns are not promotions
        habit_share = float(np.mean(recent > 0.5))
        habit_pct = float(np.median(recent[recent > 0.5])) if habit_share > 0 else 0.0
        habit_level = min(profits, key=lambda k: abs(k - habit_pct)) if habit_share else 0
        known = e_sd < 0.45

        if best > 0 and known:
            gain = profits[best] - base
            chance = float(np.mean(gain > 0))
            gain_mean = float(gain.mean())
            if chance >= 0.8 and gain_mean >= max(50.0, 0.03 * float(base.mean())):
                more = float(lift(e_mean, best) - 1)
                self.add(self.base(
                    state, "price_change", gain_mean * 2,
                    title=f"Try {best}% off {p['name']} for 2 weeks",
                    reason=(f"Its sales respond strongly to price: {best}% off is expected to sell about {more:.0%} more "
                            f"and earn about {inr(gain_mean)} more profit a week than full price ({chance:.0%} sure). "
                            f"Learned from {int(ctx.elasticity.discount_days[row])} discounted days."),
                    conf=confidence(state.level, chance),
                    details={"discount": best, "price": price, "salePrice": round(price * (1 - best / 100), 2),
                             "weeks": 2},
                    expected={"extraProfitPerWeek": round(gain_mean, 2), "liftPct": round(more, 3),
                              "baselinePerDay": round(mu, 3),
                              "windowEnd": (ctx.today + timedelta(days=14)).isoformat()},
                ))
                return
        if habit_share >= 0.2 and habit_level > 0 and known:
            loss = base - profits[habit_level]
            chance = float(np.mean(loss > 0))
            loss_mean = float(loss.mean())
            if chance >= 0.8 and loss_mean >= 50:
                self.add(self.base(
                    state, "promo_loss", loss_mean * 2,
                    title=f"Stop regular {habit_level}% promotions on {p['name']}",
                    reason=(f"It was on offer {habit_share:.0%} of the last 8 weeks. Its shoppers barely react to price "
                            f"(each promotion sells only about {float(lift(e_mean, habit_level) - 1):.0%} more"
                            + (f", and they buy less the week after" if pull > 0.05 else "")
                            + f"), so each promotion week costs about {inr(loss_mean)} in profit ({chance:.0%} sure)."),
                    conf=confidence(state.level, chance),
                    details={"discount": habit_level, "shareOnOffer": round(habit_share, 2)},
                    expected={"profitLostPerWeek": round(loss_mean, 2),
                              "windowEnd": (ctx.today + timedelta(days=14)).isoformat()},
                ))
                return
        if not known and mu * (price - cost) * 7 >= 150:
            # Not known yet: a one-week test at the level a random plausible
            # elasticity would pick (or the smallest step) teaches the most.
            draw = float(max(0.0, ctx.rng.normal(e_mean, e_sd)))
            options = [pct for pct in PRICE_LEVELS[1:] if price * (1 - pct / 100) >= cost * (1 + MIN_MARGIN)]
            if not options:
                return
            pick = max(options, key=lambda pct: 7 * mu * lift(draw, pct) * (price * (1 - pct / 100) - cost))
            worst = float(base.mean() - (7 * mu * lift(max(0.0, e_mean - e_sd), pick) * (price * (1 - pick / 100) - cost)))
            self.add(self.base(
                state, "price_test", mu * (price - cost) * e_sd,
                title=f"Test {pick}% off {p['name']} for 7 days",
                reason=(f"Not enough sales at other prices to know how its shoppers react "
                        f"({int(ctx.elasticity.discount_days[row])} discounted days so far). A one-week test tells "
                        f"whether a lower price earns more. Worst likely cost: about {inr(max(worst, 0))}."),
                conf="Medium",
                details={"discount": pick, "days": 7, "salePrice": round(price * (1 - pick / 100), 2)},
                expected={"baselinePerDay": round(mu, 3), "elasticity": round(e_mean, 2), "elasticitySd": round(e_sd, 2),
                          "windowEnd": (ctx.today + timedelta(days=7)).isoformat()},
            ))
