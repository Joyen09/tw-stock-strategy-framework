"""大盤優先+流動性+回檔出場：規則、還原、無前視、與回測引擎一致。"""
import numpy as np
import pandas as pd
import pytest

from src.engine.backtest import Backtester
from src.models import Action, Position
from src.strategies import build
from src.strategies.base import StrategyContext
from src.strategies.macro_liquid import DEFAULTS, adjust_splits, features
from tools.macro_liquid_study import Panel, index_ma, slot_returns, stats, windows

IDX = pd.bdate_range("2013-10-01", "2017-12-29")


def _df(close, vol=1e8):
    c = pd.Series(np.asarray(close, float), index=IDX[:len(close)])
    return pd.DataFrame({"open": c, "high": c, "low": c, "close": c, "volume": vol})


class Fake:
    def __init__(self, data, bench):
        self.data, self.b = data, bench

    def history(self, s, start, end):
        return self.data[s].loc[start:end]

    def benchmark(self, start, end):
        return self.b.loc[start:end]


def _world(seed=0, n=4):
    rng = np.random.default_rng(seed)
    k = len(IDX)
    data = {str(i): _df(100 * np.exp(np.cumsum(rng.normal(0.0004, 0.018, k)).clip(-3, 3)))
            for i in range(n)}
    bench = pd.Series(8000 * np.exp(np.cumsum(rng.normal(0.0002, 0.009, k))), index=IDX)
    return Fake(data, bench), bench


def _ctx(prices, bench, held=False):
    pos = Position("x", 10, 100.0) if held else None
    return StrategyContext("x", prices, benchmark=bench, position=pos)


UP = np.linspace(100, 160, 300)
BULL = pd.Series(np.linspace(8000, 9000, 300), index=IDX[:300])


def test_entry_needs_all_conditions():
    s = build("macro_liquid")
    assert s.evaluate(_ctx(_df(UP), BULL)).action == Action.BUY
    assert s.evaluate(_ctx(_df(UP, vol=1e5), BULL)).action == Action.HOLD       # 量不夠
    assert s.evaluate(_ctx(_df(UP), BULL[::-1].set_axis(BULL.index))).action == Action.HOLD  # 大盤空頭
    assert s.evaluate(_ctx(_df(UP), None)).action == Action.HOLD                # 沒大盤資料


def test_exit_on_pullback_even_in_bear_market():
    c = np.concatenate([UP, 160 * np.array([0.95, 0.90, 0.86])])
    s = build("macro_liquid")
    assert s.evaluate(_ctx(_df(c), None, held=True)).action == Action.HOLD
    c = np.append(c, 160 * 0.84)
    assert s.evaluate(_ctx(_df(c), None, held=True)).action == Action.SELL


def test_split_is_not_a_crash():
    c = UP.copy()
    c[250:] /= 3
    adj = adjust_splits(_df(c)["close"])
    assert adj.iloc[-1] == pytest.approx(c[-1])
    # 分割當天的漲跌無從分辨，一律視為 0，其餘報酬不變
    assert adj.pct_change().abs().max() < 0.01
    # 剛分割完，持有者不該被洗出去
    s = build("macro_liquid")
    assert s.evaluate(_ctx(_df(c[:252]), None, held=True)).action == Action.HOLD


def test_limit_moves_are_kept():
    c = _df([100, 90, 99, 108.9])["close"]
    pd.testing.assert_series_equal(adjust_splits(c), c)


def test_features_do_not_look_ahead():
    w, _ = _world()
    df = w.data["0"]
    full = features(df["close"], df["volume"], DEFAULTS)
    cut = features(df["close"][:700], df["volume"][:700], DEFAULTS)
    cols = ["liquid", "above", "broken"]
    pd.testing.assert_frame_equal(full[cols][:700], cut[cols])


def test_slot_costs_and_lag():
    r, pos = slot_returns(np.array([0.1, 0.1, 0.1, 0.1]), np.array([1, 1, 0, 0], bool), 0.01, 0.02, 1)
    assert pos.tolist() == [False, True, True, False]
    assert r == pytest.approx([0, 1.1 * 0.99 - 1, 0.1, -0.02])


def test_hold_equals_plain_equal_weight():
    w, b = _world()
    p = Panel(w, list(w.data), b, "2017-12-29")
    r, water, n = p.run("2015-01-01", "2017-12-29", hold=True, fee_discount=0.0)
    want = np.mean([d["close"].iloc[-1] / d["close"].loc[:"2014-12-31"].iloc[-1]
                    for d in w.data.values()]) - 1
    assert stats(r)["ret"] == pytest.approx(want)
    assert water == pytest.approx(1.0) and n == len(w.data)


def test_matches_backtest_engine_single_stock():
    """獨立份額的研究算法，要跟專案原本的逐日引擎得到同樣的進出與報酬。"""
    start, end, total = "2015-01-01", "2017-12-29", 0
    for seed in range(5):
        w, b = _world(seed, 1)
        bt = Backtester(w, initial_cash=1e9, position_pct=0.99, cooldown_days=0,
                        compound=True, warmup=250).run(build("macro_liquid"), ["0"], start, end)
        r, _, entries = Panel(w, ["0"], b, end).run(start, end)
        buys = sum(t.side == "BUY" for t in bt.trades)
        total += buys
        assert abs(buys - entries) <= 1                        # 期初/期末邊界差一筆
        assert stats(r)["ret"] == pytest.approx(bt.total_return, abs=0.03)
    assert total >= 8                                          # 沒交易就等於沒測到


def test_index_ma_and_windows():
    _, b = _world()
    assert len(index_ma(b, "2015-01-01", "2017-12-29")) == len(b.loc["2015-01-01":"2017-12-29"])
    assert windows("2015-01-01", "2025-12-31")[0] == ("2015-01-01", "2017-12-31")
    assert len(windows("2015-01-01", "2025-12-31")) == 9
