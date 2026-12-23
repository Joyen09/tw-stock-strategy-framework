#!/usr/bin/env python3
"""模擬盤稽核：拿真實日 K 逐筆對成交，回答「為什麼賺不到錢」。唯讀，不改帳戶檔。

1. 成交價是哪一天的價格？（掃描在 14:00，當日收盤可能還沒進資料源）
2. 改成「訊號隔天開盤成交」，損益差多少
3. 持有天數 vs 損益；交易成本佔多少
4. 分割造成的假虧損：把持有期間的分割還原後，真實損益是多少

用法： .venv/bin/python tools/paper_audit.py --dir ~/stock
"""
from __future__ import annotations

import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pandas as pd

from src.broker import fees
from src.data.adjust import split_factor

ACCOUNTS = [("lynch", "paper_account.json"), ("livermore", "paper_livermore.json"),
            ("lynch-mid100", "paper_lynch_mid100.json")]


def round_trips(trades):
    """回傳 [(buy, sell)]；買進早於紀錄起點的 buy 為 None。"""
    opened, out = {}, []
    for t in trades:
        if t["side"] == "BUY":
            opened[t["symbol"]] = t
        elif t["side"] == "SELL":
            out.append((opened.pop(t["symbol"], None), t))
    return out


def which_day(df, date, price, tol=1e-4):
    """成交價等於哪天的收盤：'當日' / '前一交易日' / 都不是。"""
    past = df["close"].loc[:date]
    today = len(past) and past.index[-1] == pd.Timestamp(date)
    if today and abs(past.iloc[-1] / price - 1) < tol:
        return "當日"
    prev = past.iloc[:-1] if today else past
    if len(prev) and abs(prev.iloc[-1] / price - 1) < tol:
        return "前一日"
    return "其他"


def next_open(df, date):
    after = df.loc[df.index > pd.Timestamp(date)]
    return float(after["open"].iloc[0]) if len(after) else None


def cost(t):
    amt = t["shares"] * t["price"]
    return (fees.buy_cost(amt) - amt) if t["side"] == "BUY" else amt - fees.sell_proceeds(amt)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dir", default=".")
    args = ap.parse_args()
    import main as cli
    cli._load_dotenv()
    from src.data.cache import DiskCachingProvider
    from src.data.finmind import FinMindProvider
    from tools.macro_liquid_study import FETCH_START
    end = pd.Timestamp.today().strftime("%Y-%m-%d")
    prov = DiskCachingProvider(FinMindProvider())

    fills, trips, total_cost, slip = {}, [], 0.0, 0.0
    for name, fn in ACCOUNTS:
        d = json.load(open(os.path.join(os.path.expanduser(args.dir), fn), encoding="utf-8"))
        for t in d["trades"]:
            if t["side"] not in ("BUY", "SELL"):
                continue
            df = prov.history(t["symbol"], FETCH_START, end)
            k = which_day(df, t["date"], t["price"])
            fills[k] = fills.get(k, 0) + 1
            total_cost += cost(t)
            c = df["close"].loc[:t["date"]]
            o = next_open(df, t["date"])
            if o:
                slip += (o - t["price"]) * t["shares"] * (-1 if t["side"] == "BUY" else 1)
            print(f"{name:<13}{t['date']} {t['symbol']} {t['side']:<4} 成交 {t['price']:>8.1f}｜"
                  f"前日 {c.iloc[-2]:>8.1f} 當日 {c.iloc[-1]:>8.1f} 隔日開盤 {o or float('nan'):>8.1f}  {k}")
        for b, s in round_trips(d["trades"]):
            if b is None:
                trips.append((name, s["symbol"], None, s.get("realized", 0.0), None))
                continue
            df = prov.history(s["symbol"], FETCH_START, end)
            days = int(((df.index > b["date"]) & (df.index <= s["date"])).sum())
            k = split_factor(df["close"].loc[:s["date"]])
            f = float(k.asof(pd.Timestamp(b["date"])))
            true = None
            if abs(f - 1) > 0.05 and b["shares"] == s["shares"]:      # 持有期間有分割而股數沒變
                true = fees.sell_proceeds(b["shares"] / f * s["price"]) - b["shares"] * b["price"]
            trips.append((name, s["symbol"], days, s.get("realized", 0.0), true))

    print("\n成交價落在哪天的收盤：", fills)
    print(f"交易成本合計 {total_cost:,.0f} 元")
    print(f"若全部改成隔日開盤成交，損益變動 {slip:+,.0f} 元（分割日附近會失真）")
    print("\n已平倉（持有交易日數、實現損益）")
    for name, sym, days, r, true in trips:
        extra = f"   ← 分割未還原，真實約 {true:+,.0f}" if true is not None else ""
        print(f"  {name:<13}{sym}  {'?' if days is None else days:>4} 天 {r:>+9,.0f}{extra}")
    for tag, sel in (("<=10 天", [x for x in trips if x[2] is not None and x[2] <= 10]),
                     (">10 天", [x for x in trips if x[2] is not None and x[2] > 10]),
                     ("買進早於紀錄", [x for x in trips if x[2] is None])):
        print(f"  {tag}：{len(sel)} 筆，賺 {sum(x[3] > 0 for x in sel)} 筆，合計 {sum(x[3] for x in sel):+,.0f}")


if __name__ == "__main__":
    sys.exit(main() or 0)
