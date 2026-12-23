import numpy as np
import pandas as pd
import pytest

from tools.dca_boost_study import FEE, irr, run, schedule, value

IDX = pd.bdate_range("2003-01-01", "2010-12-31")


def _px():
    x = np.concatenate([np.linspace(100, 200, 1000), np.linspace(199, 100, 300), np.linspace(101, 300, len(IDX) - 1300)])
    return pd.Series(x, index=IDX)


def test_one_buy_per_month_and_boost_uses_yesterday():
    px = _px()
    a, b = schedule(px, "2003-01-01")
    assert len(a) == 96 and (a == 2000).all() and set(b) == {2000.0, 12000.0}
    d = b.index[b > a][0]
    q = px.copy()
    q[d] = 1e6                                         # 當天價格不影響當天是否加碼
    assert schedule(q, "2003-01-01")[1][d] == 12000


def test_value_and_irr():
    tr = pd.Series(1.1 ** ((IDX - IDX[0]).days / 365.25), index=IDX)
    cf = pd.Series(1000.0, index=IDX[::250][:-1])
    assert irr(cf, IDX[-1], value(cf, tr) / (1 - FEE)) == pytest.approx(0.10, abs=1e-6)


def test_same_total_and_v_shape_favours_boost():
    px = _px()
    r, m = run(px, px, "2003-01-01")
    assert r["乙"]["put"] == pytest.approx(r["丙"]["put"]) and len(m) > 0 and r["乙"]["put"] > r["甲"]["put"]
