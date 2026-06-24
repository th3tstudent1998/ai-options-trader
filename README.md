# AI Options Trading System

An automated options trading system for NSE/BSE indices, built in Python.
Scans for options setups using technical analysis, executes trades via Angel One's API,
and sends real-time alerts via Telegram.

## What it does

- Scans NIFTY, BANKNIFTY, FINNIFTY, NIFTY NEXT 50, and SENSEX for options setups
- Runs strategies: Iron Condor, Bull Put Spread, Bear Call Spread, Bull/Bear Spreads, Long Straddle
- Manages risk: stop-losses, position limits, daily loss limits
- Sends Telegram alerts for signals, executions, and daily P&L summary
- Web dashboard on `localhost:5000` showing live positions and scans

## Tech stack

- Python 3.10+
- Angel One SmartAPI (`smartapi-python`)
- `pandas` / `numpy` / `scipy` for technical analysis
- `flask` + `flask-socketio` for the live dashboard
- `loguru` for logging, `rich` for terminal output

## Setup

**1. Clone and install**

```bash
git clone https://github.com/yourusername/ai-options-trader.git
cd ai-options-trader

python -m venv venv
source venv/bin/activate       # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

Or on Windows, just run `setup.bat`.

**2. Set your credentials**

```bash
cp .env.example .env
# Edit .env and fill in your Angel One API key, client ID, MPIN, TOTP secret
# and your Telegram bot token + chat ID
```

Or put them directly in `config/config.yaml` — but `.env` is safer since it's gitignored.

**3. Configure the system**

Open `config/config.yaml` and review:
- `broker.auto_execute` — set `false` for paper trading, `true` for live
- `budget.total_capital` — your capital in ₹
- `watchlist` — which indices/stocks to scan
- `strategies.enabled` — which strategies to run
- `risk` — position limits and stop-loss settings

**4. Run**

```bash
# Paper trading (safe, no real orders)
python main.py --paper

# Run one scan and stop
python main.py --scan-once

# Live trading (requires auto_execute: true in config)
python main.py

# Just the dashboard
python main.py --dashboard-only
```

Dashboard: http://localhost:5000

## Project structure

```
├── main.py                  # entry point and trading engine
├── config/
│   └── config.yaml          # all settings
├── core/
│   ├── broker_manager.py    # Angel One API wrapper
│   ├── technical_engine.py  # RSI, SMA, BB, ATR, etc.
│   ├── order_manager.py     # order execution and position tracking
│   └── budget_manager.py    # lot sizing and capital allocation
├── strategies/
│   └── strategies.py        # signal generation for each strategy
├── alerts/
│   └── alert_manager.py     # Telegram and email alerts
├── dashboard/
│   └── app.py               # Flask/SocketIO web dashboard
└── logs/                    # trade logs (auto-created)
```

## Adding a broker

`core/broker_manager.py` has a `create_broker()` factory function.
To add a new broker, implement the same interface as `AngelOneBroker` and register it there.
The rest of the system doesn't know or care which broker is active.

## Disclaimer

This is a personal project for learning and experimentation.
Options trading involves real financial risk. Run in paper mode first.
Past performance of any strategy does not guarantee future results.
