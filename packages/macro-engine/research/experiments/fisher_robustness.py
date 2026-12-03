#!/usr/bin/env python3
"""fisher_robustness.py - tests of cockpit regime labels against forward gold returns.

MODE fisher (default): does the "real yields falling, breakevens flat" state
predict next-period gold returns, or did 11 lucky months produce +10.4%?
  1. Permutation test on the post-warm-up sample.
  2. Robustness: all 21 sampling offsets, one-day signal lag, trailing-gold
     momentum control, hawkish/neutral groups, sub-periods.

MODE quantpedia: the joint gold x Treasury momentum regime from Quantpedia's
"Cross-Asset Price-Based Regimes for Gold" (Dujava, Jan 2026). State 1 = both
trailing gold and Treasury returns positive. For lookbacks of 1/3/6/12 months it
reports the four states, the long-only State-1 rule vs buy-and-hold, and:
  - a CIRCULAR-SHIFT permutation p (keeps the persistence of the regime flag;
    the plain permutation used in fisher mode would overstate significance for
    slow signals like 12-month momentum),
  - an INCREMENTAL test: among gold-up months, does Treasury momentum add
    anything beyond gold momentum alone?
  - regime episode counts (the real sample size for slow signals) and halves.

Usage:
    python fisher_robustness.py --start 2008-01-01 --variants 5          # fisher
    python fisher_robustness.py --mode quantpedia --variants 6           # needs yfinance only
    python fisher_robustness.py --mode quantpedia --gold-ticker GC=F     # longer gold history
    python fisher_robustness.py --mode fisher --selftest planted         # synthetic checks
    python fisher_robustness.py --mode quantpedia --selftest null

--variants N: how many signal/parameter variants you tried before this one.
p-values are multiplied by N (and by the 4 lookbacks examined in quantpedia
mode): crude, but honest.

Limits no test here can fix: GC=F is an unadjusted continuous contract;
GLD only starts in Nov 2004 (the article's 1969-2025 sample uses reconstructed
history we cannot fetch); Sharpe uses a zero risk-free rate; and choosing the
rule after seeing returns is selection bias that only a frozen forward test
removes.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Callable

import numpy as np
import pandas as pd

BLOCK = 21  # trading days per "month" when sampling at fixed offsets


# ----------------------------------------------------------------------------
# Signals
# ----------------------------------------------------------------------------
def make_state(real: pd.Series, be: pd.Series,
               zfunc: Callable[[pd.Series], pd.Series],
               eps: float = 0.10, mom_days: int = 21) -> pd.Series:
    """Label each day dovish / hawkish / neutral (NaN until z-scores exist).

    dovish  = real-yield z-momentum < -eps and |breakeven z-momentum| <= eps
    hawkish = real-yield z-momentum > +eps and |breakeven z-momentum| <= eps
    """
    df = pd.concat({"r": real, "b": be}, axis=1).dropna()
    zr, zb = zfunc(df["r"]), zfunc(df["b"])
    mr, mb = zr - zr.shift(mom_days), zb - zb.shift(mom_days)
    ok = mr.notna() & mb.notna()
    state = pd.Series(np.nan, index=df.index, dtype=object)
    state[ok] = "neutral"
    state[ok & (mr < -eps) & (mb.abs() <= eps)] = "dovish"
    state[ok & (mr > eps) & (mb.abs() <= eps)] = "hawkish"
    return state


def build_periods(gold: pd.Series, state: pd.Series, lag: int = 1,
                  offset: int | None = None) -> pd.DataFrame:
    """One row per non-overlapping period.

    offset=None  -> last trading day of each calendar month.
    offset=k     -> every BLOCK-th trading day starting at position k.
    The state is lagged `lag` trading days so the signal only uses data that
    was published before the entry price.
    fwd  = gold return from this sample date to the next one (percent)
    back = gold return over the previous period (percent), for momentum control
    """
    st = state.reindex(gold.index, method="ffill", limit=5).shift(lag)
    if offset is None:
        idx = gold.groupby(gold.index.to_period("M")).tail(1).index
    else:
        idx = gold.index[offset::BLOCK]
    px = gold.loc[idx]
    out = pd.DataFrame({
        "state": st.loc[idx],
        "fwd": (px.shift(-1) / px - 1) * 100,
        "back": (px / px.shift(1) - 1) * 100,
    })
    return out.dropna()


# ----------------------------------------------------------------------------
# Statistics
# ----------------------------------------------------------------------------
def group_row(d: pd.DataFrame, group: str) -> dict:
    g = d.loc[d["state"] == group, "fwd"]
    base = d["fwd"].mean()
    return {"n": len(g), "mean": g.mean() if len(g) else np.nan,
            "win": (g > 0).mean() * 100 if len(g) else np.nan,
            "base": base,
            "excess": (g.mean() - base) if len(g) else np.nan}


def perm_p(d: pd.DataFrame, group: str, sims: int,
           rng: np.random.Generator) -> float:
    """P(random k periods average >= the group's average). One-sided, upper."""
    x = d["fwd"].to_numpy()
    k = int((d["state"] == group).sum())
    if k < 2 or k >= len(x):
        return float("nan")
    obs = x[(d["state"] == group).to_numpy()].mean()
    idx = rng.random((sims, len(x))).argsort(axis=1)[:, :k]
    null = x[idx].mean(axis=1)
    return float((1 + (null >= obs).sum()) / (1 + sims))


def perm_p_lower(d: pd.DataFrame, group: str, sims: int,
                 rng: np.random.Generator) -> float:
    """Lower-tail version, for the hawkish group (expected to underperform)."""
    flipped = d.copy()
    flipped["fwd"] = -flipped["fwd"]
    return perm_p(flipped, group, sims, rng)


def ols_controls(d: pd.DataFrame) -> dict:
    """fwd ~ 1 + dovish + hawkish + back, with White (HC1) standard errors."""
    y = d["fwd"].to_numpy()
    X = np.column_stack([np.ones(len(d)),
                         (d["state"] == "dovish").astype(float),
                         (d["state"] == "hawkish").astype(float),
                         d["back"].to_numpy()])
    n, k = X.shape
    if n <= k + 2:
        return {}
    xtx_inv = np.linalg.inv(X.T @ X)
    beta = xtx_inv @ X.T @ y
    e = y - X @ beta
    meat = X.T @ (X * (e ** 2)[:, None])
    cov = xtx_inv @ meat @ xtx_inv * n / (n - k)
    se = np.sqrt(np.diag(cov))
    names = ["const", "dovish", "hawkish", "trailing_gold_ret"]
    return {nm: (b, b / s) for nm, b, s in zip(names, beta, se)}


# ----------------------------------------------------------------------------
# Reporting
# ----------------------------------------------------------------------------
def fmt_row(label: str, r: dict, p: float | None = None, variants: int = 1) -> str:
    s = (f"{label:<9} n={r['n']:3d}  mean={r['mean']:+6.2f}%  "
         f"win={r['win']:5.1f}%  excess={r['excess']:+6.2f}%")
    if p is not None and not np.isnan(p):
        s += f"  perm p={p:.4f}"
        if variants > 1:
            s += f" (x{variants} = {min(1.0, p * variants):.3f})"
    return s


def report(gold: pd.Series, state: pd.Series, start: str, lag: int,
           sims: int, variants: int, seed: int = 0) -> None:
    rng = np.random.default_rng(seed)
    gold = gold.dropna()
    print(f"\nGold {gold.index[0].date()} -> {gold.index[-1].date()} | "
          f"analysis starts {start} | signal lag {lag}d | sims {sims}")

    # --- A. calendar month-end ------------------------------------------------
    d = build_periods(gold, state, lag)
    d = d[d.index >= start]
    print("\n=== A. Calendar month-end sampling ===")
    print(f"periods={len(d)}  baseline mean={d['fwd'].mean():+.2f}%/period  "
          f"baseline win rate={(d['fwd'] > 0).mean() * 100:.1f}%")
    print(fmt_row("dovish", group_row(d, "dovish"),
                  perm_p(d, "dovish", sims, rng), variants))
    print(fmt_row("hawkish", group_row(d, "hawkish")) +
          f"  perm p(lower tail)={perm_p_lower(d, 'hawkish', sims, rng):.4f}")
    print(fmt_row("neutral", group_row(d, "neutral")))

    # --- B. momentum control --------------------------------------------------
    print("\n=== B. Regression: next-period gold % ~ dovish + hawkish + "
          "trailing gold % (White SE) ===")
    res = ols_controls(d)
    for name, (b, t) in res.items():
        print(f"  {name:<18} coef={b:+7.3f}   t={t:+6.2f}")
    if res:
        print("  -> if 'dovish' loses its t-stat once trailing_gold_ret is in, "
              "the signal is gold momentum in disguise.")

    # --- C. all sampling offsets ---------------------------------------------
    print(f"\n=== C. Sampling phase: {BLOCK} offsets of non-overlapping "
          f"{BLOCK}-day blocks ===")
    rows = []
    for off in range(BLOCK):
        dd = build_periods(gold, state, lag, offset=off)
        dd = dd[dd.index >= start]
        r = group_row(dd, "dovish")
        p = perm_p(dd, "dovish", max(sims // 5, 500), rng)
        rows.append({"offset": off, **r, "p": p})
    t = pd.DataFrame(rows)
    print(t[["offset", "n", "mean", "win", "excess", "p"]]
          .round(3).to_string(index=False))
    print(f"\n  dovish excess return: median {t['excess'].median():+.2f}%, "
          f"min {t['excess'].min():+.2f}%, max {t['excess'].max():+.2f}%")
    print(f"  offsets with excess > 0: {(t['excess'] > 0).sum()}/{BLOCK}; "
          f"with p < 0.05: {(t['p'] < 0.05).sum()}/{BLOCK}")
    print("  (offsets reuse the same data, so they are NOT independent tests;"
          " read them as a fragility check.)")

    # --- D. sub-periods --------------------------------------------------------
    print("\n=== D. Sub-periods (calendar month-end) ===")
    for lab, a, b in [("2008-2014", "2008-01-01", "2014-12-31"),
                      ("2015-2020", "2015-01-01", "2020-12-31"),
                      ("2021-now", "2021-01-01", "2100-01-01")]:
        sub = d[(d.index >= a) & (d.index <= b)]
        if (sub["state"] == "dovish").sum() >= 1:
            print(fmt_row(lab, group_row(sub, "dovish")))


# ----------------------------------------------------------------------------
# Data
# ----------------------------------------------------------------------------
def load_real(ticker: str) -> tuple[pd.Series, pd.Series, pd.Series,
                                    Callable[[pd.Series], pd.Series]]:
    import yfinance as yf
    from macro_engine.legacy_dashboard import (FileCache, HttpClient, FredProvider,
                                               FRED_SERIES, rolling_zscore)
    api_key = os.environ.get("FRED_API_KEY", "")
    if not api_key:
        sys.exit("FRED_API_KEY not set (the cache may still work, but the "
                 "provider is built offline without it).")
    g = yf.download(ticker, start="1990-01-01", progress=False, auto_adjust=False)
    if isinstance(g.columns, pd.MultiIndex):
        g.columns = g.columns.get_level_values(0)
    gold = g["Close"].dropna()
    gold.index = pd.to_datetime(gold.index).tz_localize(None)

    specs = [s for s in FRED_SERIES if s.series_id in ("DFII10", "T10YIE")]
    fred = FredProvider(api_key=api_key, http=HttpClient(),
                        cache=FileCache(Path(".macro_cache")), specs=specs,
                        cache_ttl={"D": 86400}, offline=False)
    data = {}
    for spec in specs:
        s = fred._fetch_one(spec, "fisher_robustness")  # errors propagate
        if s is None:
            sys.exit(f"no data for {spec.series_id}")
        data[spec.series_id] = s.to_pandas()
    return (data["DFII10"], data["T10YIE"], gold,
            lambda s: rolling_zscore(s, "D", years=5))


def synthetic(plant: float, seed: int = 1):
    """Random-walk yields and gold; optionally plant a gold bump after dovish
    month-ends to check the tests can detect a real effect."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2003-01-01", "2026-10-30")
    n = len(idx)
    real = pd.Series(1.5 + np.cumsum(rng.normal(0, 0.04, n)), index=idx)
    be = pd.Series(2.0 + np.cumsum(rng.normal(0, 0.02, n)), index=idx)
    ret = rng.normal(0.0004, 0.010, n)

    def zf(s: pd.Series) -> pd.Series:
        w = 1260
        return (s - s.rolling(w, min_periods=250).mean()) / \
            s.rolling(w, min_periods=250).std()

    if plant:
        st = make_state(real, be, zf).shift(1)
        me = pd.Series(idx, index=idx).groupby(idx.to_period("M")).tail(1)
        for d0 in me.index:
            if st.get(d0) == "dovish":
                i = idx.get_loc(d0)
                ret[i + 1:i + 1 + BLOCK] += plant / BLOCK
    gold = pd.Series(300 * np.exp(np.cumsum(ret)), index=idx)
    return real, be, gold, zf


# ----------------------------------------------------------------------------
# Quantpedia-style joint gold x Treasury momentum regime
# ----------------------------------------------------------------------------
LOOKBACKS = (1, 3, 6, 12)


def load_prices(gold_ticker: str, bond_ticker: str) -> pd.DataFrame:
    """Total-return daily closes (auto_adjust) for gold and a Treasury ETF."""
    import yfinance as yf
    out = {}
    for name, tk in (("gold", gold_ticker), ("bond", bond_ticker)):
        g = yf.download(tk, start="1990-01-01", progress=False, auto_adjust=True)
        if isinstance(g.columns, pd.MultiIndex):
            g.columns = g.columns.get_level_values(0)
        s = g["Close"].dropna()
        s.index = pd.to_datetime(s.index).tz_localize(None)
        out[name] = s
    return pd.concat(out, axis=1).dropna()


def regime_frame(px: pd.DataFrame, k: int, lag: int) -> pd.DataFrame:
    """One row per month-end: trailing k-month sign of gold and bond, and the
    gold return over the NEXT month, entered/exited `lag` trading days after
    each month-end (so the signal is known before the trade)."""
    per = px.index.to_period("M")
    pos = np.flatnonzero(per[1:] != per[:-1])      # last trading day of each month
    me = px.iloc[pos]
    g_mom = me["gold"] / me["gold"].shift(k) - 1
    b_mom = me["bond"] / me["bond"].shift(k) - 1
    ent = np.minimum(pos + lag, len(px) - 1)
    eg = px["gold"].to_numpy()[ent]
    fwd = pd.Series(np.r_[eg[1:] / eg[:-1] - 1, np.nan] * 100, index=me.index)
    ok = g_mom.notna() & b_mom.notna() & fwd.notna()
    d = pd.DataFrame({"g": (g_mom > 0), "b": (b_mom > 0), "fwd": fwd})[ok]
    d["state"] = np.select(
        [d.g & d.b, d.g & ~d.b, ~d.g & d.b], [1, 2, 3], default=4)
    return d


def ann_stats(r_pct: np.ndarray) -> dict:
    """Monthly % returns (zeros when flat) -> CAGR, vol, Sharpe (rf=0), max DD."""
    r = np.asarray(r_pct, dtype=float) / 100
    eq = np.cumprod(1 + r)
    yrs = len(r) / 12
    vol = r.std(ddof=1) * np.sqrt(12)
    return {"cagr": (eq[-1] ** (1 / yrs) - 1) * 100,
            "vol": vol * 100,
            "sharpe": (r.mean() * 12 / vol) if vol > 0 else float("nan"),
            "maxdd": (eq / np.maximum.accumulate(eq) - 1).min() * 100}


def circ_p(ind: np.ndarray, r: np.ndarray, sims: int,
           rng: np.random.Generator, min_shift: int = 12) -> float:
    """Circular-shift null: roll the regime flag by a random lag so its
    clustering is preserved, then compare the in-regime mean return."""
    n, k = len(r), int(ind.sum())
    if k < 3 or k > n - 3 or n < 2 * min_shift + 2:
        return float("nan")
    obs = r[ind].mean()
    sh = rng.integers(min_shift, n - min_shift, size=sims)
    idx = (np.arange(n)[None, :] + sh[:, None]) % n
    null = (ind[idx] * r[None, :]).sum(axis=1) / k
    return float((1 + (null >= obs).sum()) / (1 + sims))


def incr_p(G: np.ndarray, I: np.ndarray, r: np.ndarray, sims: int,
           rng: np.random.Generator, min_shift: int = 12) -> tuple[float, float]:
    """Among gold-up months: mean(r | bond up) - mean(r | bond down), with the
    bond flag circularly shifted under the null. Returns (diff, p)."""
    def diff(Iv: np.ndarray) -> float:
        a, b = r[G & Iv], r[G & ~Iv]
        return a.mean() - b.mean() if len(a) >= 3 and len(b) >= 3 else np.nan
    obs = diff(I)
    if np.isnan(obs):
        return float("nan"), float("nan")
    n = len(r)
    null = np.array([diff(np.roll(I, int(s)))
                     for s in rng.integers(min_shift, n - min_shift, size=sims)])
    null = null[~np.isnan(null)]
    return float(obs), float((1 + (null >= obs).sum()) / (1 + len(null)))


def n_runs(ind: np.ndarray) -> int:
    return int(np.sum(np.diff(np.r_[0, ind.astype(int)]) == 1))


def report_quantpedia(px: pd.DataFrame, lag: int, sims: int, start: str | None,
                      variants: int, seed: int = 0) -> None:
    rng = np.random.default_rng(seed)
    adj = 4 * variants

    def adjp(p: float) -> str:
        return f"p={p:.4f} (x{adj}={min(1.0, p * adj):.3f})" if not np.isnan(p) else "p=n/a"

    print(f"\nPrices {px.index[0].date()} -> {px.index[-1].date()} | "
          f"exec lag {lag}d | sims {sims}")
    print("Sharpe uses rf=0. State 1 = trailing gold AND bond returns both > 0.")
    for k in LOOKBACKS:
        d = regime_frame(px, k, lag)
        if start:
            d = d[d.index >= start]
        r = d["fwd"].to_numpy()
        s1 = (d["state"] == 1).to_numpy()
        bh = ann_stats(r)
        rule = ann_stats(np.where(s1, r, 0.0))
        print(f"\n=== Lookback {k}M | {len(d)} months "
              f"({d.index[0].date()} -> {d.index[-1].date()}) ===")
        for st, lab in [(1, "gold+ bond+"), (2, "gold+ bond-"),
                        (3, "gold- bond+"), (4, "gold- bond-")]:
            g = d.loc[d["state"] == st, "fwd"]
            print(f"  state {st} ({lab}): n={len(g):3d}  mean={g.mean():+5.2f}%/mo  "
                  f"win={(g > 0).mean() * 100:5.1f}%")
        print(f"  buy&hold : CAGR {bh['cagr']:+6.2f}%  vol {bh['vol']:5.2f}%  "
              f"Sharpe {bh['sharpe']:.2f}  maxDD {bh['maxdd']:7.2f}%")
        print(f"  State-1  : CAGR {rule['cagr']:+6.2f}%  vol {rule['vol']:5.2f}%  "
              f"Sharpe {rule['sharpe']:.2f}  maxDD {rule['maxdd']:7.2f}%  "
              f"in market {s1.mean() * 100:.0f}%")
        print(f"  State-1 mean fwd vs all months: "
              f"{r[s1].mean():+.2f}% vs {r.mean():+.2f}%   circular-shift "
              f"{adjp(circ_p(s1, r, sims, rng))}   regime episodes: {n_runs(s1)}")

        if k == 12:
            G = d["g"].to_numpy()
            I = d["b"].to_numpy()
            diff, p = incr_p(G, I, r, max(sims // 5, 1000), rng)
            print("\n  -- 12M extras --")
            print(f"  gold-only (gold 12M>0): mean {r[G].mean():+.2f}%/mo vs all "
                  f"{r.mean():+.2f}%  circular-shift {adjp(circ_p(G, r, sims, rng))}")
            print(f"  bond-only (bond 12M>0): mean {r[I].mean():+.2f}%/mo  "
                  f"circular-shift {adjp(circ_p(I, r, sims, rng))}")
            print(f"  INCREMENTAL (gold up months): bond up minus bond down = "
                  f"{diff:+.2f}%/mo   {adjp(p)}")
            print("   -> this is the article's novel claim: Treasury momentum adds "
                  "information beyond gold momentum.")
            half = len(d) // 2
            for lab, sub in (("first half ", d.iloc[:half]),
                             ("second half", d.iloc[half:])):
                ss = (sub["state"] == 1)
                print(f"  {lab} {sub.index[0].date()}..{sub.index[-1].date()}: "
                      f"State-1 mean {sub.loc[ss, 'fwd'].mean():+.2f}% (n={int(ss.sum())}) "
                      f"vs all {sub['fwd'].mean():+.2f}%")
    print("\nRead with care: 12M flags persist, so independent regime episodes "
          "are few; the episode count, not the month count, is the sample size.")


def synthetic_prices(edge: float, seed: int = 2) -> pd.DataFrame:
    """Daily prices with a persistent hidden regime. edge>0 makes gold and
    bonds both drift up in regime +1, so 12M momentum should detect it."""
    rng = np.random.default_rng(seed)
    idx = pd.bdate_range("2003-01-01", "2026-10-30")
    n = len(idx)
    flips = rng.random(n) < 1 / 250
    h = np.ones(n)
    for t in range(1, n):
        h[t] = -h[t - 1] if flips[t] else h[t - 1]
    gret = rng.normal(0.0003, 0.010, n) + edge * h
    bret = rng.normal(0.0001, 0.004, n) + edge * 0.5 * h
    return pd.DataFrame({"gold": 100 * np.exp(np.cumsum(gret)),
                         "bond": 100 * np.exp(np.cumsum(bret))}, index=idx)


# ----------------------------------------------------------------------------
def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", choices=["fisher", "quantpedia"], default="fisher")
    ap.add_argument("--start", default="2008-01-01",
                    help="fisher mode: first analysis date (after the 5y z warm-up)")
    ap.add_argument("--qp-start", default=None,
                    help="quantpedia mode: optional first analysis date")
    ap.add_argument("--eps", type=float, default=0.10)
    ap.add_argument("--lag", type=int, default=1, help="signal/execution lag, trading days")
    ap.add_argument("--sims", type=int, default=10000)
    ap.add_argument("--variants", type=int, default=1,
                    help="signal/parameter variants tried before this one")
    ap.add_argument("--ticker", default="GC=F", help="fisher mode gold ticker")
    ap.add_argument("--gold-ticker", default="GLD", help="quantpedia mode gold ticker")
    ap.add_argument("--bond-ticker", default="IEF", help="quantpedia mode bond ticker")
    ap.add_argument("--selftest", choices=["null", "planted"])
    a = ap.parse_args()

    if a.mode == "quantpedia":
        if a.selftest:
            edge = 0.0006 if a.selftest == "planted" else 0.0
            px = synthetic_prices(edge)
            print(f"SELF-TEST ({a.selftest}): synthetic regimes, "
                  f"{'planted drift' if edge else 'no relationship'}")
        else:
            px = load_prices(a.gold_ticker, a.bond_ticker)
        report_quantpedia(px, a.lag, a.sims, a.qp_start, a.variants)
        return

    if a.selftest:
        real, be, gold, zf = synthetic(0.03 if a.selftest == "planted" else 0.0)
        print(f"SELF-TEST ({a.selftest}): synthetic data, "
              f"{'+3% planted after dovish month-ends' if a.selftest == 'planted' else 'no relationship'}")
    else:
        real, be, gold, zf = load_real(a.ticker)

    state = make_state(real, be, zf, eps=a.eps)
    report(gold, state, a.start, a.lag, a.sims, a.variants)


if __name__ == "__main__":
    main()