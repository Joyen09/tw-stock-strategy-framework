#!/usr/bin/env python3
"""Hyperliquid 大戶跟單：假錢前測。只讀公開資料，沒有錢包、沒有金鑰、不可能下單。

    python whale_follow.py init     # 選名單並凍結（只能做一次）
    python whale_follow.py poll     # 每 5 分鐘由 cron 執行
    python whale_follow.py report

# 設計（2026-12-23 開始前寫死）
- 大戶組 20 個：帳戶 >= 100 萬美元、近一月與歷史損益皆為正、非高頻（月成交/帳戶 <= 50 倍），取歷史獲利最高
- 對照組 20 個：同樣門檻但**不看賺賠**，固定種子隨機抽。大戶組若贏不了它，代表「挑厲害的人」沒用
- 每個錢包各給 1,000 美元假錢，按「部位/帳戶淨值」等比例跟，總槓桿最多 3 倍
- 延遲：這次看到的部位，下次（約 5 分鐘後）才用當時的中間價成交
- 成本：每次成交 0.045% 手續費 + 0.03% 滑價；資金費率按時間計入
- 名單不換。爆倉、不再交易的都留在裡面，不能事後剔除

# 通過標準（期滿 2027-02-17 才判定，中途好看不算數）
1. 大戶組整體報酬 > 0 且 > 同期直接抱 BTC
2. 大戶組整體報酬 > 對照組
3. 大戶組至少 60% 的錢包跟了有賺
4. 大戶組最大回撤 <= 25%
"""
from __future__ import annotations

import csv
import json
import os
import random
import sys
import time
import urllib.request
from pathlib import Path

INFO = "https://api.hyperliquid.xyz/info"
BOARD = "https://stats-data.hyperliquid.xyz/Mainnet/leaderboard"
DIR = Path(os.getenv("WHALE_DIR", str(Path(__file__).resolve().parents[2] / "whale_data")))
N, START_CASH, MAX_LEV = 20, 1000.0, 3.0
COST, BAND, MAINT = 0.00045 + 0.0003, 0.05, 0.03
MIN_ACCT, MAX_TURN = 1_000_000, 50
END = 1_802_822_400          # 2027-02-17 00:00 UTC


def http(url, body=None):
    req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                 headers={"Content-Type": "application/json", "User-Agent": "paper-study"})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.load(r)
        except Exception:
            if i == 2:
                raise
            time.sleep(2 * (i + 1))


def eligible(rows):
    """[(地址, 帳戶, 月損益, 歷史損益)]，只套門檻、不看賺賠。"""
    out = []
    for r in rows:
        w = {k: v for k, v in r["windowPerformances"]}
        acct = float(r["accountValue"])
        vol = float(w["month"]["vlm"])
        if acct >= MIN_ACCT and 0 < vol / acct <= MAX_TURN:
            out.append((r["ethAddress"], acct, float(w["month"]["pnl"]), float(w["allTime"]["pnl"])))
    return out


def parse_state(s):
    """回傳 (帳戶淨值, {幣: 有號名目})。"""
    pos = {}
    for a in s.get("assetPositions", []):
        p = a["position"]
        sz = float(p["szi"])
        if sz:
            pos[p["coin"]] = float(p["positionValue"]) * (1 if sz > 0 else -1)
    return float(s["marginSummary"]["accountValue"]), pos


def choose(pool, usable, rng):
    """usable(addr) -> 是否有可跟的永續部位。回傳 (大戶組, 對照組)，不重複。"""
    best = sorted((p for p in pool if p[2] > 0 and p[3] > 0), key=lambda p: -p[3])
    whales = []
    for p in best:
        if len(whales) == N:
            break
        if usable(p[0]):
            whales.append(p[0])
    rest = [p[0] for p in pool if p[0] not in whales]
    rng.shuffle(rest)
    ctrl = []
    for a in rest:
        if len(ctrl) == N:
            break
        if usable(a):
            ctrl.append(a)
    return whales, ctrl


def targets(acct, pos):
    """各幣目標槓桿（名目/淨值），總槓桿超過上限就等比例縮小。"""
    if acct <= 0:
        return {}
    w = {c: v / acct for c, v in pos.items()}
    gross = sum(abs(x) for x in w.values())
    k = min(1.0, MAX_LEV / gross) if gross else 1.0
    return {c: x * k for c, x in w.items()}


def equity(b, px):
    return b["cash"] + sum(q * px.get(c, b["last"].get(c, 0.0)) for c, q in b["pos"].items())


def step(b, px, funding, hours):
    """推進一個假錢帳戶：先計資金費，再檢查爆倉，再執行「上次」看到的目標。"""
    if b["dead"]:
        return
    for c, q in b["pos"].items():
        p = px.get(c, b["last"].get(c, 0.0))
        b["last"][c] = p
        b["cash"] -= q * p * funding.get(c, 0.0) * hours      # 費率為正：多方付、空方收
    eq = equity(b, px)
    gross = sum(abs(q * b["last"].get(c, 0.0)) for c, q in b["pos"].items())
    if eq <= MAINT * gross or eq <= 0:
        b.update(dead=True, cash=max(eq, 0.0), pos={}, pending=None)
        return
    t = b["pending"]
    if t is None:
        return
    for c in set(t) | set(b["pos"]):
        p = px.get(c)
        if not p:
            continue                                          # 沒報價（下架）就先不動
        cur = b["pos"].get(c, 0.0) * p
        want = t.get(c, 0.0) * eq
        if abs(want - cur) < BAND * eq and want != 0:
            continue                                          # 小幅飄移不追，省手續費
        d = want - cur
        if abs(d) < 1e-9:
            b["pos"].pop(c, None)
            continue
        b["cash"] -= d + abs(d) * COST
        b["trades"] += 1
        b["pos"][c] = want / p
        b["last"][c] = p
        if want == 0:
            b["pos"].pop(c)


def market():
    meta, ctx = http(INFO, {"type": "metaAndAssetCtxs"})
    px, fund = {}, {}
    for u, c in zip(meta["universe"], ctx):
        p = c.get("midPx") or c.get("markPx")
        if p:
            px[u["name"]], fund[u["name"]] = float(p), float(c.get("funding") or 0)
    return px, fund


def save(st):
    tmp = DIR / "state.json.tmp"
    tmp.write_text(json.dumps(st))
    tmp.replace(DIR / "state.json")


def init():
    DIR.mkdir(parents=True, exist_ok=True)
    if (DIR / "state.json").exists():
        sys.exit("名單已凍結，不能重選")
    pool = eligible(http(BOARD)["leaderboardRows"])
    print(f"符合門檻 {len(pool)} 個錢包")

    def usable(a):
        time.sleep(0.15)
        acct, pos = parse_state(http(INFO, {"type": "clearinghouseState", "user": a}))
        return acct >= MIN_ACCT / 2 and bool(pos)

    whales, ctrl = choose(pool, usable, random.Random(20261223))
    px, _ = market()
    new = lambda g: {"group": g, "cash": START_CASH, "pos": {}, "last": {}, "pending": None, "dead": False, "trades": 0}
    save({"t0": time.time(), "t": time.time(), "btc0": px["BTC"],
          "books": {**{a: new("whale") for a in whales}, **{a: new("control") for a in ctrl}}})
    print(f"大戶組 {len(whales)}、對照組 {len(ctrl)}，已凍結；BTC {px['BTC']:,.0f}")


def poll():
    st = json.loads((DIR / "state.json").read_text())
    now = time.time()
    if now > END:
        return
    px, fund = market()
    hours = (now - st["t"]) / 3600
    err = 0
    for a, b in st["books"].items():
        step(b, px, fund, hours)
        if b["dead"]:
            continue
        try:
            b["pending"] = targets(*parse_state(http(INFO, {"type": "clearinghouseState", "user": a})))
        except Exception:
            err += 1                                          # 這次讀不到就沿用上次目標
        time.sleep(0.05)
    st["t"] = now
    save(st)
    f = DIR / "equity.csv"
    fresh = not f.exists()
    with f.open("a", newline="") as h:
        w = csv.writer(h)
        if fresh:
            w.writerow(["t", "btc", "err", *st["books"]])
        w.writerow([int(now), px["BTC"], err, *[round(equity(b, px), 2) for b in st["books"].values()]])


def report():
    st = json.loads((DIR / "state.json").read_text())
    rows = list(csv.reader((DIR / "equity.csv").open()))
    head, body = rows[0][3:], rows[1:]
    if not body:
        sys.exit("還沒有資料")
    print(f"已跑 {(st['t'] - st['t0']) / 86400:.1f} 天、{len(body)} 次；最近一次 {(time.time() - st['t']) / 60:.0f} 分鐘前")
    btc = float(body[-1][1]) / st["btc0"] - 1
    res = {}
    for g, name in (("whale", "大戶組"), ("control", "對照組")):
        ix = [i for i, a in enumerate(head) if st["books"][a]["group"] == g]
        curve = [sum(float(r[3 + i]) for i in ix) / (START_CASH * len(ix)) for r in body]
        peak, dd = 1.0, 0.0
        for v in curve:
            peak = max(peak, v)
            dd = min(dd, v / peak - 1)
        last = [float(body[-1][3 + i]) for i in ix]
        win = sum(v > START_CASH for v in last) / len(ix)
        res[g] = (curve[-1] - 1, dd, win)
        bk = [st["books"][head[i]] for i in ix]
        print(f"  {name}：{curve[-1] - 1:+.2%}｜最大回撤 {dd:.1%}｜賺錢的錢包 {win:.0%}｜"
              f"成交 {sum(b['trades'] for b in bk)} 次｜爆倉 {sum(b['dead'] for b in bk)} 個")
    print(f"  直接抱 BTC：{btc:+.2%}")
    if time.time() < END:
        print("  尚未期滿（2027-02-17），數字只供參考、不判定")
        return
    w, c = res["whale"], res["control"]
    for n, ok in (("1 賺錢且贏 BTC", w[0] > max(0, btc)), ("2 贏對照組", w[0] > c[0]),
                  ("3 六成錢包有賺", w[2] >= 0.6), ("4 回撤 <= 25%", w[1] >= -0.25)):
        print(f"  {'✓' if ok else '✗'} {n}")


if __name__ == "__main__":
    {"init": init, "poll": poll, "report": report}[sys.argv[1]]()
