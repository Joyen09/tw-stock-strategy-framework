import numpy as np
import pandas as pd
import pytest

from tools.bull_flag_study import BUY, SELL, portfolio, pool_index, prepare, report, run, signal, trade

IDX = pd.bdate_range("2014-10-01", periods=600)


def flag(after, k=100):
    """k 天平盤 100，5 天拉到 125，4 天小回，再接 after=[(o,h,l,c,v)]，之後維持最後收盤。"""
    r = [(100, 100.5, 99.5, 100, 1000)] * k
    r += [(c, c + .5, c - .5, c, 3000) for c in (105, 110, 115, 120, 125)]
    r += [(c, c + .5, c - .5, c, 800) for c in (123, 122, 121, 121)]
    r += after
    r += [(r[-1][3],) * 4 + (1000,)] * (200 - len(r))
    return pd.DataFrame(r, columns=["open", "high", "low", "close", "volume"], index=IDX[:200], dtype=float)


UP = (122, 126, 122, 126, 5000)
T = 109


def arr(df):
    return prepare({"x": df})["x"]


def test_signal_and_requirements():
    x = arr(flag([UP]))
    assert signal(x["c"], x["h"], x["v"], T, v50=x["v50"]) == pytest.approx(123.5)
    y = arr(flag([UP[:4] + (1500,)]))                          # 量不夠
    assert signal(y["c"], y["h"], y["v"], T, v50=y["v50"]) is None
    z = arr(flag([(122, 123, 121, 123, 5000)]))                # 沒突破
    assert signal(z["c"], z["h"], z["v"], T, v50=z["v50"]) is None


def test_no_lookahead():
    a, b = arr(flag([UP])), arr(flag([UP, (138, 138, 138, 138, 9e9)]))
    for t in range(60, T + 1):
        assert signal(a["c"], a["h"], a["v"], t, v50=a["v50"]) == signal(b["c"], b["h"], b["v"], t, v50=b["v50"])


def go(after):
    x = arr(flag([UP] + after))
    return trade(x["o"], x["h"], x["c"], x["ma20"], T, 123.5)


def test_failed_breakout_sold_next_open():
    i, d, net, _ = go([(126, 126, 120, 121, 1000), (120, 121, 119, 120, 1000)])
    assert (i, d) == (110, 111) and net == pytest.approx(120 * (1 - SELL) / (126 * (1 + BUY)) - 1)


def test_cannot_buy_limit_up_or_chase():
    assert go([(138.5, 138.5, 138.5, 138.5, 10)]) is None
    assert go([(131, 132, 130, 131, 10)]) is None


def test_limit_down_delays_exit():
    _, d, net, _ = go([(126, 126, 120, 121, 1), (109, 109, 109, 109, 1), (105, 106, 104, 105, 1)])
    assert d == 112 and net == pytest.approx(105 * (1 - SELL) / (126 * (1 + BUY)) - 1)


def test_partial_profit():
    _, _, _, legs = go([(126, 130, 126, 130, 1), (135, 143, 135, 142, 1), (142, 142, 110, 129, 1), (129, 130, 128, 129, 1)])
    assert legs[0][:2] == (111, 0.3) and legs[0][2] == pytest.approx(123.5 * 1.15)
    assert sum(w for _, w, _ in legs) == pytest.approx(1)


def test_portfolio_matches_single_trade():
    P = prepare({"x": flag([UP, (126, 126, 120, 121, 1000), (120, 121, 119, 120, 1000)])})
    days = P["x"]["ix"]
    R = run(P, {d: True for d in days}, pool_index(P, days), start="2014-10-01")
    nav, n = portfolio(P, R, days, slots=1)
    assert n == 1 and nav.iloc[-1] - 1 == pytest.approx(R.net.iloc[0], abs=1e-9)


def test_random_walk_has_no_edge():
    r = np.random.default_rng(5)
    raw = {}
    for s in range(60):
        c = 50 * np.exp(np.cumsum(r.normal(0, .03, 600)))
        raw[str(s)] = pd.DataFrame({"open": np.r_[50, c[:-1]], "high": c * 1.01, "low": c * .99, "close": c,
                                    "volume": r.lognormal(8, .8, 600)}, index=IDX)
    ck = report(raw, pd.Series(np.linspace(1, 2, 600), index=IDX), "2015-01-01")
    assert ck and not all(k for _, k, _ in ck)
