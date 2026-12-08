"""The daily report: what to do today, what changed, and how earlier suggestions
turned out. One report per account per day (optionally for one store); the PDF
(pdf_report.py) is drawn from the stored report, so it always matches what the
app shows.

Every suggestion is also saved on its own (collection `suggestions`) with what the
system expected. The owner can mark it Done or Skipped in the app, and once the
sales data covers its time window, a later report checks what actually happened:
was it followed (also read from the sales and deliveries), and how did the
numbers compare with the prediction.
"""

from __future__ import annotations

import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone

import numpy as np
import pandas as pd
from bson import ObjectId

from . import elasticity as elasticity_model
from .data import load_catalog, load_expired_value, load_sales_data, load_shelf
from .decisions import GROUP_LABEL, Context, Engine, inr, qty_text
from .forecasting import FESTIVALS, run
from .uncertainty import estimate_spread

FORECAST_DAYS = 35
BACKTEST_EVERY_DAYS = 7
MAX_ORDERS = 400         # per store; the rest are counted, not listed
MAX_PRICE_TESTS = 3      # per store, so the owner is not asked to test everything at once
MAX_PRICE_OTHER = 8
ACTION_TYPES = ("remove_expired", "discount", "rotate", "transfer", "donate")
ORDER_TYPES = ("order", "pause_order")
PRICE_TYPES = ("price_change", "promo_loss", "price_test")
SECTION_OF = {**{t: "actions" for t in ACTION_TYPES}, **{t: "orders" for t in ORDER_TYPES},
              **{t: "prices" for t in PRICE_TYPES}, "data_step": "data"}


def utc_midnight(d: date) -> datetime:
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc)


def as_date(value) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        if value.tzinfo is not None:
            value = value.astimezone(timezone.utc)
        return value.date()
    if isinstance(value, date):
        return value
    return date.fromisoformat(str(value)[:10])


# ------------------------------------------------------------------ main

async def generate(db, owner: ObjectId, store: ObjectId | None = None, today: date | None = None) -> dict:
    started = time.perf_counter()
    today = today or datetime.now(timezone.utc).date()

    sales, batches_all, products_frame = await load_sales_data(db, owner)
    if sales is None:
        raise LookupError("No sales data found for this account yet. Upload sales first.")
    products, stores = await load_catalog(db, owner)
    current, receipts = await load_shelf(db, owner, today)

    # The backtest (a second training on all but the last 4 weeks) measures how far
    # sales scatter around the forecast. That changes slowly, so it is redone once a
    # week and reused in between: a daily report then trains the model only once.
    state = await db["modelstates"].find_one({"owner": owner})
    fresh = state and (datetime.now(timezone.utc) - state["computedAt"].replace(tzinfo=timezone.utc)).days < BACKTEST_EVERY_DAYS
    result = run(sales, batches_all, products_frame, FORECAST_DAYS, evaluate=not fresh, lifts=False)
    panel = result["panel"]
    if fresh:
        saved = {(r["p"], r["s"]): (r["a"], r["g"]) for r in state["spread"]}
        alpha, sigma = estimate_spread(panel, None)
        for i, key in enumerate(panel.keys):
            if key in saved:
                alpha[i], sigma[i] = saved[key]
        result["metrics"] = state.get("metrics")
    else:
        alpha, sigma = estimate_spread(panel, result["holdout"])
        await db["modelstates"].update_one({"owner": owner}, {"$set": {
            "computedAt": datetime.now(timezone.utc),
            "metrics": result["metrics"],
            "spread": [{"p": p, "s": s_, "a": float(alpha[i]), "g": float(sigma[i])} for i, (p, s_) in enumerate(panel.keys)],
        }}, upsert=True)
    learned = elasticity_model.estimate(panel)

    ctx = Context(panel=panel, daily=result["daily"], forecast_start=result["forecastStartDate"], today=today,
                  alpha=alpha, sigma=sigma, elasticity=learned, products=products, stores=stores,
                  batches=current, recent_receipts=receipts)
    engine = Engine(ctx)
    out = engine.run()
    suggestions, states = out["suggestions"], out["states"]

    store_ids = [str(store)] if store else sorted(stores, key=lambda s: stores[s]["code"] or "")
    data_through = panel.dates[-1].date()
    stale_days = max(0, (today - data_through).days - 1)

    suggestions = [s for s in suggestions if s["storeId"] in store_ids]
    suggestions = _group_lists(suggestions, stores)
    suggestions = _data_steps(suggestions, states, ctx, store_ids, data_through, stale_days, result)
    previous = await db["dailyreports"].find_one(
        {"owner": owner, "storeId": store, "reportDate": {"$lt": utc_midnight(today)}},
        sort=[("reportDate", -1)],
    )
    prev_keys = {}
    if previous:
        async for s in db["suggestions"].find({"reportId": previous["_id"]}):
            prev_keys[s["key"]] = s
    _tag_changes(suggestions, prev_keys)

    outcomes = await _evaluate_outcomes(db, owner, store, sales, panel, data_through, products, stores, today)

    revenue = _revenue_frame(sales)
    metrics = await _store_metrics(db, owner, store_ids, revenue, data_through, states, ctx, today, products)
    report_id = ObjectId()
    sections = _sections(suggestions, store_ids)
    changes = _changes(ctx, sales, revenue, states, store_ids, data_through, today, prev_keys, suggestions)
    resolved = _resolved(prev_keys, suggestions)
    accuracy = await _accuracy(db, owner, store, revenue, data_through)

    doc = {
        "_id": report_id,
        "owner": owner,
        "storeId": store,
        "reportDate": utc_midnight(today),
        "dataThrough": utc_midnight(data_through),
        "staleDays": stale_days,
        "generatedAt": datetime.now(timezone.utc),
        "stores": [
            {
                "storeId": sid,
                "name": stores[sid]["name"],
                "code": stores[sid]["code"],
                "metrics": metrics[sid],
                "dataSteps": sections[sid]["lists"]["data"],
                "tables": _tables(sections[sid]["lists"]),
                "more": sections[sid]["more"],
            }
            for sid in store_ids
        ],
        "headline": _headline(metrics, store_ids, stores, previous, suggestions, stale_days, data_through),
        "changes": changes,
        "resolved": resolved,
        "outcomes": outcomes,
        "accuracy": accuracy,
        "charts": _charts(revenue, sales, products, stores, store_ids, data_through),
        "dataLevels": _levels(states, store_ids),
        "model": {
            "backtest": result["metrics"],
            "trainingDays": result["trainingDays"],
            "productsWithLearnedDiscountResponse": int(np.sum(learned.sd < 0.45)),
            "products": len(learned.products),
        },
        "runSeconds": round(time.perf_counter() - started, 1),
    }

    # Save: the suggestions on their own (for Done / Skip and outcome checks), the
    # report with copies of them (so the PDF needs nothing else).
    now = datetime.now(timezone.utc)
    # A report made again on the same day replaces the earlier one, keeping the
    # owner's Done / Skip marks on suggestions that are still there.
    old = await db["dailyreports"].find_one({"owner": owner, "storeId": store, "reportDate": utc_midnight(today)})
    marks = {}
    if old:
        async for m in db["suggestions"].find(
            {"reportId": old["_id"], "userStatus": {"$in": ["done", "skipped"]}},
            {"key": 1, "userStatus": 1, "userNote": 1, "userStatusAt": 1},
        ):
            marks[m["key"]] = {k: m.get(k) for k in ("userStatus", "userNote", "userStatusAt") if m.get(k) is not None}
    docs = []
    for s in suggestions:
        s["_id"] = ObjectId()
        docs.append({
            **{k: v for k, v in s.items() if k not in ("storeId", "productId")},
            "storeId": ObjectId(s["storeId"]),
            "productId": ObjectId(s["productId"]) if s.get("productId") else None,
            "owner": owner,
            "reportId": report_id,
            "reportDate": utc_midnight(today),
            "status": "open",
            "createdAt": now,
            **marks.get(s["key"], {}),
        })
    if docs:
        # Today's copy replaces the open one with the same key from earlier reports.
        await db["suggestions"].update_many(
            {"owner": owner, "key": {"$in": [d["key"] for d in docs]}, "status": "open"},
            {"$set": {"status": "superseded", "supersededBy": report_id}},
        )
        await db["suggestions"].insert_many(docs)
    if old:
        await db["suggestions"].delete_many({"reportId": old["_id"]})
        await db["dailyreports"].delete_one({"_id": old["_id"]})
    await db["dailyreports"].insert_one(doc)
    return doc


# ------------------------------------------------------------------ sections

def _sections(suggestions, store_ids):
    out = {sid: {"lists": {"actions": [], "orders": [], "prices": [], "data": []}, "more": {}} for sid in store_ids}
    for s in suggestions:
        out[s["storeId"]]["lists"][SECTION_OF[s["type"]]].append(s)
    for sid, entry in out.items():
        lists = entry["lists"]
        rank = {"remove_expired": 0, "discount": 1, "transfer": 1, "rotate": 2, "donate": 3}
        lists["actions"].sort(key=lambda s: (rank[s["type"]], s["details"].get("daysLeft", 0), -s["value"]))
        orders = sorted([s for s in lists["orders"] if s["type"] == "order"], key=lambda s: -s["value"])
        pauses = sorted([s for s in lists["orders"] if s["type"] == "pause_order"], key=lambda s: -s["details"].get("coverDays", 0))
        entry["more"]["orders"] = max(0, len(orders) - MAX_ORDERS)
        entry["more"]["pauses"] = max(0, len(pauses) - MAX_ORDERS)
        lists["orders"] = orders[:MAX_ORDERS] + pauses[:MAX_ORDERS]
        tests = sorted([s for s in lists["prices"] if s["type"] == "price_test"], key=lambda s: -s["value"])
        other = sorted([s for s in lists["prices"] if s["type"] != "price_test"], key=lambda s: -s["value"])
        entry["more"]["priceTests"] = max(0, len(tests) - MAX_PRICE_TESTS)
        lists["prices"] = other[:MAX_PRICE_OTHER] + tests[:MAX_PRICE_TESTS]
    return out


# The report's tables, in this order: (key, title, what it means, suggestion types,
# heading of the date column). The web page and the PDF both draw these.
LISTS = [
    ("remove", "Remove from the shelf", "Expired. Take these off the shelf and record them as waste.",
     ("remove_expired",), "Expired"),
    ("discount", "Discount or sell first",
     "Likely to be left at expiry at full price. Put them at the front, or on offer at the discount shown "
     "(you set the price).", ("discount", "rotate"), "Expires"),
    ("donate", "Donate or move",
     "Will not sell here before expiry. Give them away while still good (check each first), or send them to "
     "the store that will sell them.", ("donate", "transfer"), "Expires"),
    ("restock", "Restock",
     "Order these today. Each quantity covers sales until the delivery after next; subtract anything "
     "already on its way.", ("order",), "Arrives"),
    ("pause", "Skip the next order", "More in stock than will sell soon.", ("pause_order",), "Stock lasts"),
    ("promotions", "Promotions",
     "Price changes worth trying, from how each product's sales moved with its price. Tests are short and "
     "in one store; later reports show what they taught.", PRICE_TYPES, "For"),
]


def _rows(s: dict) -> list[dict]:
    """One table row per product (a donation or move lists several)."""
    d = s["details"]
    t = s["type"]

    def row(name, sku, batch, quantity, unit, when, action):
        return {"product": name, "sku": sku, "batch": batch,
                "quantity": qty_text(quantity, unit or "pcs") if quantity is not None else None,
                "when": when, "action": action}

    if t in ("donate", "transfer"):
        to = d.get("toStoreName")
        action = f"Donate by {date.fromisoformat(d['donateBy']):%d %b}" if t == "donate" else f"Move to {to}"
        return [row(i["productName"], i.get("sku"), i.get("batchId"), i["quantity"], i.get("unit"),
                    i.get("expiryDate"), action) for i in d["items"]]
    if t == "remove_expired":
        batches = d.get("batches") or []
        batch = batches[0] + (f" +{len(batches) - 1}" if len(batches) > 1 else "") if batches else None
        return [row(s["productName"], s["sku"], batch, d["quantity"], s["unit"], d.get("expiryDate"),
                    f"Remove (cost {inr(s['value'])})")]
    if t in ("discount", "rotate"):
        if t == "rotate" or not d.get("discount"):
            action = "Put at the front, full price"
        else:
            action = f"{d['discount']}% off"
        left = d.get("donateQuantity") or 0
        if left >= 1 and d.get("donateBy"):
            action += f"; donate {qty_text(left, s['unit'] or 'pcs')} left by {date.fromisoformat(d['donateBy']):%d %b}"
        return [row(s["productName"], s["sku"], s.get("batchId"), d["quantity"], s["unit"], d.get("expiryDate"), action)]
    if t == "order":
        usual = d.get("usualOrder")
        action = f"Order (usual {qty_text(usual, s['unit'] or 'pcs')})" if usual else "Order"
        return [row(s["productName"], s["sku"], None, d["quantity"], s["unit"], d.get("arrives"), action)]
    if t == "pause_order":
        usual = d.get("usualOrder")
        return [row(s["productName"], s["sku"], None, d["stock"], s["unit"], f"{d['coverDays']:.0f} days",
                    "Skip the next order" + (f" (usual {qty_text(usual, s['unit'] or 'pcs')})" if usual else ""))]
    if t == "price_test":
        return [row(s["productName"], s["sku"], None, None, None, f"{d['days']} days",
                    f"Test {d['discount']}% off (Rs {d['salePrice']:g})")]
    if t == "price_change":
        return [row(s["productName"], s["sku"], None, None, None, "2 weeks",
                    f"Try {d['discount']}% off (Rs {d['salePrice']:g})")]
    if t == "promo_loss":
        return [row(s["productName"], s["sku"], None, None, None, None,
                    f"Stop the regular {d['discount']}% offer")]
    return []


def report_items(store: dict):
    """Every suggestion shown for one store of a saved report."""
    yield from store.get("dataSteps", [])
    for t in store.get("tables", []):
        yield from t["items"]


def _tables(sections: dict) -> list[dict]:
    items = [x for key in ("actions", "orders", "prices") for x in sections.get(key, [])]
    out = []
    for key, title, about, types, when in LISTS:
        mine = [x for x in items if x["type"] in types]
        for x in mine:
            x["rows"] = _rows(x)
        out.append({"key": key, "title": title, "about": about, "when": when,
                    "count": sum(len(x["rows"]) for x in mine), "items": mine})
    return out


def _group_lists(suggestions, stores):
    """Donations and moves between stores become one list per store and day (or per
    destination store): that is how they get done, in one trip."""
    keep, groups = [], defaultdict(list)
    for s in suggestions:
        if s["type"] == "donate":
            groups[("donate", s["storeId"], s["details"]["donateBy"])].append(s)
        elif s["type"] == "transfer":
            groups[("transfer", s["storeId"], s["details"]["toStoreId"])].append(s)
        else:
            keep.append(s)
    for (kind, sid, extra), items in groups.items():
        items.sort(key=lambda s: -s["value"])
        lines = [{"productId": s["productId"], "productName": s["productName"], "sku": s["sku"], "batchId": s["batchId"],
                  "quantity": s["details"]["quantity"], "unit": s["unit"], "expiryDate": s["details"]["expiryDate"],
                  "value": s["value"]} for s in items]
        listing = "; ".join(f"{l['productName']} {qty_text(l['quantity'], l['unit'] or 'pcs')}" for l in lines[:12])
        if len(lines) > 12:
            listing += f"; and {len(lines) - 12} more"
        total = sum(l["value"] for l in lines)
        if kind == "donate":
            when = date.fromisoformat(extra)
            title = f"Donate {len(lines)} item{'s' if len(lines) > 1 else ''} by {when:%d %b}"
            reason = (f"{listing}. Likely to be left at expiry even with the suggested discounts; give them away while "
                      f"still good (about {inr(total)} at cost). Check each before giving.")
            key, window = f"donate:{sid}:{extra}", extra
        else:
            to = stores.get(extra, {}).get("name", "the other store")
            title = f"Move {len(lines)} item{'s' if len(lines) > 1 else ''} to {to}"
            reason = (f"{listing}. More than this store will sell before expiry, while {to} is forecast to run short "
                      f"of them; sold there at full price instead of discounted or wasted.")
            key, window = f"transfer:{sid}:{extra}", max(l["expiryDate"] for l in lines)
        first = items[0]
        keep.append({**first, "key": key, "productId": None, "batchId": None, "sku": None, "productName": None,
                     "unit": None, "value": round(total, 2), "title": title, "reason": reason,
                     "confidence": first["confidence"], "dataLevel": first["dataLevel"],
                     "details": {"items": lines, "count": len(lines), "daysLeft": min(s["details"].get("daysLeft", 0) for s in items),
                                 **({"donateBy": extra} if kind == "donate" else {"toStoreId": extra, "toStoreName": to})},
                     "expected": {"windowEnd": window}})
    return keep


def _data_steps(suggestions, states, ctx, store_ids, data_through, stale_days, result):
    """Folds the per-product 'no sales recorded' notes into one step per store and
    adds steps for new products, missing uploads and short histories."""
    keep = [s for s in suggestions if s["type"] != "data_step"]
    no_sales = defaultdict(list)
    dropped = defaultdict(list)
    for s in suggestions:
        if s["type"] == "data_step":
            if s["details"].get("kind") == "dropped":
                dropped[s["storeId"]].append(s["productName"])
            else:
                no_sales[s["storeId"]].append(s["productName"])
    steps = []

    def step(sid, key, title, reason, value=0.0, details=None):
        steps.append({
            "key": f"data_step:{sid}:{key}", "type": "data_step", "storeId": sid, "productId": None,
            "batchId": None, "sku": None, "productName": None, "category": None, "unit": None, "group": None,
            "dataLevel": None, "value": value, "title": title, "reason": reason, "confidence": "High",
            "details": details or {}, "expected": {},
        })

    for sid in store_ids:
        if stale_days > 0:
            step(sid, "upload", f"Upload sales after {data_through:%d %b}",
                 f"The newest sales in the app are from {data_through:%d %b} ({stale_days} day{'s' if stale_days > 1 else ''} "
                 "missing). Until they are uploaded the stock on record is higher than what is on the shelf, so this "
                 "report plays the missing days from the forecast.", 1e6, {"missingDays": stale_days})
        series = [st for st in states.values() if st.store_id == sid]
        little = [st for st in series if st.level == "little" and st.mean_daily > 0]
        if little:
            names = ", ".join(sorted(st.product["name"] for st in little)[:6])
            more = f" and {len(little) - 6} more" if len(little) > 6 else ""
            step(sid, "new-products", f"{len(little)} product{'s' if len(little) > 1 else ''} with under 2 weeks of sales",
                 f"{names}{more}. Record every sale, order small and often, and check the suggested orders by eye: "
                 "they are estimates until about 2 weeks of sales are in.", 1e5, {"count": len(little)})
        some = [st for st in series if st.level == "some"]
        if series and len(some) >= 0.5 * len(series):
            days = int(np.median([st.history_days for st in series]))
            step(sid, "history", f"Price suggestions start after 8 weeks of sales (this store has about {days} days)",
                 "Until then orders are based on recent sales and similar products, and no discount tests are "
                 "suggested.", 5e4, {"historyDays": days})
        if no_sales.get(sid):
            names = ", ".join(sorted(no_sales[sid])[:6])
            more = f" and {len(no_sales[sid]) - 6} more" if len(no_sales[sid]) > 6 else ""
            step(sid, "no-sales", f"{len(no_sales[sid])} product{'s' if len(no_sales[sid]) > 1 else ''} have stock but no sales recorded",
                 f"{names}{more}. Check they are on the shelf and that their sales are recorded under the right SKU.",
                 1e4, {"count": len(no_sales[sid])})
        if dropped[sid]:
            n = len(dropped[sid])
            names = ", ".join(sorted(dropped[sid])[:8]) + (f" and {n - 8} more" if n > 8 else "")
            step(sid, "dropped", f"{n} product{'s' if n > 1 else ''} not sold for 4 weeks or more, none in stock",
                 f"{names}. Left out of the orders: restock any you still sell.", 1e3, {"count": n})
    return keep + steps


def _tag_changes(suggestions, prev_keys):
    for s in suggestions:
        old = prev_keys.get(s["key"])
        if old is None:
            s["tag"], s["repeatDays"] = "new", 0
            continue
        s["repeatDays"] = int(old.get("repeatDays", 0)) + 1
        change = None
        a, b = old.get("details", {}), s["details"]
        if "quantity" in b and a.get("quantity"):
            diff = (b["quantity"] - a["quantity"]) / a["quantity"]
            if abs(diff) >= 0.15:
                change = f"quantity {qty_text(a['quantity'], s['unit'] or 'pcs')} -> {qty_text(b['quantity'], s['unit'] or 'pcs')}"
        if "discount" in b and a.get("discount") != b.get("discount") and a.get("discount") is not None:
            change = f"discount {a['discount']}% -> {b['discount']}%"
        if change:
            s["tag"], s["change"] = "changed", change
        else:
            s["tag"] = "repeat"
        if old.get("userStatus") == "skipped":
            s["note"] = "You skipped this before."


def _resolved(prev_keys, suggestions):
    now = {s["key"] for s in suggestions}
    out = []
    for key, old in prev_keys.items():
        if key in now or old["type"] == "data_step":
            continue
        out.append({"type": old["type"], "title": old["title"], "storeId": str(old["storeId"]),
                    "userStatus": old.get("userStatus")})
    return out[:15]


# ------------------------------------------------------------------ numbers

def _revenue_frame(sales: pd.DataFrame) -> pd.DataFrame:
    return sales.groupby(["storeId", "date"], as_index=False)["revenue"].sum()


async def _store_metrics(db, owner, store_ids, revenue, data_through, states, ctx, today, products):
    waste7 = await load_expired_value(db, owner, products, today - timedelta(days=7), today)
    waste_prev = await load_expired_value(db, owner, products, today - timedelta(days=14), today - timedelta(days=7))
    out = {}
    last = pd.Timestamp(data_through)
    for sid in store_ids:
        r = revenue[revenue["storeId"] == sid].set_index("date")["revenue"]
        yesterday = float(r.get(last, 0.0))
        same_day = [float(r.get(last - pd.Timedelta(days=7 * k), np.nan)) for k in range(1, 5)]
        same_day = [v for v in same_day if not np.isnan(v)]
        usual = float(np.mean(same_day)) if same_day else None
        series = [st for st in states.values() if st.store_id == sid]
        week = float(r[(r.index > last - pd.Timedelta(days=7))].sum())
        prev_week = float(r[(r.index <= last - pd.Timedelta(days=7)) & (r.index > last - pd.Timedelta(days=14))].sum())
        forecast7 = 0.0
        units7 = 0.0
        for st in series:
            i = ctx.panel.keys.index(st.key) if st.key in ctx.panel.keys else None
            if i is None:
                continue
            f = ctx.daily[i, :7].sum()
            units7 += f
            forecast7 += f * st.product["price"]
        out[sid] = {
            "salesLastDay": round(yesterday, 2),
            "salesLastDayDate": data_through.isoformat(),
            "usualForThatDay": round(usual, 2) if usual else None,
            "salesLast7": round(week, 2),
            "salesPrev7": round(prev_week, 2),
            "waste7": round(waste7.get(sid, 0.0), 2),
            "wastePrev7": round(waste_prev.get(sid, 0.0), 2),
            "atRisk": round(sum(st.at_risk_value for st in series), 2),
            "expiredOnShelf": round(sum(st.expired_value for st in series), 2),
            "stockoutRisk": int(sum(1 for st in series if st.cover_days is not None and st.cover_days < 1 and st.mean_daily > 0.2)),
            "forecast7": {"start": (data_through + timedelta(days=1)).isoformat(), "revenue": round(forecast7, 2),
                          "units": round(units7, 1)},
        }
    return out


def _headline(metrics, store_ids, stores, previous, suggestions, stale_days, data_through):
    total = lambda k: sum(metrics[s][k] or 0 for s in store_ids)
    last, usual = total("salesLastDay"), sum(metrics[s]["usualForThatDay"] or 0 for s in store_ids)
    parts = []
    if usual > 0:
        diff = (last - usual) / usual
        word = "above" if diff > 0 else "below"
        parts.append(f"{data_through:%A} sales were {inr(last)}, {abs(diff):.0%} {word} a normal {data_through:%A}.")
    at_risk = total("atRisk")
    prev_risk = None
    if previous:
        prev_risk = sum(st["metrics"]["atRisk"] for st in previous.get("stores", []) if st["storeId"] in store_ids)
    todo = sum(1 for s in suggestions if s["type"] in ACTION_TYPES)
    orders = sum(1 for s in suggestions if s["type"] == "order")
    count = Counter(s["type"] for s in suggestions)
    steps = [
        (count["remove_expired"], "to take off the shelf"),
        (count["discount"] + count["rotate"], "to discount or sell first"),
        (sum(len(s["details"].get("items", [])) for s in suggestions if s["type"] in ("donate", "transfer")),
         "to donate or move"),
        (orders, "to restock"),
    ]
    steps = [f"{n} {what}" for n, what in steps if n]
    if steps:
        parts.append("Today: " + (", ".join(steps[:-1]) + " and " + steps[-1] if len(steps) > 1 else steps[0]) + ".")
    else:
        parts.append("Nothing needs doing on the shelf today.")
    if stale_days:
        parts.append(f"Sales after {data_through:%d %b} are not uploaded yet.")
    return {
        "text": " ".join(parts),
        "salesLastDay": round(last, 2),
        "usualForThatDay": round(usual, 2) if usual else None,
        "waste7": round(total("waste7"), 2),
        "wastePrev7": round(total("wastePrev7"), 2),
        "atRisk": round(at_risk, 2),
        "atRiskPrev": round(prev_risk, 2) if prev_risk is not None else None,
        "actions": todo,
        "orders": orders,
        "new": sum(1 for s in suggestions if s.get("tag") == "new" and s["type"] != "data_step"),
    }


def _changes(ctx, sales, revenue, states, store_ids, data_through, today, prev_keys, suggestions):
    out = []
    last = pd.Timestamp(data_through)
    # categories trending against their last 4 weeks
    cat = {pid: p["category"] for pid, p in ctx.products.items()}
    s = sales[sales["storeId"].isin(store_ids)].assign(category=lambda d: d["productId"].map(cat))
    recent = s[s["date"] > last - pd.Timedelta(days=7)].groupby("category")["revenue"].sum()
    before = s[(s["date"] <= last - pd.Timedelta(days=7)) & (s["date"] > last - pd.Timedelta(days=35))].groupby("category")["revenue"].sum() / 4
    if s["date"].min() > last - pd.Timedelta(days=35):
        recent = recent.iloc[0:0]  # under 5 weeks of sales: no fair "last 4 weeks" to compare with
    for c in recent.index:
        b = before.get(c, 0)
        if b > 2000:
            diff = (recent[c] - b) / b
            if abs(diff) >= 0.2:
                out.append({"kind": "trend", "text": f"{c} sales {'up' if diff > 0 else 'down'} {abs(diff):.0%} this week against the last 4 weeks.",
                            "value": float(abs(recent[c] - b))})
    # festivals coming up
    panel = ctx.panel
    first_day = panel.dates[0].date()
    for f, fest in enumerate(FESTIVALS):
        for ds in fest["dates"]:
            d = date.fromisoformat(ds)
            ahead = (d - today).days
            if not 0 <= ahead <= 21:
                continue
            # Has the data been through this festival before (window and 4 weeks before it)?
            seen_before = any(first_day <= date.fromisoformat(x) - timedelta(days=fest["before"] + 28)
                              and date.fromisoformat(x) < d for x in fest["dates"])
            prior = panel.festival_prior[:, f] if panel.festival_prior is not None else np.ones(len(panel.keys))
            moved = sorted({ctx.products[p]["name"] for i, (p, sid) in enumerate(panel.keys)
                            if sid in store_ids and p in ctx.products and prior[i] >= 1.3})
            examples = ", ".join(moved[:5]) + (f" and {len(moved) - 5} more" if len(moved) > 5 else "")
            text = f"{fest['name']} in {ahead} days ({d:%d %b})."
            if seen_before:
                text += f" Orders above use how each product sold around the last {fest['name']}."
            elif moved:
                text += (f" There are no sales from a past {fest['name']} yet, so orders above add the usual rise "
                         f"for festival items ({examples}). Check those against what you expect; next time they "
                         f"come from your own sales.")
            else:
                text += f" There are no sales from a past {fest['name']} yet; add stock by hand for items you know sell more."
            out.append({"kind": "festival", "text": text, "value": 1e6 - ahead})
    # new products and data levels
    first = s.groupby("productId")["date"].min()
    new = [ctx.products[p]["name"] for p, d in first.items() if d > last - pd.Timedelta(days=7) and p in ctx.products]
    if new:
        out.append({"kind": "new", "text": f"New products this week: {', '.join(sorted(new)[:6])}{' and more' if len(new) > 6 else ''}.", "value": 5e5})
    crossed = [st for st in states.values() if st.store_id in store_ids and 56 <= st.history_days < 63]
    if crossed:
        out.append({"kind": "data", "text": f"{len(crossed)} product-store{'s' if len(crossed) > 1 else ''} now have 8 weeks of sales: price suggestions start for them.", "value": 4e5})
    out.sort(key=lambda c: -c["value"])
    return out[:12]


def _charts(revenue, sales, products, stores, store_ids, data_through):
    last = pd.Timestamp(data_through)
    days = pd.date_range(last - pd.Timedelta(days=27), last, freq="D")
    series = []
    for sid in store_ids:
        r = revenue[revenue["storeId"] == sid].set_index("date")["revenue"].reindex(days, fill_value=0)
        series.append({"storeId": sid, "name": stores[sid]["name"], "values": [round(float(v), 0) for v in r]})
    cat = {pid: p["category"] for pid, p in products.items()}
    s = sales[sales["storeId"].isin(store_ids)].assign(category=lambda d: d["productId"].map(cat))
    now = s[s["date"] > last - pd.Timedelta(days=28)].groupby("category")["revenue"].sum()
    before = s[(s["date"] <= last - pd.Timedelta(days=28)) & (s["date"] > last - pd.Timedelta(days=56))].groupby("category")["revenue"].sum()
    cats = sorted(now.index, key=lambda c: -now[c])
    return {
        "dailyRevenue": {"dates": [d.date().isoformat() for d in days], "series": series},
        "categories": [{"category": c, "last28": round(float(now[c]), 0), "prev28": round(float(before.get(c, 0)), 0)} for c in cats],
    }


def _levels(states, store_ids):
    counts = Counter()
    groups = Counter()
    for st in states.values():
        if st.store_id in store_ids:
            counts[st.level] += 1
            groups[GROUP_LABEL[st.group]] += 1
    return {"levels": dict(counts), "groups": dict(groups)}


async def _accuracy(db, owner, store, revenue, data_through):
    """How the forecast made a week ago compared with what sold."""
    cutoff = utc_midnight(data_through - timedelta(days=6))
    old = await db["dailyreports"].find_one(
        {"owner": owner, "storeId": store, "stores.metrics.forecast7.start": {"$lte": cutoff.date().isoformat()}},
        sort=[("reportDate", -1)],
    )
    if not old:
        return None
    rows = []
    for st in old["stores"]:
        f = st["metrics"]["forecast7"]
        start = pd.Timestamp(f["start"])
        r = revenue[(revenue["storeId"] == st["storeId"]) & (revenue["date"] >= start) & (revenue["date"] < start + pd.Timedelta(days=7))]
        if r.empty:
            continue
        actual = float(r["revenue"].sum())
        rows.append({"storeId": st["storeId"], "name": st["name"], "from": f["start"], "forecast": f["revenue"],
                     "actual": round(actual, 2), "error": round((f["revenue"] - actual) / actual, 3) if actual else None})
    return {"reportDate": old["reportDate"], "stores": rows} if rows else None


# ------------------------------------------------------------------ outcomes

async def _evaluate_outcomes(db, owner, store, sales, panel, data_through, products, stores, today):
    """Checks open suggestions whose time window the data now covers."""
    query = {"owner": owner, "status": "open", "outcome": None,
             "expected.windowEnd": {"$lte": data_through.isoformat()}}
    if store:
        query["storeId"] = store
    items = []
    by_key = {}
    s = sales.set_index(["productId", "storeId"]).sort_index()
    async for sug in db["suggestions"].find(query).sort("reportDate", -1).limit(200):
        if sug["key"] in by_key:
            continue
        by_key[sug["key"]] = True
        outcome = await _outcome(db, owner, sug, s, panel, products)
        if outcome is None:
            continue
        outcome["evaluatedAt"] = datetime.now(timezone.utc)
        await db["suggestions"].update_one({"_id": sug["_id"]}, {"$set": {"outcome": outcome, "status": "evaluated"}})
        items.append({
            "suggestionId": str(sug["_id"]), "type": sug["type"], "title": sug["title"],
            "storeId": str(sug["storeId"]), "storeName": stores.get(str(sug["storeId"]), {}).get("name"),
            "suggestedOn": as_date(sug["reportDate"]).isoformat(), **outcome,
        })
    # Also count suggestions the owner only marked (donations, moves) since the last report.
    followed = sum(1 for i in items if i.get("followed") is True)
    skipped = sum(1 for i in items if i.get("followed") is False)
    saved = sum(i.get("saved", 0) or 0 for i in items)
    missed = sum(i.get("missed", 0) or 0 for i in items)
    items.sort(key=lambda i: -(abs(i.get("saved", 0) or 0) + abs(i.get("missed", 0) or 0)))
    return {"items": items[:20], "followed": followed, "skipped": skipped, "saved": round(saved, 2),
            "missed": round(missed, 2), "checked": len(items)}


def _window(s, pid, sid, start, end):
    try:
        rows = s.loc[(pid, sid)]
    except KeyError:
        return pd.DataFrame(columns=["date", "qty", "revenue", "discount"])
    if isinstance(rows, pd.Series):
        rows = rows.to_frame().T
    return rows[(rows["date"] >= pd.Timestamp(start)) & (rows["date"] <= pd.Timestamp(end))]


async def _outcome(db, owner, sug, s, panel, products):
    kind = sug["type"]
    pid, sid = str(sug["productId"]) if sug.get("productId") else None, str(sug["storeId"])
    product = products.get(pid, {}) if pid else {}
    unit = product.get("unit", "pcs")
    cost, price = product.get("cost", 0), product.get("price", 0)
    start = as_date(sug["reportDate"])
    end = as_date(sug["expected"].get("windowEnd")) if sug.get("expected") else None
    user = sug.get("userStatus")
    exp = sug.get("expected", {})
    det = sug.get("details", {})

    if kind in ("discount", "rotate"):
        batch = await db["batches"].find_one({"owner": owner, "storeId": sug["storeId"], "productId": sug["productId"],
                                              "batchId": sug["batchId"]})
        if batch is None:
            return None
        left = float(batch["quantityRemaining"]) + float(batch.get("writtenOffQuantity") or 0)
        rows = _window(s, pid, sid, start, end)
        if kind == "discount":
            followed = bool(((rows["discount"] >= det.get("discount", 0) - 2) & (rows["qty"] > 0)).any()) if len(rows) else False
        else:
            followed = None
        if user == "skipped":
            followed = False
        elif user == "done":
            followed = True
        no_action = float(exp.get("wasteNoAction", 0))
        if followed:
            saved = max(0.0, no_action - left) * cost
            text = (f"Done. {qty_text(left, unit)} left at expiry; without it about {qty_text(no_action, unit)} "
                    f"was expected. About {inr(saved)} of stock saved.")
            return {"followed": True, "text": text, "saved": round(saved, 2), "leftAtExpiry": left}
        missed = left * cost
        text = (f"Not {('discounted' if kind == 'discount' else 'moved to the front')}: {qty_text(left, unit)} "
                f"left at expiry ({inr(missed)} at cost)." if followed is False else
                f"{qty_text(left, unit)} left at expiry (expected {qty_text(no_action, unit)} without action).")
        return {"followed": followed, "text": text, "missed": round(missed, 2) if followed is False else 0,
                "leftAtExpiry": left}

    if kind == "order":
        receipts = []
        async for b in db["batches"].find({"owner": owner, "storeId": sug["storeId"], "productId": sug["productId"],
                                           "receivedDate": {"$gte": datetime(start.year, start.month, start.day),
                                                            "$lte": datetime(end.year, end.month, end.day)}}):
            receipts.append(float(b["initialQuantity"]))
        suggested = float(det.get("quantity", 0))
        if not receipts:
            return {"followed": False if user != "done" else True,
                    "text": f"No delivery recorded (suggested {qty_text(suggested, unit)})."}
        got = sum(receipts)
        close = suggested > 0 and abs(got - suggested) / suggested <= 0.25
        return {"followed": close or user == "done",
                "text": f"Received {qty_text(got, unit)} (suggested {qty_text(suggested, unit)})."}

    if kind == "pause_order":
        count = await db["batches"].count_documents({"owner": owner, "storeId": sug["storeId"], "productId": sug["productId"],
                                                     "receivedDate": {"$gte": datetime(start.year, start.month, start.day)}})
        return {"followed": count == 0, "text": "No new delivery since." if count == 0 else f"{count} more deliveries arrived."}

    if kind in ("price_change", "price_test", "promo_loss"):
        rows = _window(s, pid, sid, start, end)
        days = max(1, (end - start).days)
        if not len(rows):
            return None
        pct = det.get("discount", 0)
        on_offer = float(np.mean(rows["discount"] >= pct - 2)) if pct else 0.0
        base = float(exp.get("baselinePerDay") or 0)
        sold = float(rows["qty"].sum())
        if kind == "promo_loss":
            share = float(np.mean(rows["discount"] > 0.5))
            followed = share <= 0.1
            return {"followed": followed if user != "skipped" else False,
                    "text": "Promotions stopped." if followed else f"Still on offer {share:.0%} of the days."}
        followed = on_offer >= 0.5
        if user == "skipped":
            followed = False
        if not followed:
            return {"followed": False, "text": "Price was not changed."}
        if base > 0:
            measured = sold / (base * days) - 1
            e = np.log(max(sold / (base * days), 1e-3)) / -np.log(1 - pct / 100) if pct else None
            text = (f"Done. Sold {qty_text(sold, unit)}, {measured:+.0%} against the forecast at full price"
                    + (f" (the model now puts its response at about {e:.1f})." if e is not None else "."))
            extra = sold * (price * (1 - pct / 100) - cost) - base * days * (price - cost)
            return {"followed": True, "text": text, "saved": round(extra, 2), "measuredLift": round(measured, 3)}
        return {"followed": True, "text": f"Done. Sold {qty_text(sold, unit)}."}

    if kind in ("donate", "transfer", "remove_expired"):
        if user is None:
            return None if (date.today() - start).days < 14 else {"followed": None, "text": "Not marked done or skipped."}
        return {"followed": user == "done", "text": "Marked done." if user == "done" else "Marked skipped."}
    return None
