#!/usr/bin/env python3
"""以前會賺的大戶，之後 8 週還會繼續賺嗎？（Hyperliquid 歷史，唯讀）

做法：每 8 週一個起點 T，只用 T 之前的資料挑人，再看 T 之後 8 週他們自己的報酬。
  大戶組   T 時永續帳戶 >= 100 萬美元、歷史與近 30 天損益皆為正，取歷史獲利最高 20 個（與前測同規則）
  對照組   T 時帳戶 >= 100 萬美元的所有人（不看賺賠）
報酬 = 逐段「損益變化 / 前一段帳戶淨值」連乘，不受出入金影響；單段限制在 -100%~+100%

母體從目前排行榜抽樣：帳戶 >= 100 萬或歷史損益絕對值 >= 50 萬（賠大錢的也抽），固定種子最多 1,500 個。

# 標準（2026-12-23 看到資料前寫死）
1. 大戶組平均贏對照組：差距 > 0 且 t >= 2、且至少 60% 的窗口贏
2. 大戶組平均報酬 > 0 且 > 同期 BTC
3. 大戶組平均至少 60% 的人賺錢
4. 過去 30 天報酬率與未來 8 週報酬率的排名相關 > 0 且 t >= 2

偏誤方向：已完全從排行榜消失的帳戶抓不到，結果偏樂觀；沒算跟單的延遲與成本，也偏樂觀。
所以「沒過」是很強的否定，「有過」還不能信。
"""
from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

import numpy as np
import pandas as pd

from tools.crypto.whale_follow import BOARD, INFO, http

CACHE = Path("data_cache/whale_hist.jsonl")
SAMPLE, TOP, HOLD, DAY = 1500, 20, 56, 86400.0
MIN = 1_000_000


def population(rows):
    out = []
    for r in rows:
        w = {k: v for k, v in r["windowPerformances"]}
        if float(r["accountValue"]) >= MIN or abs(float(w["allTime"]["pnl"])) >= 500_000:
            out.append(r["ethAddress"])
    return sorted(out)


def parse(p):
    """portfolio 回傳 -> (秒, 帳戶淨值, 累積損益)；優先用永續帳戶。"""
    d = {k: v for k, v in p}
    x = d.get("perpAllTime") or d.get("allTime")
    a, b = x["accountValueHistory"], x["pnlHistory"]
    n = min(len(a), len(b))
    return [[a[i][0] / 1000, float(a[i][1]), float(b[i][1])] for i in range(n)]


def at(h, t, stale=14):
    """T 當下或之前最近一筆的位置；太久沒更新就視為沒有資料。"""
    i = int(np.searchsorted(h[:, 0], t, side="right")) - 1
    return i if i >= 0 and t - h[i, 0] <= stale * DAY else None


def ret(h, i, j):
    """第 i 到第 j 筆之間的報酬。"""
    if j <= i:
        return 0.0
    step = np.diff(h[i:j + 1, 2]) / np.maximum(h[i:j, 1], 1.0)
    return float(np.prod(1 + np.clip(step, -1, 1)) - 1)


def window(hist, T):
    """回傳每個合格帳戶 (歷史損益, 近30天損益, 近30天報酬, 未來報酬)。前三項只用 T 以前。"""
    rows = []
    for h in hist:
        i = at(h, T)
        k = at(h, T - 30 * DAY)
        if i is None or k is None or h[i, 1] < MIN:
            continue
        j = int(np.searchsorted(h[:, 0], T + HOLD * DAY, side="right")) - 1
        rows.append((h[i, 2], h[i, 2] - h[k, 2], ret(h, k, i), ret(h, i, j)))
    return np.array(rows).reshape(-1, 4)


def pick(w):
    ok = np.where((w[:, 0] > 0) & (w[:, 1] > 0))[0]
    return ok[np.argsort(-w[ok, 0])][:TOP]


def tstat(x):
    x = np.asarray(x, float)
    return float(x.mean() / x.std(ddof=1) * len(x) ** 0.5) if len(x) > 2 and x.std() else 0.0


def study(hist, btc, starts):
    R = []
    print("\n起點         合格  大戶組  對照組    BTC   大戶賺錢比例  近30天最強20")
    for T in starts:
        w = window(hist, T)
        s = pick(w)
        if len(s) < TOP or len(w) < 2 * TOP:
            print(f"{pd.Timestamp(T, unit='s'):%Y-%m-%d}  {len(w):>5}  合格人數不足，略過")
            continue
        hot = np.argsort(-w[:, 2])[:TOP]
        d = pd.Timestamp(T, unit="s").normalize()
        b = float(btc.asof(d + pd.Timedelta(days=HOLD)) / btc.asof(d) - 1)
        rho = float(pd.Series(w[:, 2]).rank().corr(pd.Series(w[:, 3]).rank()))
        R.append((w[s, 3].mean(), w[:, 3].mean(), b, (w[s, 3] > 0).mean(), rho, w[hot, 3].mean()))
        r = R[-1]
        print(f"{d:%Y-%m-%d}  {len(w):>5} {r[0]:>+7.1%} {r[1]:>+7.1%} {r[2]:>+7.1%}   {r[3]:>8.0%}     {r[5]:>+8.1%}")
    R = np.array(R)
    if len(R) < 5:
        print("窗口太少，無法判定")
        return []
    m, diff = R.mean(axis=0), R[:, 0] - R[:, 1]
    print(f"平均（{len(R)} 輪）     {m[0]:>+7.1%} {m[1]:>+7.1%} {m[2]:>+7.1%}   {m[3]:>8.0%}     {m[5]:>+8.1%}")
    return [("1 贏一般大戶", diff.mean() > 0 and tstat(diff) >= 2 and (diff > 0).mean() >= 0.6,
             f"差 {diff.mean():+.1%}、t={tstat(diff):.2f}、{(diff > 0).mean():.0%} 的輪次贏"),
            ("2 賺錢且贏 BTC", m[0] > 0 and m[0] > m[2], f"{m[0]:+.1%} vs {m[2]:+.1%}"),
            ("3 六成的人有賺", m[3] >= 0.6, f"{m[3]:.0%}"),
            ("4 過去強、未來也強", m[4] > 0 and tstat(R[:, 4]) >= 2, f"排名相關 {m[4]:+.3f}、t={tstat(R[:, 4]):.2f}")]


def fetch():
    CACHE.parent.mkdir(exist_ok=True)
    done = {}
    if CACHE.exists():
        for line in CACHE.open():
            r = json.loads(line)
            done[r["a"]] = r["h"]
    pop = population(http(BOARD)["leaderboardRows"])
    todo = random.Random(20261223).sample(pop, min(SAMPLE, len(pop)))
    print(f"母體 {len(pop)} 個，抽 {len(todo)} 個，已有 {sum(a in done for a in todo)} 個", flush=True)
    fails = 0
    with CACHE.open("a") as f:
        for n, a in enumerate(todo):
            if n % 200 == 0:
                print(f"  {n}/{len(todo)}  {time.strftime('%H:%M')}", flush=True)
            if a in done:
                continue
            try:
                done[a] = parse(http(INFO, {"type": "portfolio", "user": a}))
                f.write(json.dumps({"a": a, "h": done[a]}) + "\n")
                f.flush()
            except Exception as e:
                fails += 1
                if fails in (1, 10, 50):
                    print(f"  失敗第 {fails} 次：{type(e).__name__} {e}", flush=True)
                if fails > 100:
                    raise SystemExit("失敗太多，停止")
            time.sleep(1.1)                     # 官方每分鐘權重 1200，這個查詢一次 20
    print(f"完成，失敗 {fails} 個")
    return [np.array(done[a]) for a in todo if len(done.get(a, [])) >= 3]


def main():
    if "--probe" in sys.argv:
        a = http(BOARD)["leaderboardRows"][0]["ethAddress"]
        p = http(INFO, {"type": "portfolio", "user": a})
        h = np.array(parse(p))
        print([k for k, _ in p], len(h), "筆，間隔中位數（天）", np.median(np.diff(h[:, 0])) / DAY,
              pd.Timestamp(h[0, 0], unit="s"), pd.Timestamp(h[-1, 0], unit="s"))
        return
    from tools.new_ideas_study import coinbase
    hist = fetch()
    gap = np.median([np.median(np.diff(h[:, 0])) / DAY for h in hist])
    print(f"可用 {len(hist)} 個，取樣間隔中位數 {gap:.1f} 天")
    btc = coinbase("BTC-USD", "2023-06-01")
    end = btc.index[-1].timestamp() - HOLD * DAY
    starts = sorted(end - k * HOLD * DAY for k in range(40) if end - k * HOLD * DAY > pd.Timestamp("2023-09-01").timestamp())
    ck = study(hist, btc, starts)
    print("\n判定（標準事前寫死）")
    for g, ok, d in ck:
        print(f"  {'✓' if ok else '✗'} {g}：{d}")
    print("🟢 全過，但仍要等前測。" if ck and all(o for _, o, _ in ck) else "🔴 沒有全過，不值得跟單。")


if __name__ == "__main__":
    main()
