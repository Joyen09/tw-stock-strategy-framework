"""時點正確 (point-in-time) 的基本面：回測某一天，只能看到那天之前已公布的財報。

2026-12-23 發現：FinMindProvider.fundamentals() 永遠回傳「最新一期」，而回測引擎拿它
評估過去每一天——等於 2021 年就知道 2026 年誰的 EPS 會成長。lynch 等基本面策略的
歷史回測因此全部失真。

公布時間採法定申報期限（保守；實際公布常更早），期限隔天才可用：
- 一般公司：Q1 5/15、Q2 8/14、Q3 11/14、年報 3/31
- 金融業 (28xx/58xx)：Q1 5/30、Q2 8/31、Q3 11/29、年報 3/31
- 月營收：次月 10 日
- 本益比：前一交易日（當日值盤後才有）

⚠️ 殘留限制：FinMind 給的是「現在」的財報數字，若公司事後重編，看到的是重編後的值。
"""
from __future__ import annotations

from dataclasses import replace
from typing import Optional

import pandas as pd

from ..models import Fundamentals

_DAY = pd.Timedelta(days=1)


def quarter_available(quarter_end, financial: bool = False) -> pd.Timestamp:
    """季底日 -> 可以開始使用的日期（申報期限隔天）。"""
    q = pd.Timestamp(quarter_end)
    m, d = {3: (5, 30), 6: (8, 31), 9: (11, 29), 12: (3, 31)}[q.month] if financial else \
           {3: (5, 15), 6: (8, 14), 9: (11, 14), 12: (3, 31)}[q.month]
    return pd.Timestamp(q.year + (q.month == 12), m, d) + _DAY


def revenue_available(year: int, month: int) -> pd.Timestamp:
    """營收月份 -> 可以開始使用的日期（次月 10 日的隔天）。"""
    return pd.Timestamp(int(year), int(month), 1) + pd.DateOffset(months=1, days=10)


def _last(s: Optional[pd.Series], n: int):
    """已公布的部分（index 為可用日）。"""
    return None if s is None else s.iloc[:n]


class FundamentalHistory:
    """一檔股票的財報歷史。series 的 index 一律是「可以開始使用的日期」。

    pe 的 index 則是資料日期本身（使用時取嚴格早於當日的最後一筆）。
    """

    def __init__(self, symbol: str, *, pe=None, eps=None, assets=None, liab=None, revenue=None):
        self.symbol = symbol
        self.s = {k: (v.dropna().sort_index() if v is not None else None)
                  for k, v in dict(eps=eps, assets=assets, liab=liab, revenue=revenue).items()}
        self.pe = pe.dropna().sort_index() if pe is not None else None
        self._memo: dict = {}

    def asof(self, date) -> Fundamentals:
        ts = pd.Timestamp(date)
        n = tuple(0 if s is None else int(s.index.searchsorted(ts, side="right"))
                  for s in self.s.values())
        if n not in self._memo:
            self._memo[n] = self._build(dict(zip(self.s, n)))
        pe = None
        if self.pe is not None:
            i = int(self.pe.index.searchsorted(ts, side="left"))   # 嚴格早於當日
            if i > 0 and self.pe.iloc[i - 1] != 0:
                pe = float(self.pe.iloc[i - 1])
        return replace(self._memo[n], pe=pe)

    def _build(self, n: dict) -> Fundamentals:
        """公式與 FinMindProvider.fundamentals() 相同，差別只在看得到幾筆。"""
        f = Fundamentals(symbol=self.symbol)
        eps = _last(self.s["eps"], n["eps"])
        if eps is not None and len(eps):
            f.eps = round(float(eps.iloc[-1]), 2)
            if len(eps) >= 5 and eps.iloc[-5] != 0:
                f.eps_growth = round((eps.iloc[-1] - eps.iloc[-5]) / abs(eps.iloc[-5]) * 100, 2)
        a, l_ = _last(self.s["assets"], n["assets"]), _last(self.s["liab"], n["liab"])
        if a is not None and l_ is not None and len(a) and len(l_) and a.iloc[-1]:
            f.debt_ratio = round(float(l_.iloc[-1]) / float(a.iloc[-1]) * 100, 2)
        r = _last(self.s["revenue"], n["revenue"])
        if r is not None and len(r) >= 13 and r.iloc[-13]:
            f.revenue_growth = round((r.iloc[-1] - r.iloc[-13]) / abs(r.iloc[-13]) * 100, 2)
        return f
