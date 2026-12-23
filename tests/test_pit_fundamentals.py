"""回測只能看到當時已公布的財報；分割不可被當成暴跌。"""
import numpy as np
import pandas as pd
import pytest

from src.data.pit import FundamentalHistory, quarter_available, revenue_available
from src.engine.backtest import Backtester
from src.models import Fundamentals
from src.strategies import build

IDX = pd.bdate_range("2020-01-01", "2023-12-29")


def test_filing_deadlines():
    assert quarter_available("2023-03-31") == pd.Timestamp("2023-05-16")
    assert quarter_available("2023-12-31") == pd.Timestamp("2024-04-01")
    assert quarter_available("2023-06-30", financial=True) == pd.Timestamp("2023-09-01")
    assert revenue_available(2023, 12) == pd.Timestamp("2024-01-11")


def _hist():
    q = pd.date_range("2020-03-31", periods=14, freq="QE")
    av = pd.DatetimeIndex([quarter_available(d) for d in q])
    eps = pd.Series([1.0] * 9 + [1.3] * 5, index=av)      # 2022Q2 起成長 30%
    m = pd.period_range("2020-01", "2023-12", freq="M")
    rev = pd.Series(np.linspace(100, 200, len(m)),
                    index=pd.DatetimeIndex([revenue_available(p.year, p.month) for p in m]))
    pe = pd.Series(np.arange(len(IDX)) / 100 + 10, index=IDX)
    return FundamentalHistory("x", pe=pe, eps=eps, assets=pd.Series(100.0, index=av),
                              liab=pd.Series(40.0, index=av), revenue=rev)


def test_asof_sees_only_published():
    h = _hist()
    assert h.asof("2022-08-14").eps_growth == 0.0          # Q2 還沒過申報期限
    assert h.asof("2022-08-15").eps_growth == pytest.approx(30.0)
    assert h.asof("2020-06-01").eps_growth is None          # 不足五季
    assert h.asof(IDX[5]).pe == pytest.approx(10.04)        # 只看得到前一天的本益比
    assert h.asof("2022-08-15").debt_ratio == 40.0


class Fake:
    def __init__(self, hist, split=False):
        c = pd.Series(np.linspace(100, 220, len(IDX)), index=IDX)
        if split:
            c[IDX >= "2023-03-01"] /= 4
        self.df = pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": 1e6})
        self.hist = hist

    def history(self, s, a, b):
        return self.df.loc[a:b]

    def benchmark(self, a, b):
        return None

    def fundamental_history(self, s):
        return self.hist

    def fundamentals(self, s):
        return Fundamentals("x", pe=12, eps_growth=30.0, revenue_growth=10.0, debt_ratio=40.0)


def _first_buy(**kw):
    r = Backtester(Fake(_hist()), **kw).run(build("lynch"), ["x"], "2021-07-01", "2023-12-29")
    return r, next(t.date for t in r.trades if t.side == "BUY")


def test_engine_does_not_trade_on_unpublished_earnings():
    r, d = _first_buy()
    assert not r.fundamentals_lookahead and d == pd.Timestamp("2022-08-15")
    r, d = _first_buy(pit_fundamentals=False)              # 舊行為：第一天就「知道」會成長
    assert r.fundamentals_lookahead and d == pd.Timestamp("2021-07-01")


def test_split_does_not_trigger_exit_or_fake_loss():
    kw = dict(symbols=["x"], start="2021-07-01", end="2023-12-29")
    ok = Backtester(Fake(None, split=True)).run(build("lynch"), **kw)
    old = Backtester(Fake(None, split=True), split_adjust=False).run(build("lynch"), **kw)
    assert not [t for t in ok.trades if t.side == "SELL"] and ok.total_return > 0
    assert [t for t in old.trades if t.side == "SELL"] and old.total_return < 0


class Many:
    """10 檔隨機股，其中幾檔有分割，財報時間點各自不同。"""

    def history(self, s, a, b):
        idx = pd.bdate_range("2019-06-03", "2025-12-31")
        r = np.random.default_rng(int(s))
        c = pd.Series(100 * np.exp(np.cumsum(r.normal(0.0004, 0.018, len(idx)))), index=idx)
        if int(s) % 3 == 0:
            c[idx >= "2023-03-01"] /= 4
        return pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": 1e6}).loc[a:b]

    def benchmark(self, a, b):
        idx = pd.bdate_range("2019-06-03", "2025-12-31")
        r = np.random.default_rng(99)
        return pd.Series(8000 * np.exp(np.cumsum(r.normal(0.0003, 0.01, len(idx)))), index=idx).loc[a:b]

    def fundamental_history(self, s):
        r = np.random.default_rng(1000 + int(s))
        av = pd.DatetimeIndex([quarter_available(d) for d in pd.date_range("2019-03-31", periods=27, freq="QE")])
        m = pd.DatetimeIndex([revenue_available(p.year, p.month)
                              for p in pd.period_range("2019-01", "2025-11", freq="M")])
        idx = pd.bdate_range("2019-06-03", "2025-12-31")
        return FundamentalHistory(s, pe=pd.Series(r.uniform(8, 30, len(idx)), index=idx),
                                  eps=pd.Series(r.uniform(1, 1.6, 27), index=av),
                                  assets=pd.Series(100.0, index=av), liab=pd.Series(40.0, index=av),
                                  revenue=pd.Series(r.uniform(90, 130, len(m)), index=m))


@pytest.mark.parametrize("pit,split", [(True, True), (False, False)])
def test_fast_lynch_equals_engine(pit, split):
    from tools.lynch_pit_study import LongRange, Signals, run
    p = LongRange(Many(), "2025-12-31")
    syms, period = [str(i) for i in range(10)], ("2021-07-01", "2022-12-30")
    a = run(Signals(p), syms, period, pit=pit, split=split)
    b = Backtester(p, regime_filter=True, pit_fundamentals=pit, split_adjust=split
                   ).run(build("lynch"), syms, *period)
    key = lambda r: [(t.date, t.symbol, t.side) for t in r.trades]
    assert len(b.trades) > 20 and key(a) == key(b)
    assert a.total_return == pytest.approx(b.total_return, abs=2e-4)   # 還原基準日不同造成的零股差
