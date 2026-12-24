import numpy as np
import pandas as pd
import pytest

from tools.blave_examples_study import (BUY, FGRID, MGRID, SELL, equal_weights, foreign_weights, judge,
                                        momentum_weights, panel, simulate, week_first)

IX = pd.bdate_range("2014-01-01", periods=900)


def rw(n=40, seed=1, drift=0.0):
    r = np.random.default_rng(seed)
    c = pd.DataFrame(50 * np.exp(np.cumsum(r.normal(drift, .02, (900, n)), axis=0)), index=IX, columns=[str(i) for i in range(n)])
    return c.shift(1).fillna(50.0), c


def test_grids():
    assert len(FGRID) == len(set(FGRID)) == len(MGRID) == len(set(MGRID)) == 9


def test_single_stock_pays_cost_and_fills_next_open():
    ix = pd.bdate_range("2020-01-06", periods=10)        # 週一起
    c = pd.DataFrame({"a": [10.] * 10}, index=ix)
    o = c.copy()
    o.iloc[1], c.iloc[1:] = 10.5, 11.0                   # 週一收盤決定，週二 10.5 買到
    nav, _ = simulate(o, c, pd.DataFrame({"a": 1.0}, index=ix), "2020-01-01")
    assert nav.iloc[-1] == pytest.approx(11 / 10.5 / (1 + BUY), rel=1e-9)


def test_exit_cost():
    ix = pd.bdate_range("2020-01-06", periods=10)
    c = pd.DataFrame({"a": [10.] * 10}, index=ix)
    w = pd.DataFrame({"a": [1.0] * 5 + [0.0] * 5}, index=ix)
    assert simulate(c, c, w, "2020-01-01")[0].iloc[-1] == pytest.approx((1 - SELL) / (1 + BUY))


def test_limit_up_open_not_bought():
    ix = pd.bdate_range("2020-01-06", periods=5)
    c = pd.DataFrame({"a": [10., 11, 12, 12, 12]}, index=ix)
    o = pd.DataFrame({"a": [10., 11, 11, 12, 12]}, index=ix)
    assert simulate(o, c, pd.DataFrame({"a": 1.0}, index=ix), "2020-01-01")[0].iloc[-1] == 1.0


def test_no_lookahead():
    o, c = rw()
    f = pd.DataFrame(np.random.default_rng(2).normal(size=c.shape), index=IX, columns=c.columns)
    c2, f2 = c.copy(), f.copy()
    c2.iloc[700:] *= 3
    f2.iloc[700:] += 50
    pd.testing.assert_frame_equal(momentum_weights(c).iloc[:700], momentum_weights(c2).iloc[:700])
    pd.testing.assert_frame_equal(foreign_weights(f).iloc[:700], foreign_weights(f2).iloc[:700])


def test_weights_sum():
    _, c = rw()
    assert momentum_weights(c).sum(axis=1).iloc[-1] == pytest.approx(1)
    assert equal_weights(c).sum(axis=1).iloc[-1] == pytest.approx(1)
    assert week_first(IX).sum() == pytest.approx(180, abs=2)


def test_noise_fails_and_planted_edge_passes():
    o, c = rw()
    b = c.mean(axis=1)
    ck = judge("雜訊", o, c, lambda w, n: momentum_weights(c, w, n), MGRID, b, "2015-01-01")
    assert not all(k for _, k, _ in ck)
    # 外資買了之後幾週真的會漲 → 應該測得出來
    r = np.random.default_rng(3)
    f = pd.DataFrame(np.repeat(r.normal(size=(45, 40)), 20, axis=0), index=IX, columns=c.columns)
    ret = r.normal(0, .015, f.shape) + 0.003 * f.rolling(40, min_periods=1).mean().shift(2).fillna(0).to_numpy() * 3
    c = pd.DataFrame(50 * np.exp(np.cumsum(ret, axis=0)), index=IX, columns=c.columns)
    ck = judge("有料", c.shift(1).fillna(50.0), c, lambda a, w: foreign_weights(f, a, w), FGRID, c.mean(axis=1), "2015-01-01")
    assert ck[0][1]


def test_panel_rescales_flow_across_split():
    ix = pd.bdate_range("2020-01-06", periods=100)
    p = np.r_[np.full(50, 100.), np.full(50, 25.)]
    df = pd.DataFrame({"open": p, "high": p, "low": p, "close": p, "volume": 1000.}, index=ix)
    _, c, f = panel({"a": df}, {"a": pd.DataFrame({"foreign_net": 10.0}, index=ix)})
    assert c["a"].iloc[0] == pytest.approx(25) and f["a"].iloc[0] == pytest.approx(40) and f["a"].iloc[-1] == 10
