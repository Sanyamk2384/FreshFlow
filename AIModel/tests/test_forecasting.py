import numpy as np
import pandas as pd

from app.forecasting import (FESTIVALS, PRIOR_TRUST, build_panel, festival_boost, festival_uplifts,
                             product_tags, unconstrain)


def test_unconstrain_recovers_demand_behind_sold_out_days():
    rng = np.random.default_rng(0)
    lam = rng.gamma(8, 24 / 8, (100, 56))
    demand = rng.poisson(lam).astype(float)
    stock = np.full_like(demand, 18.0)
    sales = np.minimum(demand, stock)
    sold_out = demand >= stock
    estimate = unconstrain(sales, sold_out, np.zeros_like(sold_out))
    assert sales.mean() < 0.8 * demand.mean()               # what the till recorded
    assert abs(estimate.mean() / demand.mean() - 1) < 0.1    # what shoppers wanted


def test_unconstrain_leaves_normal_days_and_blanks_empty_days():
    sales = np.array([[5.0, 6.0, 0.0, 4.0]])
    sold_out = np.zeros((1, 4), dtype=bool)
    empty = np.array([[False, False, True, False]])
    out = unconstrain(sales, sold_out, empty)
    assert np.array_equal(out[0, [0, 1, 3]], [5.0, 6.0, 4.0])
    assert np.isnan(out[0, 2])


def test_product_tags_from_name_and_category():
    assert product_tags("Sugar 1kg", "Staples") >= {"sweets"}
    assert "ghee" in product_tags("Pure Cow Ghee 1L", "Staples")
    assert product_tags("Basmati Rice 1kg", "Staples") == set()
    assert "cleaning" in product_tags("Something New", "Household Cleaning")
    # whole words only: "Eggplant" is not eggs
    assert "egg" not in product_tags("Eggplant", "Fruits & Vegetables")


def _panel(names, days, start="2026-09-01"):
    dates = pd.date_range(start, periods=days, freq="D")
    rows = [(f"P{i}", "S1", d, 10.0, 100.0, 0.0) for i in range(len(names)) for d in dates]
    sales = pd.DataFrame(rows, columns=["productId", "storeId", "date", "qty", "revenue", "discount"])
    products = pd.DataFrame({"productId": [f"P{i}" for i in range(len(names))], "name": names,
                             "category": ["Staples"] * len(names), "unit": ["pcs"] * len(names),
                             "shelfLife": [365.0] * len(names)})
    batches = pd.DataFrame(columns=["productId", "storeId", "initial", "received", "expiry", "order"])
    return build_panel(sales, batches, products)


def test_festival_prior_applies_only_to_tagged_products_without_history():
    panel = _panel(["Sugar 1kg", "Basmati Rice 1kg"], 60)  # data ends 30 Oct 2026; Diwali 8 Nov
    diwali = [f for f, fest in enumerate(FESTIVALS) if fest["name"] == "Diwali"][0]
    T = panel.qty.shape[1]
    boost = festival_boost(panel, festival_uplifts(panel.demand, panel.dates[0]), T, 14)
    day = (pd.Timestamp("2026-11-08") - panel.dates[-1]).days - 1  # index of Diwali in the forecast
    sugar = FESTIVALS[diwali]["effects"]["sweets"] * FESTIVALS[diwali]["effects"]["baking"]
    assert np.isclose(boost[0, day], 1 + (sugar - 1) * PRIOR_TRUST, rtol=0.05)
    assert np.allclose(boost[1], 1.0)


def test_discounted_days_count_at_full_price_in_the_level():
    from app.forecasting import origin_stats
    A = np.array([[10.0] * 14 + [20.0] * 14])           # second half sold at 50% off
    D = np.array([[0.0] * 14 + [50.0] * 14])
    response = np.array([1.0])                            # 50% off doubles sales
    stats = origin_stats(A, A, np.ones_like(A), np.array([28]), pd.Timestamp("2026-01-01"), D, response)
    assert np.isclose(stats["level"][0, 0], 10.0)
