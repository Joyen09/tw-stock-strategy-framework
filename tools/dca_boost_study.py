#!/usr/bin/env python3
"""每月固定 2,000，大跌時多拿 10,000 出來，值不值得？

與 dip_add_compare.py 不同：那邊是平時先扣下一部分等加碼（有現金拖累），
這裡多的錢是當月才擠出來的「新錢」，平時沒有閒置。所以總投入不同，不能比期末金額，
只能比「多出來的那些錢，用同樣金額平均分散到每個月投，會不會更好」。

  甲 每月固定
  乙 每月固定＋大盤從一年高點跌逾 20% 的月份多投 10,000
  丙 每月固定＋把乙多投的總額平均分到所有月份（總投入相同，公平對照）

# 標準（2026-12-23 跑之前寫死）
1. 乙的年化（資金加權）> 丙          2. 乙期末市值 > 丙
3. 不同起始年（每年一個起點、至少 3 年）乙贏丙 >= 70%
4. 門檻 15/20/25% 都贏丙

報酬用含息指數；每月第 5 個交易日收盤買；手續費 0.1425%。沒扣 ETF 內扣費用。
丙需要事先知道未來會多投多少，現實做不到，只是拿來比較「買在低點」值多少。
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd

BASE, EXTRA, FEE = 2_000, 10_000, 0.001425


def schedule(px, start, th=0.20, base=BASE, extra=EXTRA):
    """每月扣款日的投入金額（甲, 乙）。跌幅用前一交易日收盤判斷，不看當天。"""
    dd = (px / px.rolling(250, min_periods=60).max() - 1).shift(1)
    d = px.loc[start:]
    day = pd.Series(1, index=d.index).groupby(d.index.to_period("M")).cumsum()
    buy = d.index[(day == 5).to_numpy()]
    a = pd.Series(float(base), index=buy)
    return a, a + (dd.reindex(buy) <= -th).astype(float) * extra


def value(cf, tr):
    """各筆投入在最後一天的市值合計。"""
    return float((cf * (1 - FEE) * tr.iloc[-1] / tr.reindex(cf.index)).sum())


def irr(cf, end, final):
    yrs = ((end - cf.index).days / 365.25).to_numpy()
    lo, hi = -0.95, 3.0
    for _ in range(200):
        m = (lo + hi) / 2
        lo, hi = (m, hi) if float((cf.to_numpy() * (1 + m) ** yrs).sum()) < final else (lo, m)
    return (lo + hi) / 2


def run(px, tr, start, th=0.20):
    a, b = schedule(px, start, th)
    c = pd.Series(b.sum() / len(b), index=b.index)
    out = {}
    for k, cf in (("甲", a), ("乙", b), ("丙", c)):
        v = value(cf, tr)
        out[k] = dict(put=float(cf.sum()), end=v, irr=irr(cf, tr.index[-1], v))
    more = (b - a)[b > a]
    out["加碼"] = dict(n=len(more), put=float(more.sum()), end=value(more, tr) if len(more) else 0.0)
    return out, more


def report(px, tr, start):
    r, more = run(px, tr, start)
    print(f"\n{start:%Y-%m} ~ {tr.index[-1]:%Y-%m-%d}")
    for k, name in (("甲", "每月 2,000"), ("乙", "大跌月份多投 1 萬"), ("丙", "同樣總額，平均投")):
        x = r[k]
        print(f"  {k} 投入 {x['put']:>9,.0f} → {x['end']:>11,.0f}（{x['end'] / x['put']:.2f} 倍、年化 {x['irr']:.2%}）{name}")
    x = r["加碼"]
    print(f"  加碼 {x['n']} 個月、共 {x['put']:,.0f} → {x['end']:,.0f}")
    print("  加碼月份：" + "、".join(f"{y} 年 {n} 次" for y, n in more.groupby(more.index.year).size().items()))
    big = more.index.to_series().dt.year.between(2008, 2009)
    if big.any():
        print(f"  2008/6～：第一次加碼後最深再跌 {1 - px.loc[more.index[big][0]:].iloc[:250].min() / px[more.index[big][0]]:.0%}")
    wins = []
    print("  不同起始年（乙年化 vs 丙）")
    for y in range(start.year, tr.index[-1].year - 2):
        q, m = run(px, tr, pd.Timestamp(f"{y}-01-01"))
        if len(m):
            wins.append(q["乙"]["irr"] > q["丙"]["irr"])
            print(f"    {y}：{q['乙']['irr']:.2%} vs {q['丙']['irr']:.2%} {'✓' if wins[-1] else '✗'}")
    ths = {}
    for t in (0.15, 0.20, 0.25):
        q, m = run(px, tr, start, t)
        ths[t] = q["乙"]["irr"] > q["丙"]["irr"]
        print(f"  門檻 {t:.0%}：加碼 {len(m)} 次，乙 {q['乙']['irr']:.2%} vs 丙 {q['丙']['irr']:.2%}")
    w = sum(wins) / len(wins) if wins else 0
    return [("1 年化贏平均投", r["乙"]["irr"] > r["丙"]["irr"], f"{r['乙']['irr']:.2%} vs {r['丙']['irr']:.2%}"),
            ("2 期末市值較高", r["乙"]["end"] > r["丙"]["end"], f"{r['乙']['end']:,.0f} vs {r['丙']['end']:,.0f}"),
            ("3 不同起點", w >= 0.7, f"{len(wins)} 個起點贏 {w:.0%}"),
            ("4 門檻不敏感", all(ths.values()), f"{sum(ths.values())}/3")]


def main():
    import main as cli
    cli._load_dotenv()
    from src.data.finmind import FinMindProvider
    end = pd.Timestamp.today().strftime("%Y-%m-%d")
    p = FinMindProvider()
    px = p.benchmark("2001-01-01", end, timeout=90)
    raw = p._call(p.api.taiwan_stock_total_return_index, what="含息指數", index_id="TAIEX",
                  start_date="2003-01-01", end_date=end)
    tr = raw.assign(date=pd.to_datetime(raw["date"])).set_index("date")["price"].astype(float).sort_index()
    tr = tr[tr > 0]
    px = px[px > 0].loc[:tr.index[-1]]
    tr = tr.reindex(px.index).ffill()
    now = px.iloc[-1] / px.iloc[-250:].max() - 1
    print(f"目前（{px.index[-1]:%Y-%m-%d}）加權 {px.iloc[-1]:,.0f}，離一年高點 {now:.1%}；"
          f"200 日線 {px.iloc[-200:].mean():,.0f}")
    ck = report(px, tr, pd.Timestamp("2003-01-01"))
    print("\n判定（標準事前寫死）")
    for g, ok, d in ck:
        print(f"  {'✓' if ok else '✗'} {g}：{d}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
