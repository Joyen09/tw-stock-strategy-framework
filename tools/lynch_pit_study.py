#!/usr/bin/env python3
"""lynch 修掉「偷看未來財報」之後還剩什麼？

逐步修正，才知道各自影響多少：舊（最新財報、未還原分割）→ 還原分割 → 時點正確財報。
判定沿用 revalidate_deployed.py 早就寫死的標準，不新增、不調整。

引擎照清單順序分配資金（5 個名額先到先得），所以另外把股池順序打亂跑幾次，
看結果有多少是順序帶來的運氣。

額度：財報每檔 4 次，約 600 次（撞額度會自動等）；日 K 每檔 1 次。用法：
    FINMIND_RATE_WAITS=20 nohup .venv/bin/python -u tools/lynch_pit_study.py > lynch_pit.log 2>&1 &
"""
from __future__ import annotations

import os
import random
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd

from src import strategies
from src.broker.base import Order, OrderSide
from src.broker.paper import PaperBroker
from src.data.adjust import adjust_ohlcv
from src.data.base import DataProvider
from src.engine.backtest import BacktestResult, Trade
from tools import revalidate_deployed as rv
from tools.macro_liquid_study import FETCH_START

SHUFFLES = 5


class LongRange(DataProvider):
    """每檔只抓一次長區間、其餘在本地切，省額度。"""

    def __init__(self, inner, end, adjust=False):
        self.inner, self.end, self.adjust, self._m = inner, end, adjust, {}

    def history(self, s, start, end):
        if s not in self._m:
            df = self.inner.history(s, FETCH_START, self.end)
            self._m[s] = adjust_ohlcv(df) if self.adjust else df
        return self._m[s].loc[start:end]

    def benchmark(self, start, end):
        b = self.inner.benchmark(FETCH_START, self.end)
        return None if b is None else b.loc[start:end]

    def fundamental_history(self, s):
        return self.inner.fundamental_history(s)

    def fundamentals(self, s):          # 「最新一期」＝今天看得到的，用來重現舊行為
        return self.inner.fundamental_history(s).asof(self.end)


class Signals:
    """lynch 的訊號只看當日的財報與季線，與持倉無關，所以能先算好、再跑資金帳。

    結果與 Backtester 逐筆相同（tests/test_pit_fundamentals.py 有對照），
    但一輪從數分鐘變成幾秒——小台 VM 才跑得完，不會卡到 14:00 的掃描。
    """

    def __init__(self, p):
        self.p, self._m = p, {}
        self.mkt = p.benchmark(FETCH_START, p.end)
        self.ma200 = self.mkt.rolling(200).mean()

    def get(self, s, pit, split):
        key = (s, pit, split)
        if key not in self._m:
            df = self.p.history(s, FETCH_START, self.p.end)
            df = df.loc["2020-01-01":rv.FULL[1]]
            c = (adjust_ohlcv(df) if split else df)["close"]
            ma = c.rolling(60).mean()
            h = self.p.fundamental_history(s)
            d = strategies.build("lynch").params
            now = h.asof(self.p.end)
            score = np.empty(len(c))
            for i, t in enumerate(c.index):
                f = h.asof(t) if pit else now
                score[i] = sum(map(bool, (    # 先轉成 Python bool，numpy 布林相加會變成 or
                    f.peg is not None and 0 < f.peg <= d["max_peg"],
                    f.eps_growth is not None and d["min_growth"] <= f.eps_growth <= d["max_growth"],
                    f.revenue_growth is not None and f.revenue_growth > 0,
                    f.debt_ratio is not None and f.debt_ratio <= d["max_debt_ratio"]))) / 4
            self._m[key] = pd.DataFrame({"c": c, "score": score, "above": c >= ma, "broke": c < ma})
        return self._m[key]


def run(sig, syms, period, pit=True, split=True, cash=1_000_000, pct=0.2, cooldown=5):
    fr = {s: sig.get(s, pit, split) for s in syms}
    days = sorted(set().union(*[set(f.index) for f in fr.values()]))
    days = pd.DatetimeIndex(days)
    # 冷卻期用「第幾個交易日」計，起點不影響相對間隔
    days = days[(days >= period[0]) & (days <= period[1])]
    mk = pd.Series([sig.mkt.asof(d) for d in days])
    m2 = pd.Series([sig.ma200.asof(d) for d in days])
    bear = (mk < m2).to_numpy()
    arr = {}
    for s, f in fr.items():
        g = f.reindex(days)
        arr[s] = (g["c"].to_numpy(), f["c"].reindex(f.index.union(days)).ffill().reindex(days).to_numpy(),
                  g["score"].to_numpy(), g["above"].eq(True).to_numpy(), g["broke"].eq(True).to_numpy())
    b = PaperBroker(cash=cash, fee_discount=0.28)
    until, trades, eq = {}, [], []
    for i, d in enumerate(days):
        for s in syms:
            c, _, score, above, broke = arr[s]
            if c[i] != c[i]:
                continue
            pos = b.account.positions.get(s)
            if pos is not None and pos.shares > 0:
                if score[i] < 0.5 or broke[i]:
                    o = b.place_order(Order(s, OrderSide.SELL, pos.shares, float(c[i])))
                    until[s] = i + cooldown
                    trades.append(Trade(d, s, "SELL", o.shares, float(c[i]), ""))
            elif score[i] >= 0.75 and above[i] and i >= until.get(s, 0) and not bear[i]:
                n = int(cash * pct * score[i] // c[i])
                if n > 0:
                    o = b.place_order(Order(s, OrderSide.BUY, n, float(c[i])))
                    if o.filled:
                        trades.append(Trade(d, s, "BUY", n, float(c[i]), ""))
        eq.append(b.equity({q.symbol: float(arr[q.symbol][1][i]) for q in b.positions()}))
    return BacktestResult(pd.Series(eq, index=days), trades, cash)


def row(tag, ret, sh, dd, n=None):
    print(f"  {ret:>9.1%}{sh:>7.2f}{dd:>9.1%}{n if n is not None else '—':>7}  {tag}", flush=True)


def res(tag, r):
    row(tag, r.total_return, r.sharpe, r.max_drawdown, len(r.trades))


def main():
    import main as cli
    cli._load_dotenv()
    from src.data.cache import DiskCachingProvider
    from src.data.finmind import FinMindProvider
    from src.data.universe import resolve

    end = pd.Timestamp.today().strftime("%Y-%m-%d")
    disk = DiskCachingProvider(FinMindProvider())
    p, adj = LongRange(disk, end), LongRange(disk, end, adjust=True)
    if p.benchmark(*rv.FULL) is None:
        print("❌ 抓不到 TAIEX，不用代理硬跑")
        return 1
    sig = Signals(p)
    for u in ("tw50", "mid100"):
        syms = resolve(u)
        for i, s in enumerate(syms, 1):
            p.history(s, *rv.FULL)
            p.fundamental_history(s)
            if i % 25 == 0:
                print(f"  載入 {u} {i}/{len(syms)}", flush=True)
        print(f"\n══ lynch × {u}，{rv.FULL[0]} ~ {rv.FULL[1]} ══\n       報酬   夏普     回撤   交易")
        b, i_, h = rv._buy_hold(p, *rv.FULL), rv._regime_only(p, *rv.FULL), \
            rv._universe_buy_hold(adj, syms, *rv.FULL)
        row("大盤買進持有", b["ret"], b["sharpe"], b["dd"])
        row("大盤+年線濾網", i_["ret"], i_["sharpe"], i_["dd"])
        row("同股池等權持有（已還原分割）", h["ret"], h["sharpe"], h["dd"])
        res("舊：最新財報、未還原分割", run(sig, syms, rv.FULL, pit=False, split=False))
        res("＋還原分割", run(sig, syms, rv.FULL, pit=False))
        full = run(sig, syms, rv.FULL)
        res("＋時點正確財報（修正後）", full)
        rets = []
        for seed in range(SHUFFLES):
            s2 = syms[:]
            random.Random(seed).shuffle(s2)
            r = run(sig, s2, rv.FULL)
            rets.append(r.total_return)
            res(f"修正後，股池順序打亂 #{seed + 1}", r)
        print(f"  → 打亂後平均 {sum(rets) / len(rets):+.1%}，同股池等權 {h['ret']:+.1%}")

        bull, bear = run(sig, syms, rv.BULL), run(sig, syms, rv.BEAR)
        rank = []
        for s in syms:
            r = run(sig, [s], rv.WF_TRAIN)
            if r.trades:
                rank.append((r.sharpe, s))
        top = [s for _, s in sorted(rank, reverse=True)[:5]]
        wf = run(sig, top, rv.WF_TEST) if top else None
        checks = rv._judge({"bull": bull, "bear": bear, "wf": wf,
                            "bull_bh": rv._buy_hold(p, *rv.BULL)})
        print(f"\n【lynch × {u}】{'✅ 通過' if all(c for _, c, _ in checks) else '❌ 未通過'}")
        for g, ok, d in checks:
            print(f"  {'✓' if ok else '✗'} {g}：{d}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
