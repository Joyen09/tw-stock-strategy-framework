import numpy as np
import pandas as pd
import pytest

from tools.cash_at_lows_study import BUY, SELL, dip_buys, simulate, stats, study, target_b, target_c, target_d


def _px(vals):
    return pd.Series(np.asarray(vals, float), index=pd.bdate_range("2003-01-01", periods=len(vals)))


CRASH = _px(np.concatenate([np.linspace(80, 100, 300), np.linspace(99, 55, 45), np.linspace(56, 130, 200)]))


def test_c_scales_in_and_goes_full_above_ma():
    t = target_c(CRASH)
    dd = CRASH / 100 - 1
    spell = t.iloc[305:345]
    assert t.iloc[299] == 1.0 and set(np.round(spell, 3)) == {0.0, 0.333, 0.667, 1.0}
    assert np.allclose(spell[(dd.iloc[305:345] <= -0.21) & (dd.iloc[305:345] > -0.29)], 1 / 3)
    assert target_b(CRASH).iloc[310:345].max() == 0.0 and t.iloc[-1] == 1.0


def test_targets_do_not_look_ahead():
    for f in (target_b, target_c, target_d):
        pd.testing.assert_series_equal(f(CRASH).iloc[:330], f(CRASH.iloc[:330]))


def test_d_reserve():
    t = target_d(CRASH)
    assert t.iloc[299] == pytest.approx(0.8) and t.iloc[344] == pytest.approx(1.0)
    assert t.iloc[-1] == pytest.approx(0.8)


def test_simulate_accounting():
    p = _px([100, 110, 121, 121])
    nav, cw, n = simulate(pd.Series([1.0, 1, 0, 0], index=p.index), p, p.index[0], p.index[-1])
    assert n == 2 and nav.iloc[-1] == pytest.approx(1.21 / (1 + BUY) * (1 - SELL)) and cw.iloc[-1] == 1.0
    half, _, n = simulate(pd.Series(0.5, index=p.index), p, p.index[0], p.index[-1])
    assert n == 1 and half.iloc[-1] == pytest.approx(0.5 * 1.21 + 0.5 - 0.5 * BUY)


def test_underwater_and_dip_buys():
    nav = _px([1, 2, 1, 1, 1, 3])
    assert stats(nav)["under"] == pytest.approx((nav.index[5] - nav.index[1]).days / 365.25)
    b = dip_buys(CRASH, "2003-01-01")
    assert len(b) == 3 and all(x[5] > x[1] for x in b)      # V 型反轉：加碼價都低於站回年線價


def test_study_runs():
    r = np.random.default_rng(3)
    p = _px(5000 * np.exp(np.cumsum(r.normal(0.0002, 0.013, 5000))))
    assert len(study(p, p, p.index[250], p.index[-1])) == 6
