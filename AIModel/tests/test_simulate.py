import numpy as np

from app.simulate import play, step_means, steps_until


def test_steps_daily_then_weekly():
    starts, lengths = steps_until(40)
    assert list(starts[:3]) == [0, 1, 2]
    assert all(lengths[:28] == 1)
    assert list(lengths[28:]) == [7, 5]
    assert starts[-1] + lengths[-1] == 40


def test_step_means_extends_past_forecast_with_last_week():
    daily = np.array([1.0] * 7 + [2.0] * 7)
    starts, lengths = np.array([0, 14]), np.array([14, 7])
    means = step_means(daily, starts, lengths)
    assert means[0] == 21.0
    assert means[1] == 14.0  # 7 days at the last week's average of 2


def test_oldest_batch_sells_first_and_leftover_is_waste():
    # two batches: 10 received earlier expiring day 3, 10 newer expiring day 10
    stock = np.array([10.0, 10.0])
    received = np.array([-5, 0])
    expiry = np.array([3, 10])
    starts, lengths = steps_until(10)
    demand = np.full((1, len(starts)), 2.0)
    out = play(stock, received, expiry, demand, starts, lengths)
    # days 0-2: 6 sold from the old batch, 4 wasted at day 3; days 3-9 want 14 from
    # the new batch of 10, so 4 go unserved
    assert np.isclose(out.sold[0, 0], 6)
    assert np.isclose(out.waste[0, 0], 4)
    assert np.isclose(out.sold[0, 1], 10)
    assert np.isclose(out.lost[0], 4)


def test_empty_shelf_is_lost_demand():
    starts, lengths = steps_until(5)
    out = play(np.array([3.0]), np.array([0]), np.array([30]), np.full((1, 5), 1.0), starts, lengths)
    assert np.isclose(out.lost[0], 2)


def test_discount_boost_stays_on_the_discounted_batch():
    # A discounted batch of 5 with a x2 lift, plus a full-price batch of 100. Demand 4
    # a day: the discounted batch sells 5 on day 0 (it would sell 8), then the rest of
    # the day's shoppers (1.5 of the base 4) buy the other batch at the normal rate.
    stock = np.array([100.0, 5.0])
    received = np.array([0, 0])
    expiry = np.array([30, 30])
    starts, lengths = steps_until(1)
    out = play(stock, received, expiry, np.array([[4.0]]), starts, lengths, first=1, multiplier=np.array([2.0]))
    assert np.isclose(out.sold[0, 1], 5)
    assert np.isclose(out.sold[0, 0], 4 * (1 - 5 / 8))
