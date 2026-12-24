#!/usr/bin/env python3
"""牛旗突破（Dan Zanger）在台股有沒有用？規則整理自公開介紹，他沒講死的由我們補（標 ★）。

  旗杆  高點日收盤比 5 個交易日前漲 >= 15% ★
  旗面  高點後整理 3~10 天 ★：收盤都低於高點、回檔不超過 12% ★、量比旗杆期間小
  突破  收盤 > 旗面期間最高價（=突破點），且量 >= 前 50 日均量 2 倍
  進場  隔天開盤買；高於突破點 5% 不追；開盤就漲停買不到
  出場  收盤跌回突破點以下 → 隔天開盤賣（開盤跌停賣不掉就順延）
        漲到突破點 +15% 先賣三成；其餘等收盤跌破 20 日線 ★ 才賣
  大盤  加權指數在 50 日線上才進場 ★；不開槓桿

成本：手續費 0.1425%x0.28、賣出稅 0.3%、買賣各滑價 0.1%。

# 標準（PRE-REGISTERED，2026-12-24 跑之前寫死）。期間 2015-06 起（漲跌停改 10% 之後），股池 tw50+mid100
1. 至少 100 筆
2. 每筆淨報酬平均 > 0，且以進場月份分組的 t >= 2
3. 贏過「同一段時間平均持有整個股池」，超額 > 0 且 t >= 2
4. 前後兩半期間超額都 > 0
5. 投組（最多 5 檔、各 20%）夏普 >= 大盤買進持有
6. 9 組鄰近參數（旗杆 10/15/20% x 量 1.5/2/3 倍）至少 6 組超額 > 0

偏誤：股池是現在的成分股，歷史上的飆股失敗後掉出名單的看不到 → 結果偏樂觀。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd

from src.broker import fees
from src.data.adjust import adjust_ohlcv

START, FETCH = "2015-06-01", "2013-10-01"
SLIP = 0.001
BUY = fees.BROKER_FEE_RATE * 0.28 + SLIP
SELL = fees.BROKER_FEE_RATE * 0.28 + fees.TAX_RATE + SLIP


def signal(c, h, v, t, pole=0.15, vol=2.0, v50=None):
    """第 t 天收盤後是否突破；只用到第 t 天。回傳突破點或 None。"""
    avg = v50[t - 1]
    if not (avg > 0 and v[t] >= vol * avg):
        return None
    for p in range(t - 4, t - 12, -1):          # 旗面 = p+1..t-1，長度 3~10
        if p < 5:
            break
        if c[p] / c[p - 5] - 1 < pole or c[p] < c[p - 5:p].max():   # 必須真的是高點
            continue
        flag = slice(p + 1, t)
        if c[flag].max() >= c[p] or c[flag].min() < c[p] * 0.88:
            continue
        if v[flag].mean() >= v[p - 4:p + 1].mean():
            continue
        pivot = h[flag].max()
        if c[t] > pivot:
            return pivot
    return None


def trade(o, h, c, ma20, t, pivot):
    """t 是訊號日。回傳 (進場日, 出場日, 淨報酬, 部位報酬路徑用的分段) 或 None。"""
    n, i = len(c), t + 1
    if i >= n or o[i] > pivot * 1.05 or o[i] >= c[t] * 1.095:
        return None
    e, left, got, legs = o[i], 1.0, 0.0, []
    out = False
    for d in range(i, n):
        if out and d > i and o[d] > c[d - 1] * 0.905:
            got += left * o[d] * (1 - SELL)
            legs.append((d, left, o[d]))
            return i, d, got / (e * (1 + BUY)) - 1, legs
        if not out and left == 1.0 and h[d] >= pivot * 1.15 and (d > i or o[d] < pivot * 1.15):
            x = max(o[d], pivot * 1.15) if d > i else pivot * 1.15
            got += 0.3 * x * (1 - SELL)
            legs.append((d, 0.3, x))
            left = 0.7
        out = out or c[d] < pivot or c[d] < ma20[d]
    got += left * c[-1] * (1 - SELL)             # 資料結束仍持有，以收盤計
    legs.append((n - 1, left, c[-1]))
    return i, n - 1, got / (e * (1 + BUY)) - 1, legs


def prepare(raw):
    out = {}
    for s, df in raw.items():
        d = adjust_ohlcv(df[(df["close"] > 0) & (df["open"] > 0)])
        if len(d) < 80:
            continue
        out[s] = dict(ix=d.index, o=d["open"].to_numpy(float), h=d["high"].to_numpy(float),
                      c=d["close"].to_numpy(float), v=d["volume"].to_numpy(float),
                      ma20=d["close"].rolling(20).mean().to_numpy(),
                      v50=d["volume"].rolling(50).mean().to_numpy())
    return out


def pool_index(P, days):
    """股池每日平均報酬累積（對照組）。"""
    r = pd.DataFrame({s: pd.Series(x["c"], index=x["ix"]).pct_change() for s, x in P.items()})
    return (1 + r.mean(axis=1).reindex(days).fillna(0)).cumprod()


def run(P, ok, pool, start=START, **kw):
    rows = []
    for s, x in P.items():
        t, n = max(56, int(x["ix"].searchsorted(pd.Timestamp(start)))), len(x["c"])
        while t < n - 1:
            pv = signal(x["c"], x["h"], x["v"], t, v50=x["v50"], **kw) if ok.get(x["ix"][t], False) else None
            r = trade(x["o"], x["h"], x["c"], x["ma20"], t, pv) if pv else None
            if r is None:
                t += 1
                continue
            i, d, net, legs = r
            a, b = pool.asof(x["ix"][i - 1]), pool.asof(x["ix"][d])
            rows.append((s, x["ix"][i], x["ix"][d], d - i, net, net - (b / a - 1), i, legs))
            t = d
    return pd.DataFrame(rows, columns=["sym", "tin", "tout", "days", "net", "ex", "i", "legs"]).sort_values(["tin", "sym"])


def tmonth(T, col):
    m = T.groupby(T.tin.dt.to_period("M"))[col].mean()
    return float(m.mean() / m.std(ddof=1) * len(m) ** 0.5) if len(m) > 2 and m.std() else 0.0


def portfolio(P, T, days, slots=5):
    """最多 slots 檔、每檔投入進場時淨值的 1/slots。回傳每日淨值與成交筆數。"""
    px = {s: pd.Series(x["c"], index=x["ix"]).reindex(days).ffill().to_numpy() for s, x in P.items()}
    pos = {d: k for k, d in enumerate(days)}
    byday = {k: g for k, g in T.groupby("tin")}
    cash, live, nav, n = 1.0, [], np.empty(len(days)), 0
    for k, d in enumerate(days):
        for q in live:
            for leg in list(q["legs"]):
                if leg[0] == k:
                    cash += q["sh"] * leg[1] * leg[2] * (1 - SELL)
                    q["left"] -= leg[1]
                    q["legs"].remove(leg)
        live = [q for q in live if q["left"] > 1e-9]
        for r in byday.get(d, pd.DataFrame()).itertuples():
            if len(live) >= slots:
                break
            eq = nav[k - 1] if k else 1.0
            e = P[r.sym]["o"][r.i]
            amt = min(eq / slots, cash / (1 + BUY))
            if amt <= 0:
                continue
            cash -= amt * (1 + BUY)
            legs = [(pos[P[r.sym]["ix"][j]], w, x) for j, w, x in r.legs]
            q = dict(sym=r.sym, sh=amt / e, left=1.0, legs=legs)
            for leg in list(legs):               # 進場當天就達標的部分
                if leg[0] == k:
                    cash += q["sh"] * leg[1] * leg[2] * (1 - SELL)
                    q["left"] -= leg[1]
                    legs.remove(leg)
            live.append(q)
            n += 1
        nav[k] = cash + sum(q["sh"] * q["left"] * px[q["sym"]][k] for q in live)
    return pd.Series(nav, index=days), n


def perf(nav):
    r = nav.pct_change().dropna()
    y = (nav.index[-1] - nav.index[0]).days / 365.25
    return ((nav.iloc[-1] / nav.iloc[0]) ** (1 / y) - 1, r.mean() / r.std() * 252 ** 0.5 if r.std() else 0.0,
            float((nav / nav.cummax() - 1).min()))


def report(raw, bench, start=START):
    P = prepare(raw)
    days = bench.loc[start:].index.union(sorted(set().union(*[set(x["ix"][x["ix"] >= start]) for x in P.values()])))
    ok = (bench >= bench.rolling(50).mean()).to_dict()
    pool = pool_index(P, bench.index.union(days))
    T = run(P, ok, pool, start)
    if len(T) < 5:
        print(f"只有 {len(T)} 筆訊號，無法判定")
        return []
    print(f"\n{len(P)} 檔、{len(T)} 筆（{T.tin.min():%Y-%m} ~ {T.tin.max():%Y-%m}）")
    print(f"  勝率 {(T.net > 0).mean():.0%}｜平均每筆 {T.net.mean():+.2%}｜中位數 {T.net.median():+.2%}｜平均持有 {T.days.mean():.0f} 天")
    print(f"  賺的平均 {T.net[T.net > 0].mean():+.1%}、賠的平均 {T.net[T.net <= 0].mean():+.1%}｜最大賺 {T.net.max():+.0%}、最大賠 {T.net.min():+.0%}")
    top = T.net.nlargest(max(1, len(T) // 20)).sum()
    print(f"  對照（同期間持有整個股池）超額 {T.ex.mean():+.2%}｜最賺的 5% 交易貢獻總獲利的 {top / T.net.sum():.0%}" if T.net.sum() > 0
          else f"  對照（同期間持有整個股池）超額 {T.ex.mean():+.2%}")
    for y, g in T.groupby(T.tin.dt.year):
        print(f"    {y}：{len(g):>4} 筆  每筆 {g.net.mean():+.2%}  超額 {g.ex.mean():+.2%}")
    nav, n = portfolio(P, T, days)
    b = bench.reindex(days).ffill().bfill()
    A, B, C = perf(nav), perf(b), perf(pool.reindex(days).ffill())
    print("  投組          年化    夏普    回撤")
    for k, x in ((f"牛旗（成交 {n} 筆）", A), ("大盤持有", B), ("股池平均持有", C)):
        print(f"    {x[0]:>+7.1%} {x[1]:>6.2f} {x[2]:>7.1%}  {k}")
    grid = 0
    print("  鄰近參數（每筆超額）  量1.5倍     2倍     3倍")
    for p in (0.10, 0.15, 0.20):
        g = [run(P, ok, pool, start, pole=p, vol=v) for v in (1.5, 2.0, 3.0)]
        grid += sum(len(q) > 0 and q.ex.mean() > 0 for q in g)
        print(f"    旗杆 {p:.0%}          " + " ".join(f"{q.ex.mean():>+7.2%}({len(q)})" if len(q) else "   —" for q in g), flush=True)
    mid = T.tin.min() + (T.tin.max() - T.tin.min()) / 2
    h1, h2 = T[T.tin <= mid].ex.mean(), T[T.tin > mid].ex.mean()
    return [("1 至少 100 筆", len(T) >= 100, f"{len(T)} 筆"),
            ("2 有賺且顯著", T.net.mean() > 0 and tmonth(T, "net") >= 2, f"{T.net.mean():+.2%}，t={tmonth(T, 'net'):.2f}"),
            ("3 贏股池且顯著", T.ex.mean() > 0 and tmonth(T, "ex") >= 2, f"{T.ex.mean():+.2%}，t={tmonth(T, 'ex'):.2f}"),
            ("4 前後半都贏", h1 > 0 and h2 > 0, f"{h1:+.2%} / {h2:+.2%}"),
            ("5 投組夏普不輸大盤", A[1] >= B[1], f"{A[1]:.2f} vs {B[1]:.2f}"),
            ("6 參數不敏感", grid >= 6, f"9 組有 {grid} 組贏")]


def main():
    import main as cli
    cli._load_dotenv()
    from src.data.cache import DiskCachingProvider
    from src.data.finmind import FinMindProvider
    from src.data.universe import MID100, TW50
    end = pd.Timestamp.today().strftime("%Y-%m-%d")
    p = DiskCachingProvider(FinMindProvider())
    bench = p.benchmark(FETCH, end)
    if bench is None or len(bench) < 1000:
        print("❌ 抓不到大盤，不硬跑")
        return 1
    ck = report({s: p.history(s, FETCH, end) for s in TW50 + MID100}, bench[bench > 0])
    print("\n判定（標準事前寫死）")
    for g, k, d in ck:
        print(f"  {'✓' if k else '✗'} {g}：{d}")
    print("🟢 全過" if ck and all(k for _, k, _ in ck) else "🔴 沒有全過，不採用")
    return 0


if __name__ == "__main__":
    sys.exit(main())
