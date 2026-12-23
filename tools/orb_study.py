#!/usr/bin/env python3
"""ORB（開盤 15 分鐘區間突破）當沖，扣掉成本後有沒有優勢？

規則整理自 Threads @ian._.02_19 的公開貼文；他沒講清楚的地方由我們補上（標 ★）。

  選股 ★ tw50+mid100 中，前一日收盤 20~100 元（10 萬資金才買得起整張）、5 日均成交金額 >= 3 億、
         前一日收紅，取「前一日量 / 20 日均量」最高的 8 檔。只用前一日以前的資料
  進場   9:15 前只觀察。1 分 K 收盤站上區間高點後，回測到高點附近（★0.3% 內）量縮、收盤沒跌破
         → 下一根開盤買。追價不超過高點 ★+1%，★11:00 後不進場，每檔一天一次
  停損   區間低點，最多 3.5%；停利 1R；★13:20 沒出場就平倉
  資金   10 萬、單筆風險 2%、同時持有不超過資金、連虧 2 筆當天停手

成本：手續費 0.1425%x0.28（單筆最低 20 元）、當沖稅 0.15%、進出各滑價 1 檔。
同一根 K 同時碰到停損與停利時算停損。只做多。

# 通過標準（PRE-REGISTERED，2026-12-23 看到任何分 K 之前寫死，不可修改）
1. 訊號至少 300 筆
2. 每筆淨報酬平均 > 0，且以「天」為單位的 t 值 >= 2（同一天的單會一起漲跌，不能當獨立樣本）
3. 每筆淨報酬高於對照組「同一批候選股 9:16 買、13:20 賣」
4. 各年度中最多一年平均為負
5. 10 萬帳戶期末獲利，且最大回撤 <= 15%
6. 滑價加倍（2 檔）後平均仍 > 0
7. 鄰近參數（區間 10/15/20 分 x 停利 1/1.5/2R）9 組至少 6 組平均 > 0

已知限制：股池是現在的成分股；沒有五檔深度，漲停鎖死與流動性只能近似；
1 分 K 看不到分鐘內的先後順序。

只查行情，不啟用憑證、不下單。用法：
    python tools/orb_study.py --probe           # 只測歷史能回溯多久
    nohup python -u tools/orb_study.py > orb.log 2>&1 &
"""
from __future__ import annotations

import argparse
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import numpy as np
import pandas as pd

from src.broker import fees

START = "2022-01-01"
PICKS, CAPITAL, RISK, DISC = 8, 100_000, 0.02, 0.28
MAX_STOP, NEAR, CHASE = 0.035, 0.003, 0.01
OPEN_MIN, LAST_ENTRY, FLAT = 9 * 60, 11 * 60, 13 * 60 + 20
KB = Path("data_cache/kb")
RESERVE_BYTES = 200_000_000        # 當日流量剩這麼多就停，不把額度用光


def tick(p):
    return 0.01 if p < 10 else 0.05 if p < 50 else 0.1 if p < 100 else 0.5 if p < 500 else 1.0


def pick(daily: dict, start, end) -> pd.DataFrame:
    """每日候選股。所有條件都 shift(1)：第 t 天的名單只用 t-1 以前的資料。"""
    rows = []
    for s, d in daily.items():
        c, v = d["close"], d["volume"]
        f = pd.DataFrame({"sym": s, "prev": c, "turn": (c * v).rolling(5).mean(),
                          "up": c > c.shift(1), "surge": v / v.rolling(20).mean()}).shift(1)
        f["sym"] = s
        rows.append(f.loc[start:end])
    a = pd.concat(rows).dropna()
    a = a[(a.prev >= 20) & (a.prev <= 100) & (a.turn >= 3e8) & a.up.astype(bool)]
    a.index.name = "date"
    return (a.reset_index().sort_values(["date", "surge", "sym"], ascending=[True, False, True])
            .groupby("date").head(PICKS).reset_index(drop=True))


def net(buy, sell, lots=1):
    """整張當沖淨利（元）。"""
    b, s = buy * 1000 * lots, sell * 1000 * lots
    return fees.sell_proceeds(s, DISC, day_trade=True) - fees.buy_cost(b, DISC)


def trade(k, prev, orb=15, target=1.0, slip=1, managed=True):
    """k: [分鐘, 開, 高, 低, 收, 量]；分鐘是該根「結束」時間（9:01 = 第一分鐘）。

    回傳 (進場分鐘, 進場價, 出場分鐘, 出場價, 停損價) 或 None。
    """
    m = k[:, 0]
    r = k[m <= OPEN_MIN + orb]
    if len(r) < orb // 2:
        return None
    hi, lo, vavg = r[:, 2].max(), r[:, 3].min(), r[:, 5].mean()
    broke, i0 = False, None
    for i in range(len(r), len(k) - 1):
        if m[i] >= LAST_ENTRY:
            return None
        _, _, _, low, close, vol = k[i]
        if not broke:
            broke = close > hi
        elif close < hi:
            broke = False
        elif low <= hi * (1 + NEAR) and vol < vavg:
            i0 = i + 1
            break
    if i0 is None:
        return None
    e = k[i0, 1] + slip * tick(k[i0, 1])
    if e > hi * (1 + CHASE) or e >= prev * 1.095:
        return None
    stop = max(lo, e * (1 - MAX_STOP))
    if stop >= e:
        return None
    tp = e + target * (e - stop)
    for i in range(i0, len(k)):
        t, o, h, low, c, _ = k[i]
        if managed and low <= stop:
            x = min(stop, o) if i > i0 else stop
            return m[i0], e, t, x - slip * tick(x), stop
        if managed and h >= tp:
            return m[i0], e, t, tp, stop            # 停利是限價單，不加滑價
        if t >= FLAT or i == len(k) - 1:
            return m[i0], e, t, c - slip * tick(c), stop


def control(k, slip=1):
    a = k[k[:, 0] > OPEN_MIN + 15]
    if len(a) < 30:
        return None
    b = a[a[:, 0] <= FLAT]
    e, x = b[0, 1], b[-1, 4]
    return e + slip * tick(e), x - slip * tick(x)


def signals(data, picks, **kw):
    out = []
    for r in picks.itertuples():
        k = data.get((r.sym, r.date))
        if k is None or len(k) < 60:
            continue
        t = trade(k, r.prev, **kw)
        if t:
            out.append((r.date, r.sym, *t, net(t[1], t[3]) / (t[1] * 1000)))
    return pd.DataFrame(out, columns=["date", "sym", "tin", "e", "tout", "x", "stop", "net"])


def account(sig):
    """10 萬帳戶：依進場時間先後，受資金、單筆風險、連虧 2 筆停手限制。回傳每日淨值與逐筆。"""
    eq, curve, log = float(CAPITAL), {}, []
    for d, g in sig.sort_values(["date", "tin", "sym"]).groupby("date"):
        live, done = [], []
        for r in g.itertuples():
            done += [q for q in live if q[0] < r.tin]
            live = [q for q in live if q[0] >= r.tin]
            losses = 0
            for q in sorted(done):
                losses = losses + 1 if q[1] < 0 else 0
                if losses >= 2:
                    break
            if losses >= 2:
                break
            free = eq - sum(q[2] for q in live)
            lots = int(min(free // (r.e * 1000), eq * RISK // ((r.e - r.stop) * 1000)))
            if lots < 1:
                continue
            p = net(r.e, r.x, lots)
            live.append((r.tout, p, r.e * 1000 * lots))
            log.append((d, r.sym, lots, p))
        eq += sum(q[1] for q in done + live)
        curve[d] = eq
    return pd.Series(curve), pd.DataFrame(log, columns=["date", "sym", "lots", "pnl"])


def day_t(s: pd.DataFrame):
    x = s.groupby("date")["net"].mean()
    return float(x.mean() / x.std(ddof=1) * len(x) ** 0.5) if len(x) > 2 and x.std() else 0.0


def report(data, picks):
    s = signals(data, picks)
    if s.empty:
        print("沒有任何訊號")
        return []
    ctl = []
    for r in picks.itertuples():
        k = data.get((r.sym, r.date))
        c = control(k) if k is not None and len(k) >= 60 else None
        if c:
            ctl.append((r.date, net(*c) / (c[0] * 1000)))
    ctl = pd.DataFrame(ctl, columns=["date", "net"])
    hold = signals(data, picks, managed=False)
    gross = (s.x / s.e - 1).mean()
    print(f"\n候選 {len(ctl)} 檔次、訊號 {len(s)} 筆（{s.date.min():%Y-%m-%d} ~ {s.date.max():%Y-%m-%d}）")
    print(f"  ORB：勝率 {(s.net > 0).mean():.1%}｜每筆淨報酬 {s.net.mean():+.3%}（未扣手續費與稅 {gross:+.3%}）"
          f"｜t = {day_t(s):.2f}")
    print(f"  對照 同批候選 9:16 買 13:20 賣：{ctl.net.mean():+.3%}｜勝率 {(ctl.net > 0).mean():.1%}")
    print(f"  對照 同樣進場、不設停損停利抱到 13:20：{hold.net.mean():+.3%}")
    yr = s.groupby(s.date.dt.year)["net"].agg(["count", "mean", lambda x: (x > 0).mean()])
    for y, r in yr.iterrows():
        print(f"    {y}：{int(r.iloc[0]):>5} 筆  {r.iloc[1]:+.3%}  勝率 {r.iloc[2]:.0%}")
    curve, log = account(s)
    dd = float((curve / np.maximum(curve.cummax(), CAPITAL) - 1).min())
    print(f"  10 萬帳戶：實際成交 {len(log)} 筆 → 期末 {curve.iloc[-1]:,.0f} 元、最大回撤 {dd:.1%}")
    s2 = signals(data, picks, slip=2)
    print(f"  滑價 2 檔：{s2.net.mean():+.3%}")
    grid = 0
    print("  鄰近參數（每筆淨報酬）  停利1R   1.5R     2R")
    for orb in (10, 15, 20):
        row = [signals(data, picks, orb=orb, target=t).net.mean() for t in (1.0, 1.5, 2.0)]
        grid += sum(x > 0 for x in row)
        print(f"    區間 {orb} 分          " + " ".join(f"{x:+.3%}" for x in row), flush=True)
    neg = int((yr["mean"] < 0).sum())
    return [
        ("1 樣本數", len(s) >= 300, f"{len(s)} 筆"),
        ("2 平均為正且顯著", s.net.mean() > 0 and day_t(s) >= 2, f"{s.net.mean():+.3%}，t={day_t(s):.2f}"),
        ("3 贏對照組", s.net.mean() > ctl.net.mean(), f"{s.net.mean():+.3%} vs {ctl.net.mean():+.3%}"),
        ("4 年度穩定", neg <= 1, f"{neg} 年為負"),
        ("5 帳戶獲利且回撤可控", curve.iloc[-1] > CAPITAL and dd >= -0.15, f"{curve.iloc[-1]:,.0f} 元、{dd:.1%}"),
        ("6 滑價加倍仍正", s2.net.mean() > 0, f"{s2.net.mean():+.3%}"),
        ("7 參數不敏感", grid >= 6, f"9 組有 {grid} 組為正"),
    ]


def login():
    import shioaji as sj
    api = sj.Shioaji(simulation=True)            # 模擬環境、不啟用憑證：技術上就下不了真單
    api.login(api_key=os.environ["SHIOAJI_API_KEY"], secret_key=os.environ["SHIOAJI_SECRET_KEY"])
    return api


def to_array(kb):
    ts = pd.to_datetime(list(kb.ts))
    if not len(ts):
        return np.empty((0, 6))
    return np.column_stack([ts.hour * 60 + ts.minute, kb.Open, kb.High, kb.Low, kb.Close, kb.Volume]).astype(float)


def _contract(api, sym):
    try:
        return api.Contracts.Stocks[sym]
    except KeyError:
        return None


def fetch(api, picks):
    KB.mkdir(parents=True, exist_ok=True)
    todo = [(r.sym, r.date) for r in picks.itertuples()
            if not (KB / f"{r.sym}_{r.date:%Y%m%d}.npy").exists()]
    print(f"要抓 {len(todo)} 個股日的分 K", flush=True)
    # 已下市的股票永豐沒有合約、抓不到歷史分 K，只能整檔排除（會列出來，不靜默）
    known = {x: _contract(api, x) for x in {q for q, _ in todo}}
    gone = sorted(x for x, c in known.items() if c is None)
    if gone:
        print(f"  查無合約、排除：{','.join(gone)}（{sum(q in gone for q, _ in todo)} 個股日）", flush=True)
        todo = [q for q in todo if q[0] not in gone]
    t0, fails = time.time(), 0
    for i, (s, d) in enumerate(todo):
        if i % 200 == 0:
            left = api.usage().remaining_bytes
            print(f"  {i}/{len(todo)}  已用 {time.time() - t0:.0f} 秒、當日流量剩 {left / 1e6:.0f} MB", flush=True)
            if left < RESERVE_BYTES:
                print("  流量快到預留線，停止下載（明天重跑會接續）")
                return False
        day = f"{d:%Y-%m-%d}"
        try:
            a = to_array(api.kbars(known[s], start=day, end=day))
        except Exception as e:
            fails += 1
            print(f"  {s} {day} 失敗：{type(e).__name__}", flush=True)
            if fails > 20:
                raise SystemExit("失敗太多次，停止")
            time.sleep(5)
            continue
        np.save(KB / f"{s}_{d:%Y%m%d}.npy", a)
        time.sleep(0.12)                          # 官方上限 5 秒 50 次，只用一部分
    return True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", action="store_true")
    args = ap.parse_args()
    if args.probe:
        api = login()
        print("流量：", api.usage())
        for d in ("2020-03-02", "2021-01-05", "2022-01-05", "2024-01-05", "2026-12-22"):
            t = time.time()
            a = to_array(api.kbars(api.Contracts.Stocks["2352"], start=d, end=d))
            print(d, a.shape, a[:1].tolist(), a[-1:].tolist(), f"{time.time() - t:.2f}s")
        print("流量：", api.usage())
        api.logout()
        return 0

    from src.data.cache import DiskCachingProvider
    from src.data.finmind import FinMindProvider
    from src.data.universe import MID100, TW50
    from tools.macro_liquid_study import FETCH_START
    end = pd.Timestamp.today()
    prov = DiskCachingProvider(FinMindProvider())
    daily = {s: prov.history(s, FETCH_START, f"{end:%Y-%m-%d}").loc["2021-10-01":] for s in TW50 + MID100}
    picks = pick(daily, START, end - pd.Timedelta(days=1))
    print(f"候選 {len(picks)} 個股日、{picks.date.nunique()} 天、{picks.sym.nunique()} 檔")
    api = login()
    try:
        full = fetch(api, picks)
    finally:
        api.logout()
    data = {}
    for r in picks.itertuples():
        p = KB / f"{r.sym}_{r.date:%Y%m%d}.npy"
        if p.exists():
            data[(r.sym, r.date)] = np.load(p)
    print(f"載入 {len(data)} 個股日，其中空白 {sum(len(v) < 60 for v in data.values())} 個")
    if not full:
        print("⚠️ 資料還沒抓完，不判定")
        return 1
    checks = report(data, picks)
    print("\n判定（標準事前寫死）")
    for g, ok, d in checks:
        print(f"  {'✓' if ok else '✗'} {g}：{d}")
    print("🟢 全過，值得做即時通知的假錢測試。" if checks and all(o for _, o, _ in checks)
          else "🔴 沒有全過，不做即時通知。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
