#!/usr/bin/env python3
"""三個與先前不同類型的想法，一次測完。標準 2026-12-23 跑之前寫死。

一次測多個想法，碰巧有一個好看的機會就變大，所以每個都要求「前後兩半期間都成立」。

A 資金費率套利：買現貨＋放空等量永續（BTC、ETH 各半，Hyperliquid 每小時費率）
  資金佔用：現貨 1 + 保證金 1/3；四腳成交成本共 0.25%
  1 每一年（資料滿 90 天的年度）年化 >= 4%（低於美元定存就沒意義）
  2 最近 90 天年化 >= 5%   3 最差的 30 天 >= -1%   4 前後兩半年化都 >= 4%
B 趨勢（BTC、ETH 都要過）：近 28 日報酬 > 0 才持有，否則現金；每次進出 0.15%
  1 夏普 >= 直接抱 + 0.10   2 最大回撤 <= 直接抱的 60%   3 前後兩半夏普都贏
  4 14/28/56/84 日至少 3 種夏普贏
C 台股月底月初：每月最後 1 個交易日收盤前買、次月第 3 個交易日收盤賣（含息指數）
  來回成本 0.18%（ETF 稅 0.1% + 兩次手續費 2.8 折）
  1 每次扣成本後平均 > 0 且 t >= 2   2 前後兩半平均都 > 0   3 平均日報酬高於其他日子

限制：A 沒算現貨與永續的價差變動、交易所倒閉或被強制減倉（這才是真正的風險）；
B 的幣是今天知道有活下來的，直接抱與策略兩邊都受惠；現金利息以 0 計。
"""
from __future__ import annotations

import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd


def http(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json", "User-Agent": "paper-study"})
    for i in range(4):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception:
            if i == 3:
                raise
            time.sleep(10 * (i + 1))


def funding(coin):
    t, out = 1_683_849_600_000, []
    while True:
        rows = http("https://api.hyperliquid.xyz/info", {"type": "fundingHistory", "coin": coin, "startTime": t})
        if not rows:
            break
        out += [(r["time"], float(r["fundingRate"])) for r in rows]
        t = rows[-1]["time"] + 1
        if len(rows) < 500:
            break
        time.sleep(2.5)
    s = pd.Series(dict(out)).sort_index()
    s.index = pd.to_datetime(s.index, unit="ms")
    return s


def coinbase(prod, start="2016-06-01"):
    out, t = {}, pd.Timestamp(start)
    now = pd.Timestamp.now("UTC").tz_localize(None).normalize()
    while t < now:
        e = min(t + pd.Timedelta(days=290), now)
        for r in http(f"https://api.exchange.coinbase.com/products/{prod}/candles?granularity=86400"
                      f"&start={t:%Y-%m-%d}T00:00:00Z&end={e:%Y-%m-%d}T00:00:00Z"):
            out[pd.Timestamp(r[0], unit="s")] = float(r[4])
        t = e
        time.sleep(0.3)
    s = pd.Series(out).sort_index()
    return s[s.index < now]                       # 今天還沒收盤，不用


def sharpe(r, n=365):
    return float(r.mean() / r.std() * n ** 0.5) if r.std() else 0.0


def mdd(r):
    c = (1 + r).cumprod()
    return float((c / np.maximum(c.cummax(), 1.0) - 1).min())


def halves(x):
    k = len(x) // 2
    return x.iloc[:k], x.iloc[k:]


def carry(rates: pd.DataFrame):
    """每日淨收益（佔用資金的比例）。空方收正費率。"""
    d = rates.mean(axis=1).resample("D").sum() / (4 / 3)
    d.iloc[0] -= 0.0025 / 2 / (4 / 3)
    d.iloc[-1] -= 0.0025 / 2 / (4 / 3)
    ann = lambda s: float(s.mean() * 365)
    yr = {y: ann(g) for y, g in d.groupby(d.index.year) if len(g) >= 90}
    worst = float(d.rolling(30).sum().min())
    a, b = halves(d)
    print(f"\nA 資金費率套利（{d.index[0]:%Y-%m-%d} ~ {d.index[-1]:%Y-%m-%d}）整體年化 {ann(d):.2%}")
    print("   各年：" + "  ".join(f"{y} {v:.1%}" for y, v in yr.items()))
    return [("每年 >= 4%", min(yr.values()) >= 0.04, f"最低 {min(yr.values()):.1%}"),
            ("最近 90 天 >= 5%", ann(d.iloc[-90:]) >= 0.05, f"{ann(d.iloc[-90:]):.1%}"),
            ("最差 30 天 >= -1%", worst >= -0.01, f"{worst:.2%}"),
            ("前後兩半 >= 4%", min(ann(a), ann(b)) >= 0.04, f"{ann(a):.1%} / {ann(b):.1%}")]


def trend_ret(px, n, cost=0.0015):
    pos = (px / px.shift(n) - 1 > 0).astype(float).shift(1).fillna(0.0)     # 今天收盤決定，明天才有報酬
    return px.pct_change().fillna(0.0) * pos - pos.diff().abs().fillna(0.0) * cost


def trend(name, px):
    r = px.pct_change().fillna(0.0).iloc[90:]
    f = lambda n: trend_ret(px, n).iloc[90:]
    t = f(28)
    grid = {n: sharpe(f(n)) for n in (14, 28, 56, 84)}
    h = sharpe(r)
    (r1, r2), (t1, t2) = halves(r), halves(t)
    cg = lambda x: float((1 + x).prod() ** (365 / len(x)) - 1)
    print(f"\nB 趨勢 {name}（{r.index[0]:%Y-%m-%d} ~ {r.index[-1]:%Y-%m-%d}）")
    print(f"   直接抱：年化 {cg(r):.1%}、夏普 {h:.2f}、回撤 {mdd(r):.0%}")
    print(f"   趨勢  ：年化 {cg(t):.1%}、夏普 {sharpe(t):.2f}、回撤 {mdd(t):.0%}")
    print("   其他天數夏普：" + "  ".join(f"{n}日 {v:.2f}" for n, v in grid.items()))
    return [(f"{name} 夏普 +0.10", sharpe(t) >= h + 0.10, f"{sharpe(t):.2f} vs {h:.2f}"),
            (f"{name} 回撤 <= 60%", abs(mdd(t)) <= 0.6 * abs(mdd(r)), f"{mdd(t):.0%} vs {mdd(r):.0%}"),
            (f"{name} 兩半都贏", sharpe(t1) > sharpe(r1) and sharpe(t2) > sharpe(r2),
             f"前 {sharpe(t1):.2f}/{sharpe(r1):.2f} 後 {sharpe(t2):.2f}/{sharpe(r2):.2f}"),
            (f"{name} 參數", sum(v > h for v in grid.values()) >= 3, f"{sum(v > h for v in grid.values())}/4 種贏")]


def turn_of_month(tr, cost=0.0018):
    m = tr.index.to_period("M")
    rank = pd.Series(1, index=tr.index).groupby(m).cumsum()
    r = tr.pct_change()
    first3 = rank <= 3                              # 次月前 3 天的報酬
    # 「最後一天收盤前買」在日線上只能以倒數第 2 天收盤近似，因此最後一天的報酬也算進來
    last = pd.Series(1, index=tr.index).iloc[::-1].groupby(m[::-1]).cumsum().iloc[::-1] == 1
    if len(tr) and tr.index[-1].month == (tr.index[-1] + pd.offsets.BDay(1)).month:
        last.iloc[-1] = False                       # 資料最後一天不一定是月底
    inside = first3 | last
    key = m.where(~last.to_numpy(), m + 1)          # 月底那天歸到下個月那一次
    g = (1 + r[inside]).groupby(key[inside.to_numpy()]).prod() - 1 - cost
    n = inside.groupby(key).sum()
    g = g[n.reindex(g.index) == 4]
    a, b = halves(g)
    t = float(g.mean() / g.std(ddof=1) * len(g) ** 0.5)
    di, do = float(r[inside].mean()), float(r[~inside].mean())
    print(f"\nC 台股月底月初（{tr.index[0]:%Y-%m} ~ {tr.index[-1]:%Y-%m}，{len(g)} 次）")
    print(f"   每次扣成本後 {g.mean():+.2%}、勝率 {(g > 0).mean():.0%}；約等於每年 {g.mean() * 12:+.1%}，只有兩成時間持有")
    return [("平均 > 0 且 t >= 2", g.mean() > 0 and t >= 2, f"{g.mean():+.2%}，t={t:.2f}"),
            ("兩半都 > 0", a.mean() > 0 and b.mean() > 0, f"{a.mean():+.2%} / {b.mean():+.2%}"),
            ("日報酬高於平日", di > do, f"{di:+.3%} vs {do:+.3%}")]


def show(title, checks):
    print(f"\n【{title}】{'🟢 通過' if all(o for _, o, _ in checks) else '🔴 未通過'}")
    for g, ok, d in checks:
        print(f"  {'✓' if ok else '✗'} {g}：{d}")


def main():
    res = []
    px = {n: coinbase(p) for n, p in (("BTC", "BTC-USD"), ("ETH", "ETH-USD"))}
    for n, s in px.items():
        gap = s.index.to_series().diff().max()
        print(f"{n} 日線 {len(s)} 筆，最大間隔 {gap.days} 天")
    res.append(("B 趨勢", trend("BTC", px["BTC"]) + trend("ETH", px["ETH"])))

    from src.data.finmind import FinMindProvider
    p = FinMindProvider()
    raw = p._call(p.api.taiwan_stock_total_return_index, what="含息指數", index_id="TAIEX",
                  start_date="2003-01-01", end_date=pd.Timestamp.today().strftime("%Y-%m-%d"))
    tr = raw.assign(date=pd.to_datetime(raw["date"])).set_index("date")["price"].astype(float).sort_index()
    res.append(("C 月底月初", turn_of_month(tr[tr > 0])))

    f = pd.DataFrame({c: funding(c) for c in ("BTC", "ETH")})
    f.index = f.index.floor("h")
    f = f.groupby(level=0).mean()
    print(f"\n資金費率 {len(f)} 小時、缺值 {f.isna().any(axis=1).mean():.1%}")
    res.append(("A 資金費率套利", carry(f.dropna())))
    print("\n" + "=" * 50)
    for r in res:
        show(*r)
    return 0


if __name__ == "__main__":
    sys.exit(main())
