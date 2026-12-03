import pandas as pd
import numpy as np
import yfinance as yf
import json
from pathlib import Path
from datetime import datetime
import warnings
from jinja2 import Template
warnings.filterwarnings('ignore')

# Imported from the migrated compatibility dashboard
from macro_engine.legacy_dashboard import (
    FileCache, HttpClient, FredProvider, FRED_SERIES,
    rolling_zscore, apply_transform
)

# ==========================================
# 1. DATA & SIGNALS
# ==========================================
def load_data():
    print("Loading data...")
    gold = yf.download('GC=F', start='1990-01-01', end='2026-10-30', progress=False)
    if isinstance(gold.columns, pd.MultiIndex):
        gold.columns = gold.columns.get_level_values(0)
    gold_df = gold[['Open', 'High', 'Low', 'Close']].copy()
    gold_df.columns = ['Entry_Price', 'High', 'Low', 'Exit_Price']

    http = HttpClient()
    cache = FileCache(Path('.macro_cache'))
    specs_to_fetch = [s for s in FRED_SERIES if s.series_id in ['DFII10', 'T10YIE']]

    import os
    api_key = os.environ.get("FRED_API_KEY", "")
    is_offline = not bool(api_key)

    fred = FredProvider(api_key=api_key, http=http, cache=cache, specs=specs_to_fetch,
                        cache_ttl={"D": 86400}, offline=is_offline)

    macro_data = {}
    for spec in specs_to_fetch:
        try:
            series = fred._fetch_one(spec, "backtest")
            if series:
                macro_data[spec.series_id] = series.to_pandas()
        except Exception as e:
            pass

    return gold_df, macro_data

def generate_signals(macro_data):
    print("Generating signals...")
    df = pd.DataFrame(macro_data)

    def get_z_and_mom(s, freq='D'):
        z = rolling_zscore(s, freq, years=5)
        mom = z - z.shift(21)
        return z, mom

    z_real, mom_real = get_z_and_mom(df['DFII10'])
    z_be, mom_be = get_z_and_mom(df['T10YIE'])

    eps = 0.10
    is_dovish = (mom_real < -eps) & (abs(mom_be) <= eps)
    is_hawkish = (mom_real > eps) & (abs(mom_be) <= eps)

    gold_raw = yf.download('GC=F', start='1990-01-01', end='2026-10-30', progress=False)
    if isinstance(gold_raw.columns, pd.MultiIndex):
        gold_raw.columns = gold_raw.columns.get_level_values(0)
    gold_daily = gold_raw['Close']

    if isinstance(gold_daily, pd.DataFrame):
        gold_daily = gold_daily.iloc[:, 0]

    gold_z = rolling_zscore(gold_daily, 'D', years=5)
    gold_sma50 = gold_daily.rolling(50).mean()

    signals = pd.DataFrame({
        'is_dovish': is_dovish,
        'is_hawkish': is_hawkish,
        'gold_z': gold_z,
        'gold_price': gold_daily,
        'gold_sma50': gold_sma50
    }).dropna()

    # 1. Long only if Dovish AND price > 50 SMA AND not overbought
    signals['go_long'] = signals['is_dovish'] & (signals['gold_price'] > signals['gold_sma50']) & (signals['gold_z'] < 1.5)

    # 2. Short only if Hawkish AND price < 50 SMA
    signals['go_short'] = signals['is_hawkish'] & (signals['gold_price'] < signals['gold_sma50'])

    return signals

# ==========================================
# 2. DEEP BACKTEST ENGINE
# ==========================================
def run_backtest(gold_df, signals, holding_days=21, start_date='1990-01-01', end_date='2026-10-30', initial_balance=10000.0):
    print(f"Running backtest (Hold: {holding_days} days)...")
    df = signals.join(gold_df, how='inner')
    df = df[(df.index >= start_date) & (df.index <= end_date)]

    trades = []
    daily_equity = pd.Series(index=df.index, dtype=float)
    current_equity = initial_balance
    in_trade = False

    for i, (date, row) in enumerate(df.iterrows()):
        daily_equity.loc[date] = current_equity

        if in_trade:
            exit_price = None
            exit_reason = None

            # Check SL / TP
            if direction == 'long':
                if row['Low'] <= stop_loss:
                    exit_price, exit_reason = stop_loss, 'sl'
                elif row['High'] >= take_profit:
                    exit_price, exit_reason = take_profit, 'tp'
            else:
                if row['High'] >= stop_loss:
                    exit_price, exit_reason = stop_loss, 'sl'
                elif row['Low'] <= take_profit:
                    exit_price, exit_reason = take_profit, 'tp'

            # Time exit
            if exit_price is None and date >= exit_date:
                exit_price, exit_reason = row['Exit_Price'], 'time_exit'

            if exit_price is not None:
                # Calculate PnL based on position size
                if direction == 'long':
                    gross_pnl = (exit_price - entry_price) * position_size
                else:
                    gross_pnl = (entry_price - exit_price) * position_size

                # Friction (Approx $15 per contract round trip)
                friction = 15.0 * position_size
                net_pnl = gross_pnl - friction
                current_equity += net_pnl

                # R-Multiple: How much did we make relative to the 1% risk?
                r_multiple = net_pnl / risk_usd

                trades.append({
                    'trade_id': f"T{i}", 'entry_time': entry_date, 'exit_time': date,
                    'direction': direction, 'entry_price': entry_price, 'exit_price': exit_price,
                    'pnl_usd': net_pnl, 'r_multiple': r_multiple,
                    'bars_held': (date - entry_date).days, 'exit_reason': exit_reason,
                    'session': 'daily', 'weekday': entry_date.day_name(), 'entry_hour': entry_date.hour
                })
                in_trade = False

        if not in_trade and i + 1 < len(df):
            next_row = df.iloc[i+1]
            trigger_long = row['go_long']
            trigger_short = row['go_short']

            if trigger_long or trigger_short:
                direction = 'long' if trigger_long else 'short'
                entry_price = next_row['Entry_Price']
                entry_date = df.index[i+1]

                # Risk 1% of current equity
                risk_usd = current_equity * 0.01

                # Stop Loss 2% away
                if direction == 'long':
                    stop_loss = entry_price * 0.98
                    risk_per_unit = entry_price - stop_loss
                    take_profit = entry_price + (risk_per_unit * 2) # 2:1 R/R
                else:
                    stop_loss = entry_price * 1.02
                    risk_per_unit = stop_loss - entry_price
                    take_profit = entry_price - (risk_per_unit * 2) # 2:1 R/R

                position_size = risk_usd / risk_per_unit

                exit_idx = i + 1 + holding_days
                if exit_idx < len(df):
                    exit_date = df.index[exit_idx]
                    in_trade = True

    trades_df = pd.DataFrame(trades)
    if not trades_df.empty:
        # Trim the flatline data before the first trade
        first_trade = trades_df['entry_time'].min()
        daily_equity = daily_equity[daily_equity.index >= first_trade].ffill()

    return trades_df, daily_equity

# ==========================================
# 3. METRICS & REPORTING (Jinja2)
# ==========================================
def generate_reports(trades, daily_equity, run_id):
    if trades.empty:
        print("No trades generated.")
        return

    out_dir = Path("backtest_reports")
    out_dir.mkdir(exist_ok=True)

    # --- 1. Calculate Metrics ---
    initial_bal = 10000.0
    final_bal = daily_equity.iloc[-1]
    net_ret = (final_bal / initial_bal - 1) * 100

    returns = trades['pnl_usd'] / initial_bal # Simplified return per trade
    win_rate = (returns > 0).sum() / len(returns) * 100

    winning_trades = trades[trades['pnl_usd'] > 0]
    losing_trades = trades[trades['pnl_usd'] <= 0]

    gross_profit = winning_trades['pnl_usd'].sum()
    gross_loss = losing_trades['pnl_usd'].sum()
    profit_factor = abs(gross_profit / gross_loss) if gross_loss != 0 else 0

    avg_win = winning_trades['pnl_usd'].mean() if not winning_trades.empty else 0
    avg_loss = losing_trades['pnl_usd'].mean() if not losing_trades.empty else 0
    expectancy = trades['pnl_usd'].mean()

    # Max Drawdown
    cum_max = daily_equity.cummax()
    drawdown = (daily_equity - cum_max) / cum_max
    max_dd = drawdown.min() * 100

    # R-Multiple Distribution
    r_counts, r_bins = np.histogram(trades['r_multiple'], bins=[-99, -3, -2, -1, 0, 1, 2, 3, 99])

    # Consecutive Streaks
    streaks = (trades['pnl_usd'] > 0).astype(int)
    max_wins = streaks.groupby((streaks != streaks.shift()).cumsum()).cumsum().max()
    max_losses = (- (streaks - 1)).groupby(((streaks - 1) != (streaks - 1).shift()).cumsum()).cumsum().max()

    # Monte Carlo
    sims = 1000
    mc_finals = []
    for _ in range(sims):
        sample = trades['pnl_usd'].sample(frac=1, replace=True)
        eq = initial_bal + sample.cumsum()
        mc_finals.append(eq.iloc[-1])
    mc_finals = np.array(mc_finals)
    prob_positive = (mc_finals > initial_bal).sum() / sims * 100
    ci_lower = np.percentile(mc_finals, 2.5)
    ci_upper = np.percentile(mc_finals, 97.5)

    # --- 2. Prepare Chart Data ---
    eq_dates = [d.strftime('%Y-%m-%d') for d in daily_equity.index]
    eq_vals = daily_equity.tolist()
    dd_vals = drawdown.tolist()

    # --- 3. Write JSON & CSV ---
    summary_json = {
        "run_id": run_id,
        "summary": {
            "net_return_pct": net_ret,
            "final_balance": final_bal,
            "max_drawdown_pct": max_dd,
            "win_rate_pct": win_rate,
            "total_trades": len(trades),
            "profit_factor": profit_factor,
            "expectancy_usd": expectancy
        }
    }
    with open(out_dir / f"summary_{run_id}.json", "w") as f:
        json.dump(summary_json, f, indent=2)
    trades.to_csv(out_dir / f"trades_{run_id}.csv", index=False)

    # --- 4. Render HTML Template ---
    template_str = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<title>TIES Backtest Report — {{ run_id }}</title>
<script src="https://cdnjs.cloudflare.com/ajax/libs/Chart.js/4.4.1/chart.umd.min.js"></script>
<style>
:root{--bg:#0f1117;--card:#1a1d27;--border:#2a2d3a;--text:#e2e8f0;--muted:#718096;
      --green:#48bb78;--red:#fc8181;--blue:#63b3ed;--yellow:#f6e05e;--purple:#b794f4}
*{box-sizing:border-box;margin:0;padding:0}
body{background:var(--bg);color:var(--text);font-family:'Segoe UI',system-ui,sans-serif;font-size:14px;line-height:1.5}
.container{max-width:1400px;margin:0 auto;padding:20px}
h1{font-size:1.8rem;font-weight:700;color:#fff;margin-bottom:4px}
h2{font-size:1.1rem;font-weight:600;color:var(--blue);margin:24px 0 12px;text-transform:uppercase;letter-spacing:.05em;border-bottom:1px solid var(--border);padding-bottom:6px}
h3{font-size:.95rem;font-weight:600;color:var(--text);margin:16px 0 8px}
.subtitle{color:var(--muted);font-size:.85rem;margin-bottom:24px}
.grid{display:grid;gap:12px}
.g2{grid-template-columns:repeat(2,1fr)}
.g3{grid-template-columns:repeat(3,1fr)}
.g4{grid-template-columns:repeat(4,1fr)}
.g5{grid-template-columns:repeat(5,1fr)}
@media(max-width:900px){.g4,.g5{grid-template-columns:repeat(2,1fr)}.g3{grid-template-columns:1fr 1fr}}
.card{background:var(--card);border:1px solid var(--border);border-radius:8px;padding:16px}
.kpi-val{font-size:1.5rem;font-weight:700;margin-top:4px}
.kpi-label{font-size:.75rem;color:var(--muted);text-transform:uppercase;letter-spacing:.06em}
.kpi-sub{font-size:.75rem;color:var(--muted);margin-top:2px}
.pos{color:var(--green)}.neg{color:var(--red)}.neu{color:var(--blue)}
.muted{color:var(--muted);font-size:.85rem}
table.bt{width:100%;border-collapse:collapse;font-size:.82rem}
table.bt th{background:#13151f;color:var(--muted);padding:7px 10px;text-align:left;font-weight:500;text-transform:uppercase;font-size:.72rem;letter-spacing:.05em;border-bottom:1px solid var(--border)}
table.bt td{padding:6px 10px;border-bottom:1px solid var(--border);color:var(--text)}
table.bt tr:last-child td{border-bottom:none}
table.bt tr:hover td{background:rgba(255,255,255,.02)}
.chart-wrap{position:relative;height:220px}
.chart-wrap-lg{position:relative;height:300px}
</style>
</head>
<body>
<div class="container">
    <!-- HEADER -->
    <div style="margin-bottom:20px">
      <h1>📊 TIES Backtest Report</h1>
      <div class="subtitle">
        Symbol: <strong>GC=F</strong> &nbsp;|&nbsp;
        Spread: <strong>1.0 tick</strong> &nbsp;|&nbsp;
        Run ID: <strong>{{ run_id }}</strong> &nbsp;|&nbsp;
        Generated: <strong>{{ generated_at }}</strong>
      </div>
    </div>

    <!-- SECTION 1: KEY METRICS -->
    <h2>1 — Summary Dashboard</h2>
    <div class="grid g5">
      <div class="card"><div class="kpi-label">Net Return</div><div class="kpi-val {{ 'pos' if net_ret > 0 else 'neg' }}">{{ '%+.1f'|format(net_ret) }}%</div></div>
      <div class="card"><div class="kpi-label">CAGR</div><div class="kpi-val {{ 'pos' if net_ret > 0 else 'neg' }}">-</div></div>
      <div class="card"><div class="kpi-label">Max Drawdown</div><div class="kpi-val neg">{{ '%.2f'|format(max_dd) }}%</div></div>
      <div class="card"><div class="kpi-label">Profit Factor</div><div class="kpi-val {{ 'pos' if profit_factor > 1 else 'neg' }}">{{ '%.3f'|format(profit_factor) }}</div></div>
      <div class="card"><div class="kpi-label">Win Rate</div><div class="kpi-val {{ 'pos' if win_rate > 50 else 'neg' }}">{{ '%.2f'|format(win_rate) }}%</div></div>
    </div>
    <div class="grid g5" style="margin-top:12px">
   <div class="card"><div class="kpi-label">Total Trades</div><div class="kpi-val">{{ trades|length }}</div></div>
      <div class="card"><div class="kpi-label">Expectancy</div><div class="kpi-val">{{ '$%.2f'|format(expectancy) }}</div></div>
      <div class="card"><div class="kpi-label">Avg R</div><div class="kpi-val">{{ '%.3f'|format(trades.r_multiple.mean()) }}</div></div>
      <div class="card"><div class="kpi-label">Sharpe Ratio</div><div class="kpi-val">-</div></div>
      <div class="card"><div class="kpi-label">Sortino Ratio</div><div class="kpi-val">-</div></div>
    </div>
    <div class="grid g5" style="margin-top:12px">
      <div class="card"><div class="kpi-label">Initial Balance</div><div class="kpi-val">${{ '{:,.2f}'.format(10000) }}</div></div>
      <div class="card"><div class="kpi-label">Final Balance</div><div class="kpi-val {{ 'pos' if final_bal > 10000 else 'neg' }}">${{ '{:,.2f}'.format(final_bal) }}</div></div>
      <div class="card"><div class="kpi-label">Winning Trades</div><div class="kpi-val">{{ winning_trades|length }}</div></div>
      <div class="card"><div class="kpi-label">Losing Trades</div><div class="kpi-val">{{ losing_trades|length }}</div></div>
      <div class="card"><div class="kpi-label">Exposure</div><div class="kpi-val">-</div></div>
    </div>

    <!-- SECTION 2: EQUITY & DRAWDOWN -->
    <h2>2 — Equity & Drawdown</h2>
    <div class="grid g2">
      <div class="card"><h3>Equity Curve</h3><div class="chart-wrap-lg"><canvas id="eqChart"></canvas></div></div>
      <div class="card"><h3>Drawdown</h3><div class="chart-wrap-lg"><canvas id="ddChart"></canvas></div></div>
    </div>

    <!-- SECTION 3: P&L METRICS -->
    <h2>3 — Profit & Loss</h2>
    <div class="grid g4">
      <div class="card"><div class="kpi-label">Gross Profit</div><div class="kpi-val pos">${{ '{:,.2f}'.format(gross_profit) }}</div></div>
      <div class="card"><div class="kpi-label">Gross Loss</div><div class="kpi-val neg">${{ '{:,.2f}'.format(gross_loss) }}</div></div>
      <div class="card"><div class="kpi-label">Avg Winner</div><div class="kpi-val pos">${{ '{:,.2f}'.format(avg_win) }}</div></div>
      <div class="card"><div class="kpi-label">Avg Loser</div><div class="kpi-val neg">${{ '{:,.2f}'.format(avg_loss) }}</div></div>
      <div class="card"><div class="kpi-label">Best Trade</div><div class="kpi-val pos">${{ '{:,.2f}'.format(trades.pnl_usd.max()) }}</div></div>
      <div class="card"><div class="kpi-label">Worst Trade</div><div class="kpi-val neg">${{ '{:,.2f}'.format(trades.pnl_usd.min()) }}</div></div>
      <div class="card"><div class="kpi-label">Max Consec Wins</div><div class="kpi-val">{{ max_wins }}</div></div>
      <div class="card"><div class="kpi-label">Max Consec Losses</div><div class="kpi-val">{{ max_losses }}</div></div>
    </div>

    <!-- SECTION 6: R-MULTIPLE DISTRIBUTION -->
    <h2>6 — R-Multiple Distribution</h2>
    <div class="grid g2">
      <div class="card"><div class="chart-wrap"><canvas id="rChart"></canvas></div></div>
      <div class="card">
        <div class="grid g3">
          <div class="card"><div class="kpi-label">Best R</div><div class="kpi-val pos">{{ '%.2f'|format(trades.r_multiple.max()) }}</div></div>
          <div class="card"><div class="kpi-label">Avg R</div><div class="kpi-val">{{ '%.3f'|format(trades.r_multiple.mean()) }}</div></div>
          <div class="card"><div class="kpi-label">Worst R</div><div class="kpi-val neg">{{ '%.2f'|format(trades.r_multiple.min()) }}</div></div>
        </div>
      </div>
    </div>

    <!-- SECTION 14: MONTE CARLO -->
    <h2>14 — Monte Carlo Simulation</h2>
    <div class="grid g4">
      <div class="card"><div class="kpi-label">Prob Positive</div><div class="kpi-val {{ 'pos' if prob_positive > 50 else 'neg' }}">{{ '%.1f'|format(prob_positive) }}%</div></div>
      <div class="card"><div class="kpi-label">CI Lower (95%)</div><div class="kpi-val">${{ '{:,.2f}'.format(ci_lower) }}</div></div>
      <div class="card"><div class="kpi-label">CI Upper (95%)</div><div class="kpi-val pos">${{ '{:,.2f}'.format(ci_upper) }}</div></div>
      <div class="card"><div class="kpi-label">Simulations</div><div class="kpi-val">{{ sims }}</div></div>
    </div>

    <!-- SECTION 16: RECENT TRADES -->
    <h2>16 — Recent Trades (last 50)</h2>
    <div class="card" style="overflow-x:auto">
      <table class="bt">
        <thead>
          <tr>
            <th>entry_time</th><th>direction</th><th>entry_price</th><th>exit_price</th>
            <th>pnl_usd</th><th>r_multiple</th><th>bars_held</th>
          </tr>
        </thead>
        <tbody>
          {% for t in trades.tail(50).itertuples() %}
          <tr>
            <td>{{ t.entry_time.strftime('%Y-%m-%d') }}</td>
            <td>{{ t.direction }}</td>
            <td>{{ '%.2f'|format(t.entry_price) }}</td>
            <td>{{ '%.2f'|format(t.exit_price) }}</td>
            <td class="{{ 'pos' if t.pnl_usd > 0 else 'neg' }}">${{ '%.2f'|format(t.pnl_usd) }}</td>
            <td>{{ '%.2f'|format(t.r_multiple) }}</td>
            <td>{{ t.bars_held }}</td>
          </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
</div>

<script>
    // Chart.js Code
    const eqDates = {{ eq_dates|safe }};
    const eqVals = {{ eq_vals|safe }};
    const ddVals = {{ dd_vals|safe }};
    const rLabels = ["<-3", "-3 to -2", "-2 to -1", "-1 to 0", "0 to 1", "1 to 2", "2 to 3", ">3"];
    const rCounts = {{ r_counts|safe }};

    const commonOpts = {
        responsive: true, maintainAspectRatio: false,
        plugins: { legend: { display: false } },
        scales: {
            x: { ticks: { color: '#718096', maxTicksLimit: 8, font: {size: 10} }, grid: { color: 'rgba(255,255,255,.04)' } },
            y: { ticks: { color: '#718096', font: {size: 10} }, grid: { color: 'rgba(255,255,255,.06)' } }
        }
    };

    new Chart(document.getElementById('eqChart'), {
        type: 'line',
        data: { labels: eqDates, datasets: [{ data: eqVals, borderColor: '#48bb78', borderWidth: 1.5, fill: true, backgroundColor: 'rgba(72,187,120,.08)', pointRadius: 0 }] },
        options: commonOpts
    });

    new Chart(document.getElementById('ddChart'), {
        type: 'line',
        data: { labels: eqDates, datasets: [{ data: ddVals, borderColor: '#fc8181', borderWidth: 1.5, fill: true, backgroundColor: 'rgba(252,129,129,.08)', pointRadius: 0 }] },
        options: commonOpts
    });

    new Chart(document.getElementById('rChart'), {
        type: 'bar',
        data: { labels: rLabels, datasets: [{ data: rCounts, backgroundColor: 'rgba(99,179,237,.7)', borderRadius: 3 }] },
        options: commonOpts
    });
</script>
</body>
</html>
    """

    # 4a. Render Template
    template = Template(template_str)
    html_out = template.render(
        run_id=run_id,
        generated_at=datetime.utcnow().strftime("%Y-%m-%d %H:%M UTC"),
        net_ret=net_ret, max_dd=max_dd, profit_factor=profit_factor, win_rate=win_rate,
        expectancy=expectancy, final_bal=final_bal, winning_trades=winning_trades, losing_trades=losing_trades,
        gross_profit=gross_profit, gross_loss=gross_loss, avg_win=avg_win, avg_loss=avg_loss,
        max_wins=max_wins, max_losses=max_losses, prob_positive=prob_positive,
        ci_lower=ci_lower, ci_upper=ci_upper, sims=sims,
        trades=trades,
        eq_dates=json.dumps(eq_dates),
        eq_vals=json.dumps(eq_vals),
        dd_vals=json.dumps([d*100 for d in dd_vals]),
        r_counts=json.dumps(r_counts.tolist())
    )

    with open(out_dir / f"report_{run_id}.html", "w") as f:
        f.write(html_out)

    print(f"Reports generated in {out_dir.resolve()}")

if __name__ == "__main__":
    run_id = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
    gold_df, macro_data = load_data()
    signals = generate_signals(macro_data)

    # ============================================================
    # MONTHLY SIGNAL BACKTEST (the one that has edge)
    # ============================================================
    print("\nRunning MONTHLY Fisher backtest...")

    # Resample everything to monthly
    gold_monthly = gold_df['Exit_Price'].resample('ME').last()
    dovish_monthly = signals['is_dovish'].resample('ME').last().astype(bool)

    # Build monthly returns
    monthly_returns = gold_monthly.pct_change().shift(-1) * 100

    # Align all series
    df_monthly = pd.DataFrame({
        'is_dovish': dovish_monthly,
        'fwd_return': monthly_returns,
    }).dropna()

    # ============================================================
    # SIMULATE THE STRATEGY
    # ============================================================
    # Rules:
    #   - Enter on the last day of any Dovish month
    #   - Exit on the last day of the next month (hold 1 month)
    #   - No stop loss, no take profit
    #   - Size = 20% of account (equivalent to 1% risk per 4.92% monthly std dev)
    #   - Friction: 0.10% round trip

    initial_balance = 10000.0
    position_pct = 0.20
    friction_pct = 0.0010

    trades = []
    equity = [initial_balance]
    equity_dates = [df_monthly.index[0]]
    current_equity = initial_balance

    for i in range(len(df_monthly) - 1):
        if df_monthly['is_dovish'].iloc[i]:
            entry_date = df_monthly.index[i]
            exit_date = df_monthly.index[i + 1]

            gross_return = df_monthly['fwd_return'].iloc[i] / 100.0
            net_return = gross_return - friction_pct
            pnl_usd = current_equity * position_pct * net_return
            current_equity += pnl_usd

            trades.append({
                'trade_id': f"T{i}",
                'entry_time': entry_date,
                'exit_time': exit_date,
                'direction': 'long',
                'entry_price': float(gold_monthly.loc[entry_date]),
                'exit_price': float(gold_monthly.loc[exit_date]),
                'pnl_usd': float(pnl_usd),
                'r_multiple': float(net_return / 0.0492),
                'bars_held': 21,
                'exit_reason': 'monthly_hold',
                'session': 'monthly',
                'weekday': entry_date.day_name(),
                'entry_hour': 0,
            })
            equity.append(current_equity)
            equity_dates.append(exit_date)

    trades_df = pd.DataFrame(trades)
    daily_equity = pd.Series(equity, index=equity_dates)

    print(f"\n=== MONTHLY STRATEGY RESULTS ===")
    print(f"Total trades: {len(trades_df)}")
    if not trades_df.empty:
        print(f"Win rate: {(trades_df['pnl_usd'] > 0).mean() * 100:.1f}%")
        print(f"Final balance: ${current_equity:,.2f}")
        print(f"Net return: {(current_equity/initial_balance - 1) * 100:+.1f}%")

    # Generate the tearsheet with these results
    generate_reports(trades_df, daily_equity, run_id)
