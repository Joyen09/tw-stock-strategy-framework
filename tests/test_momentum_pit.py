import numpy as np
import pandas as pd

from tools.momentum_pit_study import candidates, eligible, equal, momentum, quiet, study

IX = pd.bdate_range("2014-01-01", periods=900)


def rw(n=60, seed=1):
    r = np.random.default_rng(seed)
    c = pd.DataFrame(50 * np.exp(np.cumsum(r.normal(0, .02, (900, n)), axis=0)), index=IX, columns=[str(i) for i in range(n)])
    return c, pd.DataFrame(r.lognormal(10, 1, (900, n)), index=IX, columns=c.columns)


def test_no_lookahead():
    c, a = rw()
    c2, a2 = c.copy(), a.copy()
    c2.iloc[600:] *= 5
    a2.iloc[600:, :5] *= 1e6
    e, e2 = eligible(c, a, 20), eligible(c2, a2, 20)
    pd.testing.assert_frame_equal(e.iloc[:600], e2.iloc[:600])
    pd.testing.assert_frame_equal(momentum(c, e, n=5).iloc[:600], momentum(c2, e2, n=5).iloc[:600])


def test_new_and_delisted_stocks():
    c, a = rw()
    a["0"] = a["1"] = 1e12
    c.loc[IX[:300], "0"] = np.nan          # 第 300 天才上市
    c.loc[IX[500:], "1"] = np.nan          # 第 500 天下市
    a = a.where(c.notna())
    e = eligible(c, a, 20)
    assert not e["0"].iloc[:420].any() and e["0"].iloc[420]
    assert e["1"].iloc[499] and not e["1"].iloc[505:].any()
    assert e.iloc[600].sum() == 20 and abs(equal(e).iloc[600].sum() - 1) < 1e-9


def test_momentum_only_from_list():
    c, a = rw()
    e = eligible(c, a, 20)
    w = momentum(c, e, n=5)
    assert not (w[~e] > 0).any().any() and abs(w.iloc[-1].sum() - 1) < 1e-9


def test_quiet_hours_protect_bot():
    t = lambda x: pd.Timestamp(f"2026-12-25 {x}")
    assert quiet(t("12:55")) and quiet(t("14:00")) and quiet(t("15:39"))
    assert not quiet(t("12:54")) and not quiet(t("15:40"))


def test_candidates_include_delisted():
    i = pd.DataFrame({"stock_id": ["2330", "0050", "1111", "5555"], "type": ["twse", "twse", "emerging", "tpex"]})
    d = pd.DataFrame({"stock_id": ["9188", "9915", "911609"], "date": ["2022-03-18", "2008-03-01", "2015-06-17"]})
    assert candidates(i, d) == ["2330", "5555", "9188"]


def test_noise_fails():
    c, a = rw(400, 7)
    ck = study(c.shift(1).fillna(50.0), c, a, c.mean(axis=1), "2015-01-01")
    assert not all(k for _, k, _ in ck)
