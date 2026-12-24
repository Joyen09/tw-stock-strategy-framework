#!/usr/bin/env python3
"""blave-agent 附的兩個台股投組範例，用我們自己的規矩重測。

來源 github.com/Blave-TW/blave-agent（Apache-2.0）examples/，2026-12-24 版，規則與股票清單照抄：
  外資 z   100 檔，外資近 40 日累計買賣超對自己過去 252 日做 z-score，z>0 的按 z 大小配權重
  動能     約 300 檔，過去 120 日漲幅前 30 名等權
  兩者都每週第一個交易日收盤算、隔天開盤換股

成本：手續費 0.1425%x0.28、賣出稅 0.3%、買賣各滑價 0.1%（原範例用單邊 0.5%，更保守，另外列出）。
開盤就漲停買不到、開盤就跌停賣不掉。股價只還原分割、不含股息；策略、對照組、大盤都一樣。

# 標準（PRE-REGISTERED，2026-12-25 看到資料前寫死）。期間 2015-01 起，兩個策略分開判
1. 年化贏過「同一份清單每週等權持有」，且每月超額報酬 t >= 2
2. 夏普 >= 同清單等權，也 >= 大盤
3. 前後兩半期間都贏同清單等權
4. 9 組鄰近參數至少 6 組贏同清單等權

偏誤：清單是作者事後挑的，含後來的大贏家 → 絕對報酬一定偏高，所以只看「贏同清單多少」。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd

from src.broker import fees
from src.data.adjust import adjust_ohlcv

START, FETCH = "2015-01-01", "2013-06-01"
SLIP = 0.001
BUY = fees.BROKER_FEE_RATE * 0.28 + SLIP
SELL = fees.BROKER_FEE_RATE * 0.28 + fees.TAX_RATE + SLIP

FOREIGN100 = """
2330 2303 2454 3711 2337 2408 2379 3034 3008 2344 2317 2308 2382 2357 4938 2356 2376 2474 2345 2353
2409 3481 3037 3044 2395 2498 2049 4536 6669 3673 2881 2882 2886 2891 2884 5876 2880 2885 2887 2888
2892 2823 5880 2834 2838 2820 5871 2801 2812 2855 1301 1303 1326 6505 1402 1704 1710 2104 1802 1714
2002 9910 1605 1504 2006 2014 1519 2034 2027 1603 1216 2912 1101 1102 9904 1207 1210 2727 1231 9921
2412 4904 3045 4406 9940 6176 1590 2313 9914 3533 2603 2609 2610 2618 2615 2630 2207 2201 4713 2385
""".split()
MOM300 = """
2330 2303 2454 3711 2379 2344 2337 2408 3008 5347 3034 2358 3533 6488 2449 6415 3690 3596 6531 3088
4966 6770 3714 2361 2363 2399 6719 2404 3706 5483 3529 3443 3081 4967 6489 2385 2347 2436 2443 6669
2317 2382 2357 2308 2353 2354 2356 2312 2351 2376 4938 6239 2395 2390 2397 2387 2393 2329 2392 3006
2388 2377 2360 2313 2339 2345 2368 2371 2375 2380 2381 2301 2384 2386 2389 2394 2396 2398 2400 3037
6414 3017 3026 3060 3680 3491 6116 2456 2462 2466 5434 3490 6456 3498 6515 6550 6657 6679 6741 4953
4960 6184 6271 3482 3014 3022 6789 4977 2881 2882 2883 2884 2885 2886 2887 2888 2889 2890 2891 2892
5880 2823 2832 5876 5820 5888 2809 6005 2801 2812 2816 2820 2834 2836 2838 2845 2847 2849 1301 1303
1326 6505 1402 1477 1504 1710 1308 1309 2107 1702 1707 2108 2102 1101 1102 1103 1104 1108 2002 2006
2007 2008 2009 9921 2014 2015 2023 2024 2027 2029 2038 2039 1513 1526 1590 1608 1609 1614 2412 4904
3045 6177 5007 4999 2603 2609 2615 2617 2618 2610 5608 2614 2616 2606 2605 2613 2912 2915 2903 9945
2723 2727 2748 2207 6279 2104 2105 9910 9914 1216 1215 1203 1210 1213 1218 1225 1229 1232 1234 1201
1202 1205 1207 2501 2504 2505 2511 2515 2520 5522 2524 2527 2528 5538 5534 2530 2542 2201 2204 2209
2103 4174 4746 4719 4762 6552 4162 4168 1722 4725 4755 4743 4728 4739 6547 4126 2049 1538 2059 2316
2332 2340 2355 3016 3024 3189 4536 4958 1560 1537 2701 2702 2704 2706 2707 2712 2409 3481 2498 2474
2475 2478 3373 3374 3576 5243 6510 8101 8103 6230 6235 6277 6285 8086 3703 2352 8046 3231 9917 2367
""".split()


def foreign_weights(foreign, accum=40, win=252):
    a = foreign.fillna(0.0).rolling(accum, min_periods=1).sum()
    r = a.rolling(win, min_periods=win // 2)
    z = ((a - r.mean()) / r.std().replace(0, np.nan)).clip(lower=0).fillna(0.0)
    t = z.sum(axis=1)
    return z.div(t.where(t > 0), axis=0).fillna(0.0)


def momentum_weights(close, win=120, top=30):
    m = close.ffill(limit=5).pct_change(win, fill_method=None)
    return ((m.rank(axis=1, ascending=False, method="first") <= top) & m.notna()).astype(float) / top


def equal_weights(close):
    k = close.ffill(limit=5).notna().astype(float)
    return k.div(k.sum(axis=1).replace(0, np.nan), axis=0).fillna(0.0)


def week_first(ix):
    p = pd.Series(ix.to_period("W"), index=ix)
    return (p != p.shift(1)).to_numpy()


def simulate(o, c, w, start=START, buy=BUY, sell=SELL):
    """w 在每週第一個交易日收盤決定，隔天開盤成交。回傳 (每日淨值, 年換手率)。"""
    reb, days = week_first(c.index), c.index
    C = c.ffill().to_numpy(float)
    O = o.where(o.notna(), c.ffill().shift(1)).to_numpy(float)
    W = w.reindex(index=days, columns=c.columns).fillna(0.0).to_numpy(float)
    first = max(1, int(days.searchsorted(pd.Timestamp(start))))
    val, cash, nav, traded = np.zeros(C.shape[1]), 1.0, [], 0.0
    pend = np.flatnonzero(reb[:first])
    pend = W[pend[-1]] if len(pend) else None           # 開始日之前最近一次算好的權重
    for k in range(first, len(days)):
        with np.errstate(all="ignore"):
            gap = np.nan_to_num(O[k] / C[k - 1], nan=1.0, posinf=1.0)
            intra = np.nan_to_num(C[k] / O[k], nan=1.0, posinf=1.0)
        val = val * gap
        if pend is not None:
            tgt = np.where(np.isfinite(O[k]), pend, 0.0) * (cash + val.sum())
            tgt = np.where((gap >= 1.095) & (tgt > val) | (gap <= 0.905) & (tgt < val), val, tgt)
            d = tgt - val
            s, b = -d[d < 0].sum(), d[d > 0].sum()
            cash += s * (1 - sell)
            f = min(1.0, max(cash, 0.0) / (b * (1 + buy))) if b > 0 else 0.0
            val = val + np.where(d > 0, d * f, d)
            cash -= b * f * (1 + buy)
            traded += (s + b * f) / 2 / (cash + val.sum())
            pend = None
        val = val * intra
        nav.append(cash + val.sum())
        if reb[k]:
            pend = W[k]
    nav = pd.Series(nav, index=days[first:])
    return nav, traded / (len(nav) / 245)


def perf(nav):
    r = nav.pct_change().dropna()
    y = (nav.index[-1] - nav.index[0]).days / 365.25
    return ((nav.iloc[-1] / nav.iloc[0]) ** (1 / y) - 1, r.mean() / r.std() * 252 ** 0.5 if r.std() else 0.0,
            float((nav / nav.cummax() - 1).min()))


def tstat(nav, base):
    m = lambda x: x.resample("ME").last().pct_change().dropna()
    d = m(nav) - m(base)
    return float(d.mean() / d.std() * len(d) ** 0.5) if len(d) > 2 and d.std() else 0.0


def judge(name, o, c, make, grid, bench, start=START):
    """make(*參數) -> 權重；grid[0] 是原版參數。"""
    nav, turn = simulate(o, c, make(*grid[0]), start)
    base, bt = simulate(o, c, equal_weights(c), start)
    b = bench.reindex(nav.index).ffill().bfill()
    dear, _ = simulate(o, c, make(*grid[0]), start, 0.005, 0.005)
    A, B, C = perf(nav), perf(base), perf(b)
    print(f"\n=== {name}（{c.shape[1]} 檔，{nav.index[0]:%Y-%m} ~ {nav.index[-1]:%Y-%m-%d}）")
    print("     年化    夏普    回撤")
    for x, k in ((A, f"策略（一年換手 {turn:.1f} 次）"), (perf(dear), "策略，用原範例的單邊 0.5% 成本"),
                 (B, f"同清單等權（換手 {bt:.1f} 次）"), (C, "大盤")):
        print(f"  {x[0]:>+7.1%} {x[1]:>6.2f} {x[2]:>7.1%}  {k}")
    y = lambda n: n.groupby(n.index.year).last().pct_change().fillna(n.groupby(n.index.year).last().iloc[0] / n.iloc[0] - 1)
    print("  每年贏同清單：" + "  ".join(f"{k % 100}:{v:+.0%}" for k, v in (y(nav) - y(base)).items()))
    ex = [perf(simulate(o, c, make(*g), start)[0])[0] - B[0] for g in grid]
    print("  鄰近參數年化超額：" + "  ".join(f"{g}:{e:+.1%}" for g, e in zip(grid, ex)))
    h = len(nav) // 2
    h1, h2 = (perf(nav.iloc[s])[0] - perf(base.iloc[s])[0] for s in (slice(None, h), slice(h, None)))
    t, win = tstat(nav, base), sum(e > 0 for e in ex)
    ck = [("1 贏同清單且顯著", A[0] > B[0] and t >= 2, f"年化 {A[0] - B[0]:+.1%}，t={t:.2f}"),
          ("2 夏普不輸同清單與大盤", A[1] >= max(B[1], C[1]), f"{A[1]:.2f} vs {B[1]:.2f} / {C[1]:.2f}"),
          ("3 前後半都贏", h1 > 0 and h2 > 0, f"{h1:+.1%} / {h2:+.1%}"),
          ("4 參數不敏感", win >= 6, f"{len(grid)} 組有 {win} 組贏")]
    for g, k, d in ck:
        print(f"  {'✓' if k else '✗'} {g}：{d}")
    print("  🟢 全過" if all(k for _, k, _ in ck) else "  🔴 沒有全過，不採用", flush=True)
    return ck


FGRID = [(40, 252)] + [(a, w) for a in (20, 40, 60) for w in (126, 252, 378) if (a, w) != (40, 252)]
MGRID = [(120, 30)] + [(w, n) for w in (60, 120, 240) for n in (20, 30, 50) if (w, n) != (120, 30)]


def panel(raw, foreign=None):
    o, c, f = {}, {}, {}
    for s, df in raw.items():
        if df is None or len(df) < 60:
            continue
        df = df[(df["close"] > 0) & (df["open"] > 0)]
        d = adjust_ohlcv(df)
        o[s], c[s] = d["open"], d["close"]
        x = (foreign or {}).get(s)
        if x is not None and len(x):
            # 分割前的股數換算成分割後，否則分割當下累計張數會斷層
            f[s] = x["foreign_net"].reindex(d.index) * (df["close"] / d["close"])
    C = pd.DataFrame(c).sort_index()
    return pd.DataFrame(o).reindex(C.index), C, pd.DataFrame(f).reindex(index=C.index)


def main():
    import main as cli
    cli._load_dotenv()
    from src.data.cache import DiskCachingProvider
    from src.data.finmind import FinMindProvider
    end = pd.Timestamp.today().strftime("%Y-%m-%d")
    p = DiskCachingProvider(FinMindProvider())
    bench = p.benchmark(FETCH, end)
    if bench is None or len(bench) < 1000:
        print("❌ 抓不到大盤，不硬跑")
        return 1

    def fetch(fn, ids):
        got, miss = {}, []
        for s in ids:
            try:
                got[s] = fn(s, FETCH, end)
            except Exception as e:                       # noqa: BLE001 抓不到就列出來，不默默少股票
                miss.append(f"{s}({type(e).__name__})")
                continue
            if got[s] is None or not len(got[s]):
                miss.append(s)
        print(f"{fn.__name__}：{len(ids)} 檔，抓不到 {len(miss)} 檔 {' '.join(miss)}", flush=True)
        if len(miss) > len(ids) * 0.15:
            raise SystemExit("❌ 缺太多，結果不可信，不硬跑")
        return got

    o, c, f = panel(fetch(p.history, FOREIGN100), fetch(p.institutional, FOREIGN100))
    judge("外資 z", o, c, lambda a, w: foreign_weights(f, a, w).reindex(columns=c.columns, fill_value=0.0),
          FGRID, bench[bench > 0])
    o, c, _ = panel(fetch(p.history, MOM300))
    judge("動能", o, c, lambda w, n: momentum_weights(c, w, n), MGRID, bench[bench > 0])
    return 0


if __name__ == "__main__":
    sys.exit(main())
