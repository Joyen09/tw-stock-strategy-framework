#!/usr/bin/env python3
"""「大盤優先＋流動性＋回檔出場」有沒有用？（條件來源見 src/strategies/macro_liquid.py）

# 怎麼比才公平

每檔股票給一份等額資金，各自獨立進出，組合 = 所有份額的平均。這樣：
- 沒有「清單排前面的先買到」的順序偏差
- 對照組「同股池等權買進持有」就是同一套算法把條件全拿掉，差額只來自那三個條件
- mid100/tw50 的生存者偏差兩邊都有。⚠️ 但**不會完全抵銷**：活下來的股票跌了大多會漲回來，
  所以「不出場」會被美化，這個偏差對回檔出場不利

條件逐一疊上去看，才知道功勞是誰的。

# 通過標準（PRE-REGISTERED，2026-12-23 在跑出任何真實數據之前寫死，不可修改）

判定期間 2015-01 ~ 2025-12。tw50 與 mid100 **都要過**（HANDOFF 的教訓：換股池就翻面）。
- A 夏普比「同股池等權持有」高至少 0.10
- B 最大回撤不超過同股池的 75%
- C 年化報酬落後同股池不超過 2 個百分點
- D 滾動 3 年窗口，夏普贏同股池的比例 >= 70%
- E 夏普不輸「大盤+年線濾網」（輸了就代表直接用那條線就好，不必選股）
- F 3x3 組鄰近參數裡，至少 6 組也滿足 A（不是挑出來的數字）

2026 年另外列出、**不列入判定**：條件是從 2026 年底的貼文整理的，那一年已經被看過了。

# 已知限制
- 股價與指數都不含現金股利（基準一致）；沒算滑價、單筆最低手續費 20 元
- 成交假設：收盤算訊號、以當日收盤成交（與本專案其他工具相同）；另附「隔日收盤才成交」

額度：約 150 次 API（每檔一次）+ TAIEX 1 次，有快取。用法：
    nohup .venv/bin/python -u tools/macro_liquid_study.py > macro_liquid.log 2>&1 &
"""
from __future__ import annotations

import argparse
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd

from src.broker import fees
from src.strategies.macro_liquid import DEFAULTS, features, held_flags, market_ok

CRITERIA = {
    "sharpe_gain": 0.10,
    "dd_ratio": 0.75,
    "cagr_lag": 0.02,
    "window_win_ratio": 0.70,
    "grid_pass": 6,
}
GRID_PULLBACK = [0.10, 0.15, 0.20]
GRID_TURNOVER = [5e8, 1e9, 2e9]

FETCH_START = "2013-10-01"   # 含 200 日均線暖身
JUDGE = ("2015-01-01", "2025-12-31")
PERIODS = [("空頭 2021-07~2022-12", "2021-07-01", "2022-12-31"),
           ("多頭 2024-01~2025-12", "2024-01-01", "2025-12-31"),
           ("2026（不列入判定）", "2026-01-01", "2026-12-31")]
UNIVERSES = ["tw50", "mid100"]


def stats(ret: pd.Series) -> dict:
    curve = (1 + ret).cumprod()
    years = max((ret.index[-1] - ret.index[0]).days / 365.25, 1e-9)
    sd = float(ret.std())
    peak = np.maximum(curve.cummax(), 1.0)
    return {"ret": float(curve.iloc[-1]) - 1,
            "cagr": float(curve.iloc[-1]) ** (1 / years) - 1,
            "sharpe": float(ret.mean() / sd * 252 ** 0.5) if sd else 0.0,
            "dd": float((curve / peak - 1).min())}


def slot_returns(px_ret: np.ndarray, target: np.ndarray, buy: float, sell: float, lag: int):
    """單一份額的每日報酬與部位。target 是收盤後的目標部位，lag 天後開始吃到報酬。"""
    pos = np.zeros(len(target), dtype=bool)
    pos[lag:] = target[:-lag]
    prev = np.concatenate([[False], pos[:-1]])
    cost = np.where(pos & ~prev, buy, 0.0) + np.where(~pos & prev, sell, 0.0)
    return (1 + np.where(pos, px_ret, 0.0)) * (1 - cost) - 1, pos


class Panel:
    """一個股池的全部資料，對齊到大盤交易日。"""

    def __init__(self, provider, symbols, bench, end):
        self.bench = bench
        self.raw, self.missing = {}, []
        for i, s in enumerate(symbols, 1):
            df = provider.history(s, FETCH_START, end)
            if df is None or len(df) < 80:
                self.missing.append(s)
                continue
            self.raw[s] = df
            if i % 25 == 0:
                print(f"    {i}/{len(symbols)}", flush=True)

    def run(self, start, end, *, liquid=True, market=True, exit_=True, hold=False,
            params=None, fee_discount=0.28, lag=1):
        """回傳 (組合每日報酬, 平均持股水位, 進場次數)。期初一律從空手開始。"""
        p = {**DEFAULTS, **(params or {})}
        if not liquid:
            p["min_turnover"] = 0.0
        buy = fees.BROKER_FEE_RATE * fee_discount
        sell = buy + fees.TAX_RATE
        days = self.bench.loc[start:end].index
        mkt = market_ok(self.bench, p["market_ma"])
        values, exposure, entries = [], [], 0
        for df in self.raw.values():
            f = features(df["close"], df["volume"], p)
            r = f["adj"].pct_change(fill_method=None).fillna(0.0)
            # 前一個交易日收盤就能下決定，期初第一天才吃得到報酬
            first = max(int(df.index.searchsorted(pd.Timestamp(start))) - lag, 0)
            f, r = f.iloc[first:].loc[:end], r.iloc[first:].loc[:end]
            if len(f) <= lag:
                values.append(np.ones(len(days)))
                exposure.append(np.zeros(len(days)))
                continue
            if hold:
                target = np.ones(len(f), dtype=bool)
            else:
                ok = mkt.reindex(f.index).ffill().fillna(False).to_numpy(dtype=bool)
                target = held_flags(f, ok if market else np.ones(len(f), bool), use_exit=exit_)
            sr, pos = slot_returns(r.to_numpy(), target, buy, sell, lag)
            entries += int((pos & ~np.concatenate([[False], pos[:-1]])).sum())
            v = pd.Series(np.cumprod(1 + sr), index=f.index).reindex(days).ffill().fillna(1.0)
            values.append(v.to_numpy())
            exposure.append(pd.Series(pos, index=f.index, dtype=float)
                            .reindex(days).ffill().fillna(0.0).to_numpy())
        v = np.array(values)
        curve = pd.Series(v.mean(axis=0), index=days)
        ret = curve / curve.shift(1, fill_value=1.0) - 1
        water = float(((v * np.array(exposure)).sum(axis=0) / v.sum(axis=0)).mean())
        return ret, water, entries


def index_ma(bench, start, end, window=200, fee_discount=0.28, lag=1):
    buy = fees.BROKER_FEE_RATE * fee_discount
    r = bench.pct_change(fill_method=None).fillna(0.0)
    first = max(int(bench.index.searchsorted(pd.Timestamp(start))) - lag, 0)
    ok = market_ok(bench, window).iloc[first:].loc[:end]
    sr, _ = slot_returns(r.iloc[first:].loc[:end].to_numpy(), ok.to_numpy(), buy,
                         buy + fees.TAX_RATE, lag)
    return pd.Series(sr, index=ok.index).loc[start:end]


def windows(start, end, years=3):
    y0, y1 = int(start[:4]), int(end[:4])
    return [(f"{y}-01-01", f"{y + years - 1}-12-31") for y in range(y0, y1 - years + 2)]


def judge(strat, pool, idx, win_ratio, grid_ok) -> list:
    c = CRITERIA
    return [
        ("A 夏普贏同股池", strat["sharpe"] - pool["sharpe"] >= c["sharpe_gain"],
         f"{strat['sharpe']:.2f} vs {pool['sharpe']:.2f}（要多 {c['sharpe_gain']:.2f}）"),
        ("B 回撤變小", abs(strat["dd"]) <= abs(pool["dd"]) * c["dd_ratio"],
         f"{strat['dd']:.1%} vs {pool['dd']:.1%}（要 <= {c['dd_ratio']:.0%}）"),
        ("C 年化沒落後太多", strat["cagr"] >= pool["cagr"] - c["cagr_lag"],
         f"{strat['cagr']:.2%} vs {pool['cagr']:.2%}（容忍 {c['cagr_lag']:.0%}）"),
        ("D 滾動窗口", win_ratio >= c["window_win_ratio"],
         f"{win_ratio:.0%} 窗口夏普較高（要 {c['window_win_ratio']:.0%}）"),
        ("E 不輸大盤+年線", strat["sharpe"] >= idx["sharpe"],
         f"{strat['sharpe']:.2f} vs {idx['sharpe']:.2f}"),
        ("F 參數不敏感", grid_ok >= c["grid_pass"], f"9 組有 {grid_ok} 組滿足 A（要 {c['grid_pass']}）"),
    ]


def _row(tag, st, water=None, entries=None):
    w = f"{water:>7.0%}" if water is not None else f"{'—':>7}"
    e = f"{entries:>7}" if entries is not None else f"{'—':>7}"
    print(f"  {st['ret']:>9.1%}{st['cagr']:>9.2%}{st['sharpe']:>7.2f}{st['dd']:>9.1%}{w}{e}  {tag}",
          flush=True)


HEAD = f"  {'報酬':>7}{'年化':>7}{'夏普':>5}{'回撤':>7}{'水位':>5}{'進場':>5}"


def study(name, panel, fee_discount):
    kw = dict(fee_discount=fee_discount)
    bench = panel.bench
    print(f"\n══ {name}：{len(panel.raw)} 檔可用"
          + (f"，缺 {','.join(panel.missing)}" if panel.missing else "") + " ══")
    print(f"\n判定期間 {JUDGE[0]} ~ {JUDGE[1]}\n{HEAD}")
    idx = stats(index_ma(bench, *JUDGE, fee_discount=fee_discount))
    bh = bench.pct_change(fill_method=None).loc[JUDGE[0]:JUDGE[1]].fillna(0.0)
    _row("大盤買進持有", stats(bh))
    _row("大盤+年線濾網", idx)
    pool_r, w, n = panel.run(*JUDGE, hold=True, **kw)
    pool = stats(pool_r)
    _row("同股池等權持有", pool, w, n)
    for tag, o in [("季線進場，無其他條件", dict(liquid=False, market=False, exit_=False)),
                   ("＋流動性", dict(market=False, exit_=False)),
                   ("＋流動性＋大盤", dict(exit_=False)),
                   ("＋流動性＋大盤＋回檔出場（完整）", {})]:
        r, w, n = panel.run(*JUDGE, **o, **kw)
        _row(tag, stats(r), w, n)
    strat_r, water = r, w
    strat = stats(strat_r)
    _row(f"同股池固定 {water:.0%} 水位（同樣曝險、不擇時）", stats(pool_r * water), water)
    r, w, n = panel.run(*JUDGE, lag=2, **kw)
    _row("完整，但隔日收盤才成交", stats(r), w, n)

    wins = []
    print("\n滾動 3 年（夏普：完整 vs 同股池）")
    for s, e in windows(*JUDGE):
        a = stats(panel.run(s, e, **kw)[0])
        b = stats(panel.run(s, e, hold=True, **kw)[0])
        wins.append(a["sharpe"] > b["sharpe"])
        print(f"  {s[:4]}~{e[:4]}  {a['sharpe']:>5.2f} vs {b['sharpe']:>5.2f}"
              f"  {'✓' if wins[-1] else '✗'}", flush=True)

    grid_ok = 0
    print("\n鄰近參數（夏普）  " + "  ".join(f"成交額{t / 1e8:.0f}億" for t in GRID_TURNOVER))
    for pb in GRID_PULLBACK:
        row = []
        for t in GRID_TURNOVER:
            sh = stats(panel.run(*JUDGE, params=dict(max_pullback=pb, min_turnover=t), **kw)[0])["sharpe"]
            grid_ok += sh - pool["sharpe"] >= CRITERIA["sharpe_gain"]
            row.append(f"{sh:>8.2f}")
        print(f"  回檔 {pb:.0%} 出場   " + "  ".join(row), flush=True)

    for tag, s, e in PERIODS:
        if bench.index[-1] < pd.Timestamp(s) + pd.Timedelta(days=60):
            continue
        print(f"\n{tag}\n{HEAD}")
        _row("大盤買進持有", stats(bench.pct_change(fill_method=None).loc[s:e].fillna(0.0)))
        _row("大盤+年線濾網", stats(index_ma(bench, s, e, fee_discount=fee_discount)))
        for t2, o in [("同股池等權持有", dict(hold=True)), ("完整", {})]:
            r, w, n = panel.run(s, e, **o, **kw)
            _row(t2, stats(r), w, n)
    return judge(strat, pool, idx, float(np.mean(wins)), grid_ok)


def main():
    ap = argparse.ArgumentParser(description="大盤優先+流動性+回檔出場 驗證（標準先寫死）")
    ap.add_argument("--end", default="", help="資料終點（預設今天）")
    ap.add_argument("--fee-discount", type=float, default=0.28)
    args = ap.parse_args()

    import main as cli
    cli._load_dotenv()
    from src.data.cache import DiskCachingProvider
    from src.data.finmind import FinMindProvider
    from src.data.universe import resolve

    end = args.end or pd.Timestamp.today().strftime("%Y-%m-%d")
    provider = DiskCachingProvider(FinMindProvider())
    bench = provider.benchmark(FETCH_START, end)
    if bench is None or len(bench) < 1000:
        print("❌ 抓不到足夠的 TAIEX，不用代理硬跑（會改變結果）。"
              "先 rm data_cache/bm_*.pkl 再重跑。")
        return 1
    bench = bench[bench > 0]

    verdict = {}
    for u in UNIVERSES:
        print(f"載入 {u}...", flush=True)
        verdict[u] = study(u, Panel(provider, resolve(u), bench, end), args.fee_discount)

    print("\n" + "=" * 60 + "\n判定（標準事前寫死）")
    for u, checks in verdict.items():
        print(f"\n【{u}】{'✅ 通過' if all(ok for _, ok, _ in checks) else '❌ 未通過'}")
        for gate, ok, detail in checks:
            print(f"  {'✓' if ok else '✗'} {gate}：{detail}")
    ok = all(k for cs in verdict.values() for _, k, _ in cs)
    print("\n" + ("🟢 兩個股池都過，可以考慮開一個空跑帳戶。" if ok
                  else "🔴 沒有兩個股池都過，不部署。"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
