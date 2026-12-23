import numpy as np
import pandas as pd
import pytest

from tools.crypto import whale_persistence as wp

D = wp.DAY
T0 = pd.Timestamp("2024-01-01").timestamp()


def hist(rets, av0=2e6, n=100):
    t = T0 + np.arange(n) * 7 * D
    av, pnl = [av0], [0.0]
    for r in rets[:n - 1]:
        pnl.append(pnl[-1] + av[-1] * r)
        av.append(max(av[-1] * (1 + r), 1e6))        # 多的部分視為入金，不該影響報酬
    return np.column_stack([t, av, pnl])


def test_return_ignores_deposits_and_clips():
    h = np.array([[0, 100, 0], [1, 1000, 10], [2, 1000, 110], [3, 0, -5000]], float)
    assert wp.ret(h, 0, 2) == pytest.approx(1.1 * 1.1 - 1)
    assert wp.ret(h, 0, 3) == -1.0 and wp.ret(h, 2, 2) == 0.0


def test_selection_uses_only_past():
    r = np.random.default_rng(0)
    a = [hist(r.normal(0, .03, 99)) for _ in range(60)]
    b = [h.copy() for h in a]
    T = T0 + 300 * D
    for h in b:
        h[h[:, 0] > T, 2] += 1e9
    x, y = wp.window(a, T), wp.window(b, T)
    np.testing.assert_allclose(x[:, :3], y[:, :3])
    assert (wp.pick(x) == wp.pick(y)).all()


def test_blown_up_account_counts_as_loss():
    h = hist([0.01] * 99)
    T = T0 + 350 * D
    k = int(np.searchsorted(h[:, 0], T, side="right"))
    h = h[:k + 1].copy()
    h[-1, 1:] = [0, h[-2, 2] - 1e8]
    assert wp.window([h], T)[0, 3] == -1.0           # 之後沒有資料也要算進來


def _run(skill):
    r = np.random.default_rng(1)
    hs = [hist(r.normal(s, .03, 99)) for s in r.normal(0, skill, 200)]
    btc = pd.Series(1.0, index=pd.date_range("2023-12-01", "2026-06-01"))
    return wp.study(hs, btc, [T0 + (100 + 56 * k) * D for k in range(9)])


def test_detects_skill_and_rejects_luck():
    assert all(ok for _, ok, _ in _run(0.02))
    assert not all(ok for _, ok, _ in _run(0.0))


def test_parse_prefers_perp():
    s = lambda v: {"accountValueHistory": [[1000, str(v)]], "pnlHistory": [[1000, "5"]], "vlm": "0"}
    assert wp.parse([["allTime", s(1)], ["perpAllTime", s(2)]]) == [[1.0, 2.0, 5.0]]
