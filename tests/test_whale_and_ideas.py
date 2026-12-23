import random

import numpy as np
import pandas as pd
import pytest

from tools import new_ideas_study as ni
from tools.crypto import whale_follow as wf


def book(**k):
    return {"group": "whale", "cash": 1000.0, "pos": {}, "last": {}, "pending": None, "dead": False, "trades": 0, **k}


def test_end_date():
    assert pd.Timestamp(wf.END, unit="s") == pd.Timestamp("2027-02-17")


def test_targets_cap_leverage_and_sign():
    t = wf.targets(100, {"BTC": 400, "ETH": -200})
    assert t["BTC"] == pytest.approx(2) and t["ETH"] == pytest.approx(-1)
    assert wf.targets(0, {"BTC": 1}) == {} and wf.targets(100, {}) == {}


def test_follow_is_delayed_and_costed():
    b = book()
    wf.step(b, {"BTC": 100.0}, {}, 0)
    assert not b["pos"]                                    # 還沒看過任何目標
    b["pending"] = {"BTC": 1.0}
    wf.step(b, {"BTC": 110.0}, {}, 0)                      # 用後來的價格成交
    assert b["pos"]["BTC"] == pytest.approx(1000 / 110)
    assert wf.equity(b, {"BTC": 110.0}) == pytest.approx(1000 - 1000 * wf.COST)
    b["pending"] = {}
    wf.step(b, {"BTC": 121.0}, {}, 0)
    assert not b["pos"] and b["cash"] == pytest.approx(1100 - 1000 * wf.COST - 1100 * wf.COST)


def test_short_profit_funding_and_blowup():
    b = book(pending={"BTC": -1.0})
    wf.step(b, {"BTC": 100.0}, {}, 0)
    b["pending"] = None
    wf.step(b, {"BTC": 90.0}, {"BTC": 0.001}, 2)           # 空方：跌價賺、正費率收錢
    assert wf.equity(b, {"BTC": 90.0}) == pytest.approx(1000 + 100 + 900 * 0.002 - 1000 * wf.COST)
    b = book(pending={"BTC": 3.0})
    wf.step(b, {"BTC": 100.0}, {}, 0)
    wf.step(b, {"BTC": 60.0}, {}, 0)
    assert b["dead"] and b["cash"] == 0.0


def test_missing_price_keeps_last():
    b = book(pending={"X": 1.0})
    wf.step(b, {"X": 10.0}, {}, 0)
    wf.step(b, {}, {}, 1)
    assert wf.equity(b, {}) == pytest.approx(1000, abs=2)


def test_choose_disjoint_and_filtered():
    row = lambda i, acct, m, a, v: {"ethAddress": f"0x{i}", "accountValue": str(acct), "windowPerformances": [
        ["month", {"pnl": str(m), "vlm": str(v)}], ["allTime", {"pnl": str(a), "vlm": "0"}]]}
    rows = [row(i, 2e6, 1 if i % 2 else -1, i, 1e7) for i in range(100)] + [row(999, 2e6, 9, 1e9, 1e12), row(998, 10, 9, 1e9, 10)]
    pool = wf.eligible(rows)
    assert len(pool) == 100                                # 高頻與小帳戶被擋
    w, c = wf.choose(pool, lambda a: a != "0x99", random.Random(1))
    assert len(w) == len(c) == 20 and not set(w) & set(c) and "0x99" not in w and w[0] == "0x97"


def test_trend_no_lookahead():
    px = pd.Series(np.exp(np.cumsum(np.random.default_rng(0).normal(0, .03, 400))), index=pd.date_range("2020", periods=400))
    q = px.copy()
    q.iloc[300:] *= 5
    pd.testing.assert_series_equal(ni.trend_ret(px, 28).iloc[:300], ni.trend_ret(q, 28).iloc[:300])


def test_carry_and_turn_of_month():
    f = pd.DataFrame({"BTC": 0.0001 / 8, "ETH": 0.0001 / 8}, index=pd.date_range("2024-01-01", periods=24 * 500, freq="h"))
    assert all(ok for _, ok, _ in ni.carry(f))             # 每 8 小時 0.01% ≈ 年化 8.2%
    idx = pd.bdate_range("2010-01-01", "2020-06-15")
    m = idx.to_period("M")
    rk = pd.Series(1, index=idx).groupby(m).cumsum()
    noise = np.random.default_rng(2).normal(0, .001, len(idx))
    tr = pd.Series((1 + np.where(rk <= 3, .005, 0) + noise).cumprod(), index=idx)
    assert all(ok for _, ok, _ in ni.turn_of_month(tr))
    flat = pd.Series((1 + noise).cumprod(), index=idx)
    assert not ni.turn_of_month(flat)[0][1]
