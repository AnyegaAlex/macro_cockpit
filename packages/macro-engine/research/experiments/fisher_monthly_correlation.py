# h.py — Fisher Signal vs Gold Returns: The Simple Correlation Test
import pandas as pd
import numpy as np
import yfinance as yf
from pathlib import Path
import warnings
warnings.filterwarnings('ignore')

from macro_engine.legacy_dashboard import (
    FileCache, HttpClient, FredProvider, FRED_SERIES, rolling_zscore
)

# ============================================================
# 1. Load Gold Prices
# ============================================================
print("Loading gold prices...")
gold = yf.download('GC=F', start='1990-01-01', end='2026-10-30', progress=False)
if isinstance(gold.columns, pd.MultiIndex):
    gold.columns = gold.columns.get_level_values(0)
gold_daily = gold['Close']
if isinstance(gold_daily, pd.DataFrame):
    gold_daily = gold_daily.iloc[:, 0]

# ============================================================
# 2. Load Macro Data (Real Yields + Breakevens)
# ============================================================
print("Loading macro data...")
http = HttpClient()
cache = FileCache(Path('.macro_cache'))
specs = [s for s in FRED_SERIES if s.series_id in ['DFII10', 'T10YIE']]

import os
api_key = os.environ.get("FRED_API_KEY", "")
fred = FredProvider(api_key=api_key, http=http, cache=cache, specs=specs,
                    cache_ttl={"D": 86400}, offline=not bool(api_key))

macro_data = {}
for spec in specs:
    try:
        series = fred._fetch_one(spec, "h_test")
        if series:
            macro_data[spec.series_id] = series.to_pandas()
    except Exception:
        pass

df_macro = pd.DataFrame(macro_data)

# ============================================================
# 3. Compute the Fisher Signal (same as cockpit)
# ============================================================
print("Computing Fisher signal...")
z_real = rolling_zscore(df_macro['DFII10'], 'D', years=5)
z_be   = rolling_zscore(df_macro['T10YIE'], 'D', years=5)
mom_real = z_real - z_real.shift(21)
mom_be   = z_be - z_be.shift(21)

eps = 0.10
is_dovish  = (mom_real < -eps) & (abs(mom_be) <= eps)
is_hawkish = (mom_real >  eps) & (abs(mom_be) <= eps)

# ============================================================
# 4. Resample Everything to Monthly
# ============================================================
gold_monthly  = gold_daily.resample('ME').last()
dovish_monthly  = is_dovish.resample('ME').last().astype(bool)
hawkish_monthly = is_hawkish.resample('ME').last().astype(bool)

# Forward 1-month return (what happens AFTER the signal month closes)
gold_fwd_1m = gold_monthly.pct_change().shift(-1) * 100

# ============================================================
# 5. Build Test DataFrame
# ============================================================
df = pd.DataFrame({
    'is_dovish':  dovish_monthly,
    'is_hawkish': hawkish_monthly,
    'fwd_return': gold_fwd_1m
}).dropna()

# ============================================================
# 6. Run the Test
# ============================================================
baseline = df['fwd_return'].mean()
dovish_returns  = df[df['is_dovish']]['fwd_return']
hawkish_returns = df[df['is_hawkish']]['fwd_return']
neutral_returns = df[~df['is_dovish'] & ~df['is_hawkish']]['fwd_return']

print("\n" + "="*60)
print("  FISHER SIGNAL vs GOLD RETURNS (Monthly, Forward 1M)")
print("="*60)
print(f"Total months: {len(df)} ({df.index.min().date()} to {df.index.max().date()})")
print(f"\nBaseline (all months):   {baseline:+.2f}%  |  StdDev: {df['fwd_return'].std():.2f}%")
print()
print(f"DOVISH months:  n={len(dovish_returns):3d}  |  avg: {dovish_returns.mean():+.2f}%  |  win rate: {(dovish_returns > 0).mean()*100:.1f}%")
print(f"HAWKISH months: n={len(hawkish_returns):3d}  |  avg: {hawkish_returns.mean():+.2f}%  |  win rate: {(hawkish_returns > 0).mean()*100:.1f}%")
print(f"NEUTRAL months: n={len(neutral_returns):3d}  |  avg: {neutral_returns.mean():+.2f}%  |  win rate: {(neutral_returns > 0).mean()*100:.1f}%")

# Statistical significance (t-test)
from scipy import stats
if len(dovish_returns) > 2 and len(neutral_returns) > 2:
    t_stat, p_val = stats.ttest_ind(dovish_returns, neutral_returns, equal_var=False)
    print(f"\nDovish vs Neutral t-test: t={t_stat:.2f}, p={p_val:.4f}")
    if p_val < 0.05:
        print("  ✅ STATISTICALLY SIGNIFICANT — the signal has edge (or anti-edge)")
    else:
        print("  ❌ NOT significant — the difference could be random noise")

# Era split
print("\n" + "="*60)
print("  ERA SPLIT: Has the signal decayed over time?")
print("="*60)
for label, start, end in [("2004-2010", "2004-01-01", "2010-12-31"),
                           ("2011-2020", "2011-01-01", "2020-12-31"),
                           ("2021-2026", "2021-01-01", "2026-12-31")]:
    era = df[(df.index >= start) & (df.index <= end)]
    if len(era) < 5: continue
    dov = era[era['is_dovish']]['fwd_return']
    if len(dov) < 2:
        print(f"{label}: only {len(dov)} dovish months — too few")
        continue
    print(f"{label}: {len(dov):2d} dovish months | avg fwd return: {dov.mean():+.2f}% | win rate: {(dov > 0).mean()*100:.0f}%")