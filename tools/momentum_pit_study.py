#!/usr/bin/env python3
"""動能輪動，用「當時」的股票清單重測，排除事後挑股票的偏誤。

上一輪（blave_examples_study.py）用作者事後挑的 300 檔：年化贏同清單 8.7%，t 差一點點到 2。
這次清單每週重選，只用當時看得到的資料，已下市的也算：
  候選    上市＋上櫃所有 4 碼股票，加上 2015 年後下市的
  清單    每次換股時，過去 60 日平均成交金額最大的 300 檔；上市滿 121 個交易日、近 5 日有成交
  規則    與上一輪相同：過去 120 日漲幅前 30 名等權，每週第一個交易日收盤算、隔天開盤換
成本、漲跌停、還原分割都沿用 blave_examples_study.py。不含股息（三者都一樣）。

# 標準（PRE-REGISTERED，2026-12-25 抓資料前寫死）。期間 2015-01 起
1. 年化贏過「當時清單等權持有」，且每月超額 t >= 2。對照組不收交易成本，免得它換清單的成本幫策略加分
2. 夏普 >= 對照組，也 >= 大盤
3. 前後兩半期間都贏對照組
4. 9 組鄰近參數（同上一輪）至少 6 組贏對照組
5. 用單邊 0.5% 的保守成本，夏普仍 >= 大盤（上一輪這裡輸了）
資料：抓不到的檔數超過 5% 就不判定。

額度：FinMind 每小時 600 次，和紙上交易機器人共用。每次間隔 6.1 秒，12:55~15:40 完全不抓。
"""
from __future__ import annotations

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd

from src.data.adjust import adjust_ohlcv
from tools.blave_examples_study import FETCH, MGRID, START, perf, simulate, tstat

END = "2026-12-25"
TOP, MIN_AGE = 300, 121
QUIET = ("12:55", "15:40")


def quiet(now):
    return QUIET[0] <= now.strftime("%H:%M") < QUIET[1]


def eligible(c, amt, top=TOP, min_age=MIN_AGE):
    """每一天的清單，只用當天（含）以前的資料。"""
    a = amt.fillna(0.0).rolling(60, min_periods=60).mean()
    ok = (c.notna().cumsum() >= min_age) & (c.notna().rolling(5, min_periods=1).sum() > 0)
    return ok & (a.where(ok).rank(axis=1, ascending=False, method="first") <= top)


def momentum(c, el, win=120, n=30):
    m = c.ffill(limit=5).pct_change(win, fill_method=None).where(el)
    return ((m.rank(axis=1, ascending=False, method="first") <= n) & m.notna()).astype(float) / n


def equal(el):
    k = el.astype(float)
    return k.div(k.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)


def study(o, c, amt, bench, start=START):
    el = eligible(c, amt)
    used = el.columns[el.loc[start:].any()]              # 從沒進過清單的不用再算
    o, c, el = o[used], c[used], el[used]
    last = c.apply(pd.Series.last_valid_index)
    gone = int((last < c.index[-1] - pd.Timedelta(days=30)).sum())
    print(f"\n曾進過清單 {len(used)} 檔，其中 {gone} 檔後來沒在交易了；平均每天 {el.loc[start:].sum(axis=1).mean():.0f} 檔")
    w = momentum(c, el)
    nav, turn = simulate(o, c, w, start)
    dear, _ = simulate(o, c, w, start, 0.005, 0.005)
    base, _ = simulate(o, c, equal(el), start, 0.0, 0.0)
    b = bench.reindex(nav.index).ffill().bfill()
    A, D, B, C = perf(nav), perf(dear), perf(base), perf(b)
    print("     年化    夏普    回撤")
    for x, k in ((A, f"動能（一年換手 {turn:.1f} 次）"), (D, "動能，單邊 0.5% 成本"), (B, "當時清單等權（不收成本）"), (C, "大盤")):
        print(f"  {x[0]:>+7.1%} {x[1]:>6.2f} {x[2]:>7.1%}  {k}")

    def yearly(n):
        g = n.groupby(n.index.year).last()
        return g.pct_change().fillna(g.iloc[0] / n.iloc[0] - 1)
    print("  每年 動能/等權/大盤：" + "  ".join(f"{y % 100}:{p:+.0%}/{q:+.0%}/{r:+.0%}" for y, p, q, r in
                                      zip(yearly(nav).index, yearly(nav), yearly(base), yearly(b))), flush=True)
    ex = [A[0] - B[0]]
    for g in MGRID[1:]:
        ex.append(perf(simulate(o, c, momentum(c, el, *g), start)[0])[0] - B[0])
    print("  鄰近參數年化超額：" + "  ".join(f"{g}:{e:+.1%}" for g, e in zip(MGRID, ex)))
    h = len(nav) // 2
    h1, h2 = (perf(nav.iloc[s])[0] - perf(base.iloc[s])[0] for s in (slice(None, h), slice(h, None)))
    t, win = tstat(nav, base), sum(e > 0 for e in ex)
    ck = [("1 贏當時清單且顯著", A[0] > B[0] and t >= 2, f"年化 {A[0] - B[0]:+.1%}，t={t:.3f}"),
          ("2 夏普不輸對照與大盤", A[1] >= max(B[1], C[1]), f"{A[1]:.2f} vs {B[1]:.2f} / {C[1]:.2f}"),
          ("3 前後半都贏", h1 > 0 and h2 > 0, f"{h1:+.1%} / {h2:+.1%}"),
          ("4 參數不敏感", win >= 6, f"9 組有 {win} 組贏"),
          ("5 保守成本夏普不輸大盤", D[1] >= C[1], f"{D[1]:.2f} vs {C[1]:.2f}")]
    print("判定（標準事前寫死）")
    for g, k, d in ck:
        print(f"  {'✓' if k else '✗'} {g}：{d}")
    print("  🟢 全過" if all(k for _, k, _ in ck) else "  🔴 沒有全過，不採用", flush=True)
    return ck


def candidates(info, delist):
    code = "[1-9][0-9]{3}"
    a = info[info["type"].isin(["twse", "tpex"]) & info["stock_id"].astype(str).str.fullmatch(code)]["stock_id"]
    d = delist[(delist["date"].astype(str) >= START) & delist["stock_id"].astype(str).str.fullmatch(code)]["stock_id"]
    return sorted(set(a.astype(str)) | set(d.astype(str)))


def main():
    import main as cli
    cli._load_dotenv()
    from src.data.cache import DiskCachingProvider
    from src.data.finmind import FinMindProvider
    fm = FinMindProvider()
    p = DiskCachingProvider(fm, history_ttl=3 * 86400)
    bench = p.benchmark(FETCH, END)
    if bench is None or len(bench) < 1000:
        print("❌ 抓不到大盤，不硬跑")
        return 1
    bench = bench[bench > 0]
    ids = candidates(fm.api.taiwan_stock_info(), fm.api.taiwan_stock_delisting())
    print(f"候選 {len(ids)} 檔", flush=True)
    O, C, A, keep, failed, empty = [], [], [], [], [], []
    for k, s in enumerate(ids):
        cached = p._path(f"h_{s}_{FETCH}_{END}".replace("-", "")).exists()
        while not cached and quiet(pd.Timestamp.now(tz="Asia/Taipei")):
            time.sleep(60)
        t0 = time.time()
        try:
            df = p.history(s, FETCH, END)
        except Exception as e:                           # noqa: BLE001 失敗的列出來，超過 5% 不判定
            failed.append(s)
            print(f"  ⚠️ {s} {type(e).__name__}", flush=True)
            continue
        finally:
            p._mem_h.clear()                             # VM 只有 1GB，不留在記憶體
        if not cached:
            time.sleep(max(0.0, 6.1 - (time.time() - t0)))
        if k % 100 == 99:
            print(f"  {k + 1}/{len(ids)}  {pd.Timestamp.now(tz='Asia/Taipei'):%H:%M}", flush=True)
        df = df[(df["close"] > 0) & (df["open"] > 0)]
        if len(df) < MIN_AGE:
            empty.append(s)
            continue
        d, f = adjust_ohlcv(df), lambda x: x.reindex(bench.index).to_numpy("float32")
        O.append(f(d["open"])), C.append(f(d["close"])), A.append(f(df["close"] * df["volume"])), keep.append(s)
    print(f"可用 {len(keep)} 檔；沒資料或太短 {len(empty)} 檔；抓取失敗 {len(failed)} 檔", flush=True)
    if len(failed) > len(ids) * 0.05:
        print("❌ 失敗太多，不判定")
        return 1
    A = np.column_stack(A)
    # 先粗篩：成交金額從沒進過前 400 的不可能進清單，省記憶體
    r = pd.DataFrame(np.nan_to_num(A)).rolling(60, min_periods=60).mean().rank(axis=1, ascending=False, method="first").min()
    hot = np.flatnonzero((r <= 400).to_numpy())
    mk = lambda x: pd.DataFrame(np.column_stack([x[i] for i in hot]), index=bench.index, columns=[keep[i] for i in hot])
    o, c = mk(O), mk(C)
    a = pd.DataFrame(A[:, hot], index=bench.index, columns=c.columns)
    del O, C, A
    study(o, c, a, bench)
    return 0


if __name__ == "__main__":
    sys.exit(main())
