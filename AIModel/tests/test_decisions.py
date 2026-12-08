"""The suggestion engine on small hand-made shops."""

from datetime import date, timedelta

import numpy as np
import pandas as pd

from app import elasticity
from app.decisions import Context, Engine
from app.forecasting import build_panel

TODAY = date(2026, 12, 8)


def shop(products, daily_sales, days=90):
    """products: {id: dict}; daily_sales: {id: units a day} (flat history)."""
    dates = pd.date_range(TODAY - timedelta(days=days), periods=days, freq="D")
    rng = np.random.default_rng(1)
    rows = []
    for pid, rate in daily_sales.items():
        for d in dates:
            q = float(rng.poisson(rate))
            rows.append((pid, "S1", d, q, q * products[pid]["price"], 0.0))
    sales = pd.DataFrame(rows, columns=["productId", "storeId", "date", "qty", "revenue", "discount"])
    frame = pd.DataFrame({"productId": list(products), "name": [p["name"] for p in products.values()],
                          "category": [p["category"] for p in products.values()],
                          "unit": [p["unit"] for p in products.values()],
                          "shelfLife": [p["shelfLife"] for p in products.values()]})
    batches = pd.DataFrame(columns=["productId", "storeId", "initial", "received", "expiry", "order"])
    return build_panel(sales, batches, frame)


def product(name, category, cost, price, shelf_life, unit="pcs"):
    return {"sku": name[:6], "name": name, "category": category, "unit": unit, "cost": cost, "price": price,
            "shelfLife": shelf_life, "leadTimeDays": None}


def run(products, rates, batches, receipts=None, horizon=60):
    panel = shop(products, rates)
    # a flat forecast at the true rate keeps the test about decisions, not forecasting
    daily = np.array([[rates[p] for _ in range(horizon)] for p, _ in panel.keys], dtype=float)
    S = len(panel.keys)
    ctx = Context(panel=panel, daily=daily, forecast_start=TODAY, today=TODAY,
                  alpha=np.full(S, 0.1), sigma=np.full(S, 0.15), elasticity=elasticity.estimate(panel),
                  products=products, stores={"S1": {"name": "Shop", "code": "S1"}}, batches=batches,
                  recent_receipts=receipts or {}, rng=np.random.default_rng(3))
    return Engine(ctx).run()


def batch(pid, bid, remaining, received_days_ago, expires_in, initial=None):
    return {"batchId": bid, "productId": pid, "storeId": "S1", "remaining": float(remaining),
            "initial": float(initial or remaining), "received": TODAY - timedelta(days=received_days_ago),
            "expiry": TODAY + timedelta(days=expires_in)}


def of_type(out, kind):
    return [s for s in out["suggestions"] if s["type"] == kind]


def test_empty_shelf_of_milk_gets_an_order_near_a_days_sales():
    products = {"MILK": product("Toned Milk 500ml", "Dairy", 24, 28, 2)}
    out = run(products, {"MILK": 30}, [])
    orders = of_type(out, "order")
    assert len(orders) == 1
    # covers sales until the next delivery (1 day after the 1-day lead), not weeks of them
    assert 30 <= orders[0]["details"]["quantity"] <= 110


def test_expired_stock_is_taken_off_the_shelf():
    products = {"CHEE": product("Cheese Slices 200g", "Dairy", 110, 140, 90)}
    out = run(products, {"CHEE": 3}, [batch("CHEE", "B-OLD", 12, 95, -2)])
    removals = of_type(out, "remove_expired")
    assert len(removals) == 1 and removals[0]["details"]["quantity"] == 12


def test_very_fresh_food_only_gets_an_order():
    # milk (2-day life): leftovers are thrown out at expiry, the order is what matters
    products = {"MILK": product("Toned Milk 500ml", "Dairy", 24, 28, 2)}
    out = run(products, {"MILK": 30}, [batch("MILK", "B-OLD", 12, 4, -2), batch("MILK", "B-NEW", 60, 1, 1)])
    kinds = {s["type"] for s in out["suggestions"]}
    assert kinds <= {"order", "pause_order", "data_step"}, kinds
    assert of_type(out, "order")


def test_shampoo_overstock_gets_an_early_small_discount_not_a_last_day_one():
    # 400 bottles that sell 2 a day and expire in 90 days: about 220 would be left.
    products = {"SHAM": product("Herbal Shampoo 340ml", "Personal Care", 150, 199, 730)}
    out = run(products, {"SHAM": 2}, [batch("SHAM", "B-SH", 400, 600, 90)], horizon=120)
    acts = [s for s in out["suggestions"] if s["type"] in ("discount", "donate", "rotate")]
    assert acts, "a batch that will not sell in time needs a suggestion"
    discounts = of_type(out, "discount")
    if discounts:
        # far from expiry: a moderate discount, never the clearance maximum
        assert discounts[0]["details"]["discount"] <= 30
    assert not of_type(out, "order")


def test_long_life_stock_far_above_need_pauses_orders():
    products = {"COLA": product("Cola 2L", "Beverages", 70, 95, 180)}
    out = run(products, {"COLA": 3}, [batch("COLA", "B-CO", 600, 10, 170)], horizon=120)
    assert of_type(out, "pause_order")
    assert not of_type(out, "order")


def test_thin_margin_order_still_aims_to_have_stock_most_days():
    from app.decisions import MIN_SERVICE
    products = {"MILK": product("Double Toned Milk 500ml", "Dairy", 23, 25, 2)}
    out = run(products, {"MILK": 20}, [])
    order = of_type(out, "order")[0]
    assert order["details"]["serviceTarget"] >= MIN_SERVICE
