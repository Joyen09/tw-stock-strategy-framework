"""配股/分割/減資的價格還原。獨立成檔讓引擎、實盤、策略共用同一套。"""
from __future__ import annotations

import pandas as pd


def split_factor(close: pd.Series) -> pd.Series:
    """每日還原係數（最新一天=1）。

    台股單日漲跌幅上限 10%，收盤對收盤超過這個範圍必然不是正常交易造成的。
    一般現金股利不動，與 TAIEX（價格指數）同基準。
    """
    ratio = close / close.shift(1)
    mech = ratio.where((ratio < 0.89) | (ratio > 1.115), 1.0).fillna(1.0)
    # 第 t 天發生的跳空，要乘到 t 之前的所有價格上
    return mech[::-1].cumprod()[::-1].shift(-1).fillna(1.0)


def adjust_splits(close: pd.Series) -> pd.Series:
    return close * split_factor(close)


def adjust_ohlcv(df: pd.DataFrame) -> pd.DataFrame:
    """整張日 K 還原；最新價不變，成交量反向調整（成交金額不變）。"""
    if df.empty:
        return df
    k = split_factor(df["close"])
    if (k == 1.0).all():
        return df
    out = df.copy()
    for c in ("open", "high", "low", "close"):
        out[c] = df[c] * k
    out["volume"] = df["volume"] / k
    return out
