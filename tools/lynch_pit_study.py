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

import pandas as pd

from src import strategies
from src.data.adjust import adjust_ohlcv
from src.data.base import DataProvider
from src.engine.backtest import Backtester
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


def run(p, syms, period, pit=True, split=True):
    return Backtester(p, initial_cash=1_000_000, fee_discount=0.28, cooldown_days=5,
                      regime_filter=True, pit_fundamentals=pit, split_adjust=split,
                      ).run(strategies.build("lynch"), syms, *period)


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
        res("舊：最新財報、未還原分割", run(p, syms, rv.FULL, pit=False, split=False))
        res("＋還原分割", run(p, syms, rv.FULL, pit=False))
        full = run(p, syms, rv.FULL)
        res("＋時點正確財報（修正後）", full)
        rets = []
        for seed in range(SHUFFLES):
            s2 = syms[:]
            random.Random(seed).shuffle(s2)
            r = run(p, s2, rv.FULL)
            rets.append(r.total_return)
            res(f"修正後，股池順序打亂 #{seed + 1}", r)
        print(f"  → 打亂後平均 {sum(rets) / len(rets):+.1%}，同股池等權 {h['ret']:+.1%}")

        bull, bear = run(p, syms, rv.BULL), run(p, syms, rv.BEAR)
        rank = []
        for s in syms:
            r = run(p, [s], rv.WF_TRAIN)
            if r.trades:
                rank.append((r.sharpe, s))
        top = [s for _, s in sorted(rank, reverse=True)[:5]]
        wf = run(p, top, rv.WF_TEST) if top else None
        checks = rv._judge({"bull": bull, "bear": bear, "wf": wf,
                            "bull_bh": rv._buy_hold(p, *rv.BULL)})
        print(f"\n【lynch × {u}】{'✅ 通過' if all(c for _, c, _ in checks) else '❌ 未通過'}")
        for g, ok, d in checks:
            print(f"  {'✓' if ok else '✗'} {g}：{d}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
