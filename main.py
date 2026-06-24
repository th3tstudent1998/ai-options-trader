"""
main.py
=======
Entry point for the options trading system.

Usage:
    python main.py                   # live trading (requires auto_execute: true in config)
    python main.py --paper           # paper trading mode (no real orders)
    python main.py --scan-once       # run one scan cycle then stop
    python main.py --dashboard-only  # just the web dashboard, no trading
    python main.py --close-all       # close all open positions then exit
    python main.py --config path/to/other.yaml

All settings are in config/config.yaml. Credentials can also be set via
environment variables (see .env.example) — env vars take priority.
"""

import sys, os, argparse, signal, time, threading
from datetime import datetime, time as dtime, timedelta, date
from pathlib import Path

import yaml, schedule
from loguru import logger
from rich.console import Console
from rich.table import Table
from rich.panel import Panel
from rich import box

ROOT = Path(__file__).parent
sys.path.insert(0, str(ROOT))

from core.broker_manager   import create_broker, OPTION_CHAIN_NAMES
from core.technical_engine import TechnicalEngine
from core.order_manager    import OrderManager, PositionBook
from core.budget_manager   import BudgetManager
from strategies.strategies import StrategyScanner
from alerts.alert_manager  import AlertManager

console  = Console()
_running = True

# Indices that have weekly expiries on NSE
WEEKLY_EXPIRY = {"NIFTY 50", "NIFTY BANK", "NIFTY FIN SERVICE", "NIFTY MID SELECT", "NIFTY NEXT 50"}
BSE_INDICES   = {"SENSEX"}

# NSE/BSE market holidays — update each year
NSE_HOLIDAYS = {
    # 2025
    "2025-02-26", "2025-03-14", "2025-03-31", "2025-04-10",
    "2025-04-14", "2025-04-18", "2025-05-01", "2025-08-15",
    "2025-08-27", "2025-10-02", "2025-10-20", "2025-10-21",
    "2025-10-22", "2025-11-05", "2025-12-25",
    # 2026
    "2026-01-26", "2026-03-02", "2026-03-25", "2026-04-02",
    "2026-04-03", "2026-04-14", "2026-05-01", "2026-05-27",
    "2026-08-15", "2026-10-02", "2026-10-20", "2026-10-21",
    "2026-11-25", "2026-12-25",
}


# ── Config ───────────────────────────────────────────────────────

def load_config(path: str = "config/config.yaml") -> dict:
    with open(path) as f:
        cfg = yaml.safe_load(f)

    # Environment variables override config file — useful for CI/CD or Docker
    env_overrides = {
        ("alerts", "telegram", "bot_token"): "TELEGRAM_BOT_TOKEN",
        ("alerts", "telegram", "chat_id")  : "TELEGRAM_CHAT_ID",
        ("broker", "angelone", "api_key")  : "AO_API_KEY",
        ("broker", "angelone", "client_id"): "AO_CLIENT_ID",
        ("broker", "angelone", "mpin")     : "AO_MPIN",
        ("broker", "angelone", "totp_secret"): "AO_TOTP_SECRET",
    }
    for keys, env_var in env_overrides.items():
        val = os.getenv(env_var)
        if val:
            node = cfg
            for k in keys[:-1]:
                node = node.setdefault(k, {})
            node[keys[-1]] = val

    # Warn early if Telegram isn't set — saves confusion later
    tok = cfg.get("alerts", {}).get("telegram", {}).get("bot_token", "")
    if not tok or "YOUR" in str(tok):
        logger.warning("Telegram bot_token not configured — alerts will be skipped")

    return cfg


def setup_logging(cfg: dict):
    lc = cfg["logging"]
    Path(lc["file"]).parent.mkdir(parents=True, exist_ok=True)
    logger.remove()
    logger.add(
        sys.stdout,
        level=lc.get("level", "INFO"),
        format="<green>{time:HH:mm:ss}</green> | <level>{level: <8}</level> | {message}",
    )
    logger.add(
        lc["file"],
        level="DEBUG",
        rotation=lc.get("max_bytes", 10_485_760),
        retention=lc.get("backup_count", 5),
    )


# ── Market hours ─────────────────────────────────────────────────

def is_market_open(cfg: dict) -> bool:
    sc        = cfg["scanner"]
    now       = datetime.now()
    today_str = now.date().isoformat()

    if today_str in NSE_HOLIDAYS:
        logger.info(f"Market holiday ({today_str}) — skipping scan")
        return False

    t  = now.time()
    ot = dtime(*map(int, sc["market_open"].split(":")))
    ct = dtime(*map(int, sc["market_close"].split(":")))
    return now.weekday() < 5 and ot <= t <= ct


def should_avoid_time(cfg: dict) -> bool:
    """Returns True during open/close windows and optionally lunch."""
    tf  = cfg.get("time_filter", {})
    now = datetime.now().time()
    sc  = cfg["scanner"]
    ot  = dtime(*map(int, sc["market_open"].split(":")))
    ct  = dtime(*map(int, sc["market_close"].split(":")))

    open_buf = timedelta(minutes=tf.get("avoid_open_minutes", 30))
    eod_buf  = timedelta(minutes=tf.get("avoid_eod_minutes", 15))

    open_end = (datetime.combine(date.today(), ot) + open_buf).time()
    eod_start = (datetime.combine(date.today(), ct) - eod_buf).time()

    if now < open_end:
        return True
    if now >= eod_start:
        return True
    if tf.get("avoid_lunch") and dtime(13, 0) <= now <= dtime(14, 0):
        return True
    return False


# ── Banner ───────────────────────────────────────────────────────

def print_banner(paper: bool = True):
    mode = "[yellow]PAPER MODE[/yellow]" if paper else "[bold red]LIVE MODE[/bold red]"
    console.print(Panel(
        f"[bold cyan]AI Options Trading System[/bold cyan]\n"
        f"Mode: {mode}\n"
        f"Dashboard: http://localhost:5000",
        title="Starting up",
        border_style="cyan",
        box=box.ROUNDED,
    ))


# ── Engine ───────────────────────────────────────────────────────

class TradingEngine:

    def __init__(self, cfg: dict, paper_mode: bool = True):
        self.cfg        = cfg
        self.paper_mode = paper_mode
        self.broker     = create_broker(cfg)
        self.tech       = TechnicalEngine(cfg)
        self.budget     = BudgetManager(cfg)
        self.pos_book   = PositionBook()
        self.order_mgr  = OrderManager(cfg, self.broker, self.pos_book, paper_mode)
        self.alerts     = AlertManager(cfg)
        self.scanner    = StrategyScanner(cfg)
        self._monitor_running = False

    def start_sl_monitor(self):
        """Background thread that checks stop-loss levels every 30 seconds."""
        self._monitor_running = True
        def _loop():
            while self._monitor_running:
                try:
                    self.order_mgr.check_stop_losses(self.broker)
                except Exception as e:
                    logger.error(f"SL monitor error: {e}")
                time.sleep(30)
        threading.Thread(target=_loop, daemon=True, name="sl-monitor").start()
        logger.info("Stop-loss monitor started")

    def run_scan(self, single: bool = False):
        """Main scan loop — called on schedule or once if single=True."""
        if not is_market_open(self.cfg):
            logger.info("Market closed — skipping scan")
            return

        if should_avoid_time(self.cfg):
            logger.info("Avoiding open/close window — skipping scan")
            return

        watchlist = (
            self.cfg["watchlist"].get("indices", [])
            + self.cfg["watchlist"].get("stocks", [])
        )

        for symbol in watchlist:
            try:
                self._scan_symbol(symbol)
            except Exception as e:
                logger.error(f"Scan error for {symbol}: {e}")

    def _scan_symbol(self, symbol: str):
        exchange = "BSE" if symbol in BSE_INDICES else "NSE"
        spot     = self.broker.get_ltp(symbol, exchange)
        if not spot:
            logger.warning(f"No LTP for {symbol}")
            return

        hist = self.broker.get_historical(symbol, days=100, exchange=exchange)
        if not hist:
            logger.warning(f"No history for {symbol}")
            return

        indicators = self.tech.compute(hist, spot)
        if not indicators:
            return

        expiry = self.broker.get_nearest_expiry(symbol, spot,
                   min_dte=self.cfg["risk"].get("min_dte", 1))
        if not expiry:
            logger.warning(f"No valid expiry found for {symbol}")
            return

        chain = self.broker.get_option_chain(symbol, expiry, spot)
        if not chain:
            logger.warning(f"Empty option chain for {symbol} / {expiry}")
            return

        min_conf = self.cfg["scanner"].get("min_confidence", 50.0)
        signals  = self.scanner.scan(symbol, spot, indicators, chain, expiry)

        for sig in signals:
            if sig.confidence < min_conf:
                continue

            budget_check = self.budget.calculate_trade(sig)
            if not budget_check["fits"]:
                logger.info(f"[{symbol}] {sig.strategy} skipped — {budget_check['recommendation']}")
                continue

            open_positions = len([p for p in self.pos_book.positions.values()
                                  if p.status == "OPEN"])
            max_pos = self.cfg["risk"].get("max_open_positions", 2)
            if open_positions >= max_pos:
                logger.info(f"Max positions ({max_pos}) reached — skipping {sig.strategy}")
                break

            self.alerts.alert_signal(sig, budget_check)
            if not self.paper_mode and self.cfg["broker"].get("auto_execute"):
                self.order_mgr.execute_signal(sig, budget_check)

    def _get_daily_pnl(self) -> float:
        total = 0.0
        for pos in self.pos_book.positions.values():
            if pos.status in ("OPEN", "CLOSED"):
                total += getattr(pos, "realised_pnl", 0) + getattr(pos, "unrealised_pnl", 0)
        return total

    def daily_summary(self):
        try:
            self.alerts.alert_daily_summary(
                self.broker.get_positions(),
                self.broker.get_funds(),
                [p for p in self.pos_book.positions.values() if p.status == "CLOSED"],
            )
        except Exception as e:
            logger.error(f"Daily summary error: {e}")

    def shutdown(self):
        self._monitor_running = False
        self.order_mgr.close_all_positions("Shutdown")
        self.alerts.alert_info("Trading system stopped")


# ── Dashboard ────────────────────────────────────────────────────

def start_dashboard(engine=None):
    def _run():
        try:
            import dashboard.app as dash
            dash._engine = engine
            bt = threading.Thread(target=dash._broadcast_loop, daemon=True, name="ws-broadcast")
            bt.start()
            dash.socketio.run(dash.app, host="0.0.0.0", port=5000,
                              debug=False, use_reloader=False,
                              allow_unsafe_werkzeug=True)
        except Exception as e:
            logger.warning(f"Dashboard failed to start: {e}")
    threading.Thread(target=_run, daemon=True, name="dashboard").start()
    time.sleep(2)
    logger.info("Dashboard running at http://localhost:5000")


# ── Entry point ──────────────────────────────────────────────────

def main():
    global _running

    parser = argparse.ArgumentParser(description="AI Options Trading System")
    parser.add_argument("--paper",          action="store_true", help="Paper trading — no real orders")
    parser.add_argument("--scan-once",      action="store_true", help="Run one scan then exit")
    parser.add_argument("--dashboard-only", action="store_true", help="Web dashboard only")
    parser.add_argument("--close-all",      action="store_true", help="Close all positions then exit")
    parser.add_argument("--config", default="config/config.yaml", help="Path to config YAML")
    args = parser.parse_args()

    cfg = load_config(args.config)
    setup_logging(cfg)

    paper = args.paper or not cfg["broker"].get("auto_execute", False)
    print_banner(paper=paper)

    if args.dashboard_only:
        import dashboard.app as dash
        logger.info("Dashboard only mode — http://localhost:5000")
        dash.socketio.run(dash.app, host="0.0.0.0", port=5000,
                          debug=False, use_reloader=False,
                          allow_unsafe_werkzeug=True)
        return

    engine = TradingEngine(cfg, paper_mode=paper)
    engine.start_sl_monitor()
    start_dashboard(engine)

    if args.close_all:
        engine.order_mgr.close_all_positions("Manual close-all")
        return

    if args.scan_once:
        engine.run_scan(single=True)
        input("\nDashboard at http://localhost:5000 — press Enter to exit...")
        return

    def _stop(sig, frame):
        global _running
        _running = False

    signal.signal(signal.SIGINT,  _stop)
    signal.signal(signal.SIGTERM, _stop)

    interval = cfg["scanner"]["interval_seconds"]
    schedule.every(interval).seconds.do(engine.run_scan)
    if cfg["scanner"].get("pre_market_scan"):
        schedule.every().day.at("09:15").do(engine.run_scan, single=True)
    schedule.every().day.at(
        cfg["alerts"].get("summary_time", "15:35")
    ).do(engine.daily_summary)

    logger.info(f"Scanning every {interval}s · Ctrl+C to stop")
    engine.run_scan()

    while _running:
        schedule.run_pending()
        time.sleep(1)

    engine.shutdown()


if __name__ == "__main__":
    main()
