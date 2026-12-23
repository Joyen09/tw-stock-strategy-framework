#!/usr/bin/env python3
"""低點時手上的錢該怎麼用？四種做法比一比（只用大盤，不選股）。

動機：使用者的痛點是「跌到底時明明想買卻沒錢／不能買」。模擬盤實況是低點時有一半現金，
卻因為「大盤在年線下禁止做多」而不能用。所以問題不是有沒有錢，是規則准不准用。

  A 一直滿倉
  B 跌破年線全出、站回年線全進（現行濾網的想法）
  C 同 B，但在年線下若從近 250 日高點跌 20/30/40%，各買回三分之一
  D 平時固定留 20% 現金，跌 20/30/40% 各投入三分之一；創 250 日新高時恢復成 80/20

# 通過標準（PRE-REGISTERED，2026-12-23 跑之前寫死，不可修改）；要「採用 C」必須全過
1. 最大回撤 <= A 的 75%
2. 年化報酬不落後 A 超過 1 個百分點
3. 夏普 >= A + 0.05，且不輸 B
4. 年化報酬 >= B（跌深買回要真的有賺，不然用 B 就好）
5. 滾動 5 年窗口（只算 C 與 B 有差別的窗口，至少 5 個），C 年化贏 B 的比例 >= 60%
6. 9 組鄰近參數（均線 150/200/250 × 三種跌幅階梯）至少 6 組滿足第 4 項

# 做法與限制
- 訊號看加權指數（價格），報酬用含息的報酬指數；現金利率以 0% 計（對 B/C/D 保守）
- 收盤算訊號、當日收盤成交（與本專案其他工具相同），另附「隔日收盤才成交」
- 手續費與 0.3% 證交稅照扣（ETF 實際是 0.1%，保守）；沒扣 ETF 內扣費用
- 台股大跌超過 40% 的樣本只有一兩次，第三階幾乎沒有統計意義

只打 2 次 API。用法： .venv/bin/python tools/cash_at_lows_study.py
"""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd

from src.broker import fees

CRITERIA = {"dd_ratio": 0.75, "cagr_lag": 0.01, "sharpe_gain": 0.05,
            "win_ratio": 0.60, "min_windows": 5, "grid_pass": 6}
TIERS = (0.20, 0.30, 0.40)
TIER_SETS = [(0.15, 0.25, 0.35), TIERS, (0.25, 0.35, 0.45)]
MAS = [150, 200, 250]
HIGH = 250
RESERVE = 0.20
BUY = fees.BROKER_FEE_RATE * 0.28
SELL = BUY + fees.TAX_RATE


def drawdown(px):
    return px / px.rolling(HIGH, min_periods=1).max() - 1


def target_b(px, ma=200):
    return (px >= px.rolling(ma).mean()).astype(float)


def target_c(px, ma=200, tiers=TIERS):
    above = (px >= px.rolling(ma).mean()).to_numpy()
    dd = drawdown(px).to_numpy()
    out, hit = np.zeros(len(px)), 0
    for i in range(len(px)):
        if above[i]:
            hit, out[i] = 0, 1.0
        else:
            # 1e-12：避免剛好跌 20.000% 時被浮點誤差漏掉
            hit = max(hit, sum(dd[i] <= -t + 1e-12 for t in tiers))
            out[i] = hit / len(tiers)
    return pd.Series(out, index=px.index)


def target_d(px, tiers=TIERS):
    dd = drawdown(px).to_numpy()
    out, hit = np.zeros(len(px)), 0
    for i in range(len(px)):
        hit = 0 if dd[i] >= 0 else max(hit, sum(dd[i] <= -t + 1e-12 for t in tiers))
        out[i] = 1 - RESERVE + RESERVE * hit / len(tiers)
    return pd.Series(out, index=px.index)


def simulate(target, tr, start, end, lag=1):
    """只在目標比重改變時交易。回傳 (每日淨值, 每日現金比重, 交易次數)。起點前一日收盤建倉。"""
    first = max(int(tr.index.searchsorted(pd.Timestamp(start))) - 1, 0)
    t = target.shift(lag - 1).bfill().iloc[first:].loc[:end].to_numpy()
    p = tr.iloc[first:].loc[:end]
    stock, cash, last, n = 0.0, 1.0, 0.0, 0
    nav, cw = np.empty(len(p)), np.empty(len(p))
    r = p.pct_change().fillna(0.0).to_numpy()
    for i in range(len(p)):
        stock *= 1 + r[i]
        if i == 0 or t[i] != last:
            total = stock + cash
            move = t[i] * total - stock
            if move > 0:
                move = min(move, cash / (1 + BUY))
                stock, cash = stock + move, cash - move * (1 + BUY)
            elif move < 0:
                stock, cash = stock + move, cash - move * (1 - SELL)
            n += abs(move) > 1e-9
            last = t[i]
        nav[i], cw[i] = stock + cash, cash / (stock + cash)
    return pd.Series(nav, index=p.index), pd.Series(cw, index=p.index), int(n)


def stats(nav):
    r = nav.pct_change().dropna()
    yrs = (nav.index[-1] - nav.index[0]).days / 365.25
    peak = nav.cummax()
    at_peak = nav.index[(nav >= peak * (1 - 1e-12)).to_numpy()]
    gaps = np.diff(np.append(at_peak.to_numpy(), nav.index[-1].to_datetime64()))
    return {"cagr": float((nav.iloc[-1] / nav.iloc[0]) ** (1 / yrs) - 1),
            "sharpe": float(r.mean() / r.std() * 252 ** 0.5) if r.std() else 0.0,
            "dd": float((nav / peak - 1).min()),
            "under": float(gaps.max() / np.timedelta64(1, "D") / 365.25) if len(gaps) else 0.0}


def windows(start, end, years=5):
    s, e, out = pd.Timestamp(start), pd.Timestamp(end), []
    while s + pd.DateOffset(years=years) <= e:
        out.append((s, s + pd.DateOffset(years=years)))
        s += pd.DateOffset(years=1)
    return out


def dip_buys(px, start, ma=200, tiers=TIERS):
    """C 每次在年線下加碼：日期、點位、之後站回年線的點位（B 的買點）。"""
    t, above = target_c(px, ma, tiers), px >= px.rolling(ma).mean()
    out = []
    for i in range(1, len(px)):
        if px.index[i] < pd.Timestamp(start) or above.iloc[i]:
            continue
        prev = 0.0 if above.iloc[i - 1] else t.iloc[i - 1]
        if t.iloc[i] > prev:
            later = px.iloc[i:][above.iloc[i:]]
            out.append((px.index[i], px.iloc[i], drawdown(px).iloc[i], px.iloc[i:].loc[
                :later.index[0] if len(later) else None].min(),
                later.index[0] if len(later) else None, later.iloc[0] if len(later) else None))
    return out


def study(px, tr, start, end):
    T = {"A 一直滿倉": pd.Series(1.0, index=px.index), "B 年線進出": target_b(px),
         "C 年線出場＋跌深買回": target_c(px), "D 固定留 20% 現金": target_d(px)}
    deep = drawdown(px) <= -0.20
    print(f"\n期間 {start:%Y-%m-%d} ~ {end:%Y-%m-%d}（含息、已扣成本）")
    print("    年化   夏普    回撤  最久套牢  平均現金  低點現金  交易")
    S, N = {}, {}

    def line(name, res):
        nav, cw, n = res
        s = stats(nav)
        low = cw[deep.reindex(cw.index)]
        print(f"  {s['cagr']:>6.2%}{s['sharpe']:>7.2f}{s['dd']:>8.1%}{s['under']:>7.1f} 年{cw.mean():>8.0%}"
              f"{(low.mean() if len(low) else float('nan')):>9.0%}{n:>7}  {name}", flush=True)
        return s, nav

    for k, t in T.items():
        S[k[0]], N[k[0]] = line(k, simulate(t, tr, start, end))
    for k in list(T)[1:]:
        line(k + "（隔日收盤才成交）", simulate(T[k], tr, start, end, lag=2))
    print("  最久套牢＝淨值從高點到再創新高的最長時間；低點現金＝大盤從一年高點跌逾 20% 期間的平均現金比重")

    print("\nC 每次在年線下加碼（對照 B 等站回年線才買）")
    for d, p, dd, low, d2, p2 in dip_buys(px, start):
        tail = (f"站回年線 {d2:%Y-%m-%d} {p2:>7,.0f} → 比 B {'便宜' if p < p2 else '貴'} {abs(p2 / p - 1):.1%}"
                if d2 is not None else "還沒站回年線")
        print(f"  {d:%Y-%m-%d} {p:>7,.0f}（跌 {-dd:.0%}），之後最低再跌 {1 - low / p:.0%}；{tail}")

    diff = []
    print("\n滾動 5 年（年化：A / B / C）")
    for s, e in windows(start, end):
        a, b, c = (stats(simulate(T[k], tr, s, e)[0])["cagr"] for k in list(T)[:3])
        same = abs(b - c) < 1e-9
        if not same:
            diff.append(c > b)
        print(f"  {s:%Y-%m}~{e:%Y-%m} {a:>7.1%}{b:>7.1%}{c:>7.1%}  {'同' if same else '✓' if c > b else '✗'}")

    grid = 0
    print("\n鄰近參數（年化：C / 同均線的 B）")
    for ma in MAS:
        b = stats(simulate(target_b(px, ma), tr, start, end)[0])["cagr"]
        cells = []
        for ts in TIER_SETS:
            c = stats(simulate(target_c(px, ma, ts), tr, start, end)[0])["cagr"]
            grid += c >= b
            cells.append(f"跌{ts[0]:.0%}起 {c:.2%}{'✓' if c >= b else '✗'}")
        print(f"  {ma}日線 B {b:.2%}｜" + "  ".join(cells))

    k, a, b, c = CRITERIA, S["A"], S["B"], S["C"]
    win = float(np.mean(diff)) if diff else 0.0
    return [
        ("1 回撤", abs(c["dd"]) <= abs(a["dd"]) * k["dd_ratio"], f"{c['dd']:.1%} vs A {a['dd']:.1%}"),
        ("2 報酬不落後 A 太多", c["cagr"] >= a["cagr"] - k["cagr_lag"], f"{c['cagr']:.2%} vs {a['cagr']:.2%}"),
        ("3 夏普", c["sharpe"] >= a["sharpe"] + k["sharpe_gain"] and c["sharpe"] >= b["sharpe"],
         f"C {c['sharpe']:.3f}｜A {a['sharpe']:.3f}｜B {b['sharpe']:.3f}"),
        ("4 報酬贏 B", c["cagr"] >= b["cagr"], f"{c['cagr']:.2%} vs {b['cagr']:.2%}"),
        ("5 滾動窗口", len(diff) >= k["min_windows"] and win >= k["win_ratio"],
         f"{len(diff)} 個有差別的窗口贏 {win:.0%}"),
        ("6 參數不敏感", grid >= k["grid_pass"], f"9 組有 {grid} 組贏 B"),
    ]


def main():
    import main as cli
    cli._load_dotenv()
    from src.data.finmind import FinMindProvider

    end = pd.Timestamp.today().strftime("%Y-%m-%d")
    p = FinMindProvider()
    px = p.benchmark("2001-01-01", end, timeout=90)
    raw = p._call(p.api.taiwan_stock_total_return_index, what="含息報酬指數",
                  index_id="TAIEX", start_date="2001-01-01", end_date=end)
    if px is None or raw is None or raw.empty:
        print("❌ 抓不到大盤或含息指數，不硬跑")
        return 1
    tr = raw.assign(date=pd.to_datetime(raw["date"])).set_index("date")["price"].astype(float).sort_index()
    px, tr = px[px > 0], tr[tr > 0]
    idx = px.index.intersection(tr.index)
    print(f"價格指數 {px.index[0]:%Y-%m-%d} 起 {len(px)} 筆、含息指數 {tr.index[0]:%Y-%m-%d} 起 {len(tr)} 筆、"
          f"共同 {len(idx)} 筆")
    jump = tr.pct_change().abs().max(), px.pct_change().abs().max()
    print(f"單日最大變動：含息 {jump[0]:.1%}、價格 {jump[1]:.1%}（超過 10% 代表資料有問題）")
    if max(jump) > 0.11:
        print("❌ 資料異常，不判定")
        return 1
    # 訊號需要 250 根暖身；從兩份資料都齊、且暖身完成後開始
    start = max(idx[0], px.index[HIGH])
    px, tr = px.loc[:idx[-1]], tr.reindex(px.index).ffill().bfill().loc[:idx[-1]]
    checks = study(px, tr, start, idx[-1])
    print("\n判定 C（標準事前寫死）")
    for g, ok, d in checks:
        print(f"  {'✓' if ok else '✗'} {g}：{d}")
    print("🟢 全過，可以開空跑帳戶。" if all(ok for _, ok, _ in checks) else "🔴 沒有全過，不採用。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
