"""大盤優先 + 流動性門檻 + 回檔出場（整理自 Threads @its.senna_a 的公開貼文）。

⚠️ 這**不是**他的完整策略。他真正的核心是「選產業題材、拆供應鏈」，那是主觀判斷，
無法回測。這裡只取他反覆講、而且能寫成規則的三件事：

1. 流動性：標的要「交易量大、胃納量大」→ 近 20 日平均成交金額 >= 門檻
2. 大盤優先：「市場穩了，才能談價值」→ 加權指數站上 200 日均線才准進場
3. 回檔要提早處理 → 從近 60 日收盤高點回落達門檻就出場

數字（10 億 / 200 日 / 60 日 / 15%）他都沒給，是我們訂的。
他也沒給進場時機，所以用最中性的「收盤站上 60 日均線」代替。

依專案規矩預設不部署：先過 tools/macro_liquid_study.py 再說。
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..models import Action, Signal
from .base import Strategy, StrategyContext

DEFAULTS = dict(
    min_turnover=1e9,     # 近 20 日平均成交金額下限 (元)
    turnover_window=20,
    market_ma=200,        # 大盤年線
    entry_ma=60,          # 中性進場條件：站上季線
    high_window=60,       # 回檔的參考高點
    max_pullback=0.15,    # 從高點回落多少就走
)


def adjust_splits(close: pd.Series) -> pd.Series:
    """把配股/分割/減資造成的機械性跳空還原（向前調整，最新價不變）。

    台股單日漲跌幅上限 10%，收盤對收盤超過這個範圍必然不是正常交易造成的。
    不還原的話，分割當天會被當成暴跌觸發出場（HANDOFF：緯穎 6669 事故）。
    一般現金股利不動，與 TAIEX（價格指數）同基準。
    """
    ratio = close / close.shift(1)
    mech = ratio.where((ratio < 0.89) | (ratio > 1.115), 1.0).fillna(1.0)
    # 第 t 天發生的跳空，要乘到 t 之前的所有價格上
    after = mech[::-1].cumprod()[::-1].shift(-1).fillna(1.0)
    return close * after


def features(close: pd.Series, volume: pd.Series, p: dict) -> pd.DataFrame:
    """逐日條件，只用當日(含)以前的資料。策略類別與研究工具共用，避免兩套邏輯走鐘。"""
    adj = adjust_splits(close)
    turnover = (close * volume).rolling(p["turnover_window"]).mean()  # 用原始價，金額才對
    return pd.DataFrame({
        "adj": adj,
        "liquid": turnover >= p["min_turnover"],
        "above": adj > adj.rolling(p["entry_ma"]).mean(),
        "broken": adj <= adj.rolling(p["high_window"]).max() * (1 - p["max_pullback"]),
    })


def market_ok(bench: pd.Series, window: int) -> pd.Series:
    """大盤是否站上均線；均線還算不出來時一律視為不可進場。"""
    return bench >= bench.rolling(window).mean()


class MacroLiquidStrategy(Strategy):
    name = "macro_liquid"
    min_bars = 60

    def __init__(self, **params):
        super().__init__(**{**DEFAULTS, **params})

    def evaluate(self, ctx: StrategyContext) -> Signal:
        if not self._ready(ctx):
            return self._hold("資料不足")
        p = self.params
        need = max(p["entry_ma"], p["high_window"], p["turnover_window"]) + 1
        tail = ctx.prices.iloc[-need:]
        f = features(tail["close"], tail["volume"], p).iloc[-1]

        if ctx.position is not None and ctx.position.shares > 0:
            if f["broken"]:
                return self._signal(Action.SELL, 1.0,
                                    f"從近 {p['high_window']} 日高點回落達 {p['max_pullback']:.0%}",
                                    ctx.symbol)
            return self._hold("續抱")

        if ctx.benchmark is None or len(ctx.benchmark) < p["market_ma"]:
            return self._hold("沒有大盤資料，不進場")
        if not bool(market_ok(ctx.benchmark.iloc[-p["market_ma"]:], p["market_ma"]).iloc[-1]):
            return self._hold("大盤在年線之下，不進場")
        if f["liquid"] and f["above"] and not f["broken"]:
            return self._signal(Action.BUY, 1.0, "大盤站上年線、成交金額足夠、站上季線", ctx.symbol)
        return self._hold("條件不足")


def held_flags(f: pd.DataFrame, mkt: np.ndarray, *, use_exit: bool = True) -> np.ndarray:
    """逐日部位狀態機：收盤後決定的目標部位（True=持有）。"""
    enter = (f["liquid"] & f["above"] & (~f["broken"] | (not use_exit))).to_numpy() & mkt
    broken = f["broken"].to_numpy()
    out = np.zeros(len(f), dtype=bool)
    on = False
    for i in range(len(f)):
        if on:
            if use_exit and broken[i]:
                on = False
        elif enter[i]:
            on = True
        out[i] = on
    return out
