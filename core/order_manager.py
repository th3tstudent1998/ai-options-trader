"""
core/order_manager.py  
"""

from __future__ import annotations
import csv, json, uuid
from dataclasses import dataclass, asdict
from datetime import datetime, date
from pathlib import Path
from typing import Optional
from loguru import logger

from core.technical_engine import TradeSignal


@dataclass
class Position:
    id: str
    strategy: str
    underlying: str
    legs: list[dict]
    entry_time: str
    entry_cost: float          # positive = debit paid, negative = credit received
    current_value: float = 0.0
    status: str = "OPEN"
    exit_time: Optional[str] = None
    exit_pnl: float = 0.0
    stop_loss_level: float = 0.0
    target_level: float = 0.0


class PositionBook:
    def __init__(self, trade_log_path: str = "logs/trades.csv"):
        self.positions: dict[str, Position] = {}
        self.log_path = Path(trade_log_path)
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        self._ensure_csv()

    def _ensure_csv(self):
        if not self.log_path.exists():
            with open(self.log_path, "w", newline="") as f:
                csv.DictWriter(f, fieldnames=[
                    "id", "strategy", "underlying", "legs",
                    "entry_time", "entry_cost", "status",
                    "exit_time", "exit_pnl"
                ]).writeheader()

    def add(self, pos: Position):
        self.positions[pos.id] = pos
        self._append_csv(pos)
        logger.info(f"Position opened: {pos.id} | {pos.strategy} | {pos.underlying}")

    def close(self, pos_id: str, exit_pnl: float, reason: str = ""):
        if pos_id not in self.positions:
            return
        pos          = self.positions[pos_id]
        pos.status   = "CLOSED"
        pos.exit_time = datetime.now().isoformat()
        pos.exit_pnl  = exit_pnl
        self._append_csv(pos, is_exit=True)
        logger.info(f"Closed {pos_id} | P&L ₹{exit_pnl:+,.0f} | {reason}")

    def open_positions(self) -> list[Position]:
        return [p for p in self.positions.values() if p.status == "OPEN"]

    def active_strategies(self) -> set[str]:
        """FIX: returns set of 'strategy:underlying' for duplicate guard."""
        return {
            f"{p.strategy}:{p.underlying}"
            for p in self.positions.values()
            if p.status == "OPEN"
        }

    def today_pnl(self) -> float:
        today = date.today().isoformat()
        return sum(
            p.exit_pnl for p in self.positions.values()
            if p.status == "CLOSED" and (p.exit_time or "")[:10] == today
        )

    def _append_csv(self, pos: Position, is_exit: bool = False):
        try:
            fields = ["id", "strategy", "underlying", "legs",
                      "entry_time", "entry_cost", "status",
                      "exit_time", "exit_pnl"]
            with open(self.log_path, "a", newline="") as f:
                d = asdict(pos)
                d["legs"] = json.dumps(d["legs"])
                csv.DictWriter(f, fieldnames=fields,
                               extrasaction="ignore").writerow(d)
        except Exception as e:
            logger.error(f"CSV write error: {e}")


class OrderManager:

    def __init__(self, broker, config: dict, alerts, position_book: PositionBook):
        self.broker       = broker
        self.config       = config
        self.alerts       = alerts
        self.book         = position_book
        self.auto_execute = config["broker"].get("auto_execute", False)
        self.risk         = config["risk"]

    # ── Risk gates ─────────────────────────────────────────────

    def _check_risk(self, signal: TradeSignal) -> tuple[bool, str]:
        # FIX: duplicate guard — don't re-enter same setup
        key = f"{signal.strategy}:{signal.underlying}"
        if key in self.book.active_strategies():
            return False, f"Already have open {signal.strategy} on {signal.underlying}"

        open_count = len(self.book.open_positions())
        if open_count >= self.risk["max_open_positions"]:
            return False, f"Max open positions ({open_count}) reached"

        # FIX: daily loss uses abs() comparison
        daily_loss = self.book.today_pnl()
        funds      = self.broker.get_funds()
        capital    = funds.get("total", self.config["budget"].get("total_capital", 1000))
        max_daily  = capital * self.risk["max_daily_loss_pct"] / 100
        if daily_loss < -abs(max_daily):
            return False, f"Daily loss limit ₹{max_daily:,.0f} hit — trading halted"

        if signal.reward_risk < self.risk.get("min_reward_risk_ratio", 0.8) and signal.reward_risk > 0:
            return False, f"R:R {signal.reward_risk:.2f}x below minimum"

        return True, "OK"

    def _stop_target_levels(self, entry_cost: float, signal: TradeSignal) -> tuple[float, float]:
        sl_pct  = self.risk.get("stop_loss_pct", 50) / 100
        tgt_cfg = self.config["strategies"].get(
            signal.strategy.lower().replace(" ", "_"), {}
        ).get("target_profit_pct", 60) / 100

        if entry_cost > 0:
            # Debit trade — SL when value drops 50%, target at cost × (1 + tgt_pct)
            stop   = round(entry_cost * sl_pct, 2)       # current_value < this → exit
            target = round(entry_cost * (1 + tgt_pct), 2) if signal.max_profit != float("inf") else 0
        else:
            # Credit trade — SL when premium paid back > entry_credit × 1.5
            stop   = round(abs(entry_cost) * (1 + sl_pct), 2)
            target = round(abs(entry_cost) * (1 - tgt_cfg), 2)
        return stop, target

    # ── Execution ──────────────────────────────────────────────

    def execute_signal(self, signal: TradeSignal) -> Optional[str]:
        ok, reason = self._check_risk(signal)
        if not ok:
            logger.warning(f"Risk gate: {reason}")
            return None

        pos_id      = f"AO-{datetime.now().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:4].upper()}"
        filled_legs = []

        for leg in signal.legs:
            order_id = self._place_leg(leg, pos_id)
            if order_id:
                filled_legs.append({**leg, "order_id": order_id})
            else:
                logger.error(f"Leg failed — unwinding {len(filled_legs)} filled legs")
                for fl in filled_legs:
                    self._unwind_leg(fl)
                self.alerts.alert_error(
                    f"Execution failed: {signal.strategy} {signal.underlying}. Unwound."
                )
                return None

        # Compute entry cost: positive for debit, negative for credit
        entry_cost = sum(
            l["price"] if l["action"] == "BUY" else -l["price"]
            for l in signal.legs
        )
        stop_lvl, tgt_lvl = self._stop_target_levels(entry_cost, signal)

        pos = Position(
            id               = pos_id,
            strategy         = signal.strategy,
            underlying       = signal.underlying,
            legs             = filled_legs,
            entry_time       = datetime.now().isoformat(),
            entry_cost       = entry_cost,
            stop_loss_level  = stop_lvl,
            target_level     = tgt_lvl,
        )
        self.book.add(pos)
        logger.success(f"Opened {pos_id} | {signal.strategy} | cost={entry_cost:+.2f}")
        return pos_id

    def _place_leg(self, leg: dict, tag: str) -> Optional[str]:
        if not self.auto_execute:
            fake = f"PAPER-{tag}-{leg['type']}{leg['strike']:.0f}"
            logger.info(
                f"[PAPER] {leg['action']} {leg['type']} {leg['strike']:,.0f} "
                f"@ ₹{leg['price']:.2f} × {leg['qty']} lots"
            )
            return fake
        try:
            params = {
                "symbol"          : leg["symbol"],
                "exchange"        : "NFO",
                "transaction_type": leg["action"],
                "quantity"        : leg["qty"],
                "order_type"      : "LIMIT",
                "price"           : leg["price"],
                "product"         : "MIS",
                "tag"             : tag,
            }
            return self.broker.place_order(params)
        except Exception as e:
            logger.error(f"Order placement failed: {e}")
            return None

    def _unwind_leg(self, leg: dict) -> None:
        reverse = "SELL" if leg["action"] == "BUY" else "BUY"
        try:
            self.broker.place_order({
                "symbol"          : leg["symbol"],
                "exchange"        : "NFO",
                "transaction_type": reverse,
                "quantity"        : leg["qty"],
                "order_type"      : "MARKET",   # FIX: always market for unwind
                "product"         : "MIS",
                "tag"             : "UNWIND",
            })
        except Exception as e:
            logger.error(f"Unwind failed for {leg.get('symbol')}: {e}")

    # ── Position monitoring ────────────────────────────────────

    def monitor_positions(self) -> None:
        for pos in self.book.open_positions():
            try:
                current = self._position_value(pos)
                pos.current_value = current

                if pos.entry_cost > 0:
                    # Debit strategy
                    pnl = current - pos.entry_cost
                    if current <= pos.stop_loss_level:
                        logger.warning(f"Debit SL hit: {pos.id} (value={current:.2f})")
                        self._close_position(pos, pnl, "Stop loss (50% drawdown)")
                    elif pos.target_level > 0 and current >= pos.target_level:
                        logger.info(f"Debit target hit: {pos.id}")
                        self._close_position(pos, pnl, "Target reached")
                else:
                    # Credit strategy
                    current_premium = abs(current)
                    pnl = abs(pos.entry_cost) - current_premium
                    if current_premium >= pos.stop_loss_level:
                        logger.warning(f"Credit SL hit: {pos.id}")
                        self._close_position(pos, pnl, "Stop loss (premium expanded)")
                    elif current_premium <= pos.target_level:
                        logger.info(f"Credit target hit: {pos.id}")
                        self._close_position(pos, pnl, "Target reached")

            except Exception as e:
                logger.error(f"Monitor error {pos.id}: {e}")

    def _position_value(self, pos: Position) -> float:
        """FIX: correct signed sum for all leg types."""
        total = 0.0
        for leg in pos.legs:
            try:
                ltp  = self.broker.get_ltp(leg["symbol"], "NFO")
                qty  = leg.get("qty", 1)
                sign = 1 if leg["action"] == "BUY" else -1
                total += sign * ltp * qty
            except Exception:
                pass
        return round(total, 2)

    def _close_position(self, pos: Position, pnl: float, reason: str) -> None:
        for leg in pos.legs:
            self._unwind_leg(leg)
        self.book.close(pos.id, pnl, reason)
        self.alerts.alert_exit(pos.underlying, pos.strategy, pnl, reason)

    def close_all_positions(self, reason: str = "EOD") -> None:
        for pos in self.book.open_positions():
            current = self._position_value(pos)
            pnl     = current - pos.entry_cost
            self._close_position(pos, pnl, reason)
        logger.info("All positions closed")
