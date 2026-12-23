import numpy as np
import pandas as pd
import pytest

from tools.orb_study import account, net, pick, report, trade


def bars(after, orb_hi=50.0, orb_lo=49.0):
    """前 15 根區間 49~50、量 100；之後每根 (開,高,低,收,量)。補到 13:25。"""
    k = [[540 + i, 49.5, orb_hi, orb_lo, 49.5, 100] for i in range(1, 16)]
    for j, b in enumerate(after):
        k.append([556 + j, *b])
    last = k[-1][4]
    for m in range(int(k[-1][0]) + 1, 806):
        k.append([m, last, last, last, last, 10])
    return np.array(k, float)


BREAK, RETEST = (50, 50.3, 50, 50.2, 300), (50.2, 50.2, 50.05, 50.1, 50)


def test_enters_after_retest_and_takes_profit():
    t = trade(bars([BREAK, RETEST, (50.1, 50.2, 50.1, 50.2, 50), (50.2, 52, 50.2, 52, 50)]), 48)
    assert t[0] == 558 and t[1] == pytest.approx(50.2)              # 下一根開盤 + 1 檔 (0.1)
    assert t[4] == pytest.approx(49.0) and t[3] == pytest.approx(51.4) and t[2] == 559


def test_no_entry_without_retest_or_when_broken():
    assert trade(bars([BREAK, (50.3, 52, 50.3, 52, 300)]), 48) is None
    assert trade(bars([BREAK, (50, 50, 49.5, 49.6, 50)]), 48) is None
    heavy = (50.2, 50.2, 50.05, 50.1, 500)                          # 回測但沒量縮，之後跌破
    assert trade(bars([BREAK, heavy, (50, 50, 49.5, 49.6, 50)]), 48) is None


def test_stop_first_when_both_hit_and_gap_stop():
    t = trade(bars([BREAK, RETEST, (50.1, 50.2, 50.1, 50.2, 50), (50.2, 53, 48, 50, 50)]), 48)
    assert t[3] == pytest.approx(48.95)                             # 停損優先，再滑 1 檔
    t = trade(bars([BREAK, RETEST, (50.1, 50.2, 50.1, 50.2, 50), (48, 48, 47, 47, 50)]), 48)
    assert t[3] == pytest.approx(47.95)                             # 跳空跌破：用開盤價，不是停損價


def test_flat_by_1320_and_stop_cap():
    t = trade(bars([BREAK, RETEST]), 48)
    assert t[2] == 800
    t = trade(bars([BREAK, RETEST], orb_lo=45.0), 48)
    assert t[4] == pytest.approx(t[1] * 0.965)


def test_costs():
    assert net(46.2, 47.7) == pytest.approx(1297, abs=110)          # 他的合勤控：對帳單 +1,297（折數不同）
    assert net(50, 50) < -100


def test_pick_uses_only_past():
    idx = pd.bdate_range("2024-01-01", periods=60)
    r = np.random.default_rng(0)
    d = {str(i): pd.DataFrame({"close": 50 + np.cumsum(r.normal(0, 0.5, 60)),
                               "volume": r.uniform(1e7, 3e7, 60)}, index=idx) for i in range(20)}
    a = pick(d, idx[30], idx[45])
    cut = {k: v.iloc[:46].copy() for k, v in d.items()}
    for v in cut.values():
        v.iloc[45] = [99.0, 9e9]                                    # 當天的值亂改也不該影響當天名單
    pd.testing.assert_frame_equal(a, pick(cut, idx[30], idx[45]))
    assert a.groupby("date").size().max() <= 8


def test_account_respects_cash_and_two_loss_rule():
    d = pd.Timestamp("2024-01-02")
    f = lambda sym, tin, tout, x: (d, sym, tin, 60.0, tout, x, 59.0, 0.0)
    cols = ["date", "sym", "tin", "e", "tout", "x", "stop", "net"]
    _, log = account(pd.DataFrame([f("a", 560, 700, 61), f("b", 570, 700, 61)], columns=cols))
    assert log.sym.tolist() == ["a"]                                 # 10 萬只夠一張 6 萬
    s = pd.DataFrame([f("a", 560, 565, 59), f("b", 570, 575, 59), f("c", 580, 585, 61)], columns=cols)
    assert account(s)[1].sym.tolist() == ["a", "b"]                  # 連虧 2 筆停手


def test_random_walk_has_no_edge():
    r = np.random.default_rng(1)
    data, rows = {}, []
    for d in pd.bdate_range("2023-01-02", periods=150):
        for s in "abcd":
            c = 50 * np.exp(np.cumsum(r.normal(0, 0.0012, 265)))
            o = np.concatenate([[50], c[:-1]])
            w = np.abs(r.normal(0, 0.0005, (2, 265)))
            data[(s, d)] = np.column_stack([np.arange(541, 806), o, np.maximum(o, c) * (1 + w[0]),
                                            np.minimum(o, c) * (1 - w[1]), c, r.uniform(1, 100, 265)])
            rows.append((d, s, 50.0))
    checks = report(data, pd.DataFrame(rows, columns=["date", "sym", "prev"]))
    assert not all(ok for _, ok, _ in checks) and not checks[1][1]


def test_fetch_skips_delisted(tmp_path, monkeypatch):
    from types import SimpleNamespace as N
    from tools import orb_study as o
    monkeypatch.setattr(o, "KB", tmp_path)
    monkeypatch.setattr(o.time, "sleep", lambda s: None)
    kb = N(ts=[pd.Timestamp("2024-01-02 09:01").value], Open=[1], High=[1], Low=[1], Close=[1], Volume=[1])
    api = N(Contracts=N(Stocks={"2352": 1}), usage=lambda: N(remaining_bytes=9e9), kbars=lambda c, start, end: kb)
    d = pd.date_range("2024-01-02", periods=30)
    p = pd.DataFrame({"sym": ["2809"] * 30 + ["2352"] * 30, "date": list(d) * 2})
    assert o.fetch(api, p) and len(list(tmp_path.iterdir())) == 30
