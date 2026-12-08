import numpy as np
import pandas as pd

from app.uncertainty import estimate_spread, simulate_demand


class FakePanel:
    def __init__(self, actual, discount):
        S, T = actual.shape
        self.qty = np.nan_to_num(actual)
        self.first_day = np.zeros(S, dtype=int)
        self.category = np.zeros(S, dtype=int)
        self.discount = discount
        self.dates = pd.date_range("2026-01-05", periods=T, freq="D")  # no festivals in this stretch


def test_discount_days_do_not_count_as_noise():
    rng = np.random.default_rng(0)
    S, T = 6, 28
    pred = np.full((S, T), 20.0)
    actual = rng.poisson(20, (S, T)).astype(float)
    discount = np.zeros((S, T))
    discount[:, ::2] = 50
    boosted = np.where(discount > 0, actual * 3, actual)   # 50% off triples sales
    alpha, _ = estimate_spread(FakePanel(boosted, discount), (pred, boosted))
    assert alpha.max() < 0.2


def test_simulated_futures_keep_the_forecast_mean():
    rng = np.random.default_rng(1)
    paths = simulate_demand(np.full(14, 5.0), 0.3, 0.25, False, 4000, rng)
    assert abs(paths.mean() - 5.0) < 0.2
    assert paths.std() > np.sqrt(5.0)   # more spread than a plain Poisson count
