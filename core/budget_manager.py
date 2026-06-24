"""
core/budget_manager.py  
"""
from __future__ import annotations
from loguru import logger
from core.broker_manager import get_lot_size


class BudgetManager:

    def __init__(self, config: dict):
        cfg          = config.get("budget", {})
        self.total   = float(cfg.get("total_capital", 1000))
        self.max_pct = float(cfg.get("max_per_trade_pct", 40)) / 100
        self.max_trade = round(self.total * self.max_pct, 2)
        self.reserve   = round(self.total * (1 - self.max_pct), 2)

    def calculate_trade(self, signal) -> dict:
        if not signal.legs:
            return self._no_fit("No legs in signal")

        lot_size = get_lot_size(signal.underlying)

        # Capital required per lot
        buy_premium = sum(
            l.get("price", 0) for l in signal.legs if l.get("action") == "BUY"
        )
        sell_premium = sum(
            l.get("price", 0) for l in signal.legs if l.get("action") == "SELL"
        )

        if buy_premium > 0 and sell_premium > 0:
            # Debit spread — net debit is the capital at risk
            net_debit = max(0.0, buy_premium - sell_premium)
            capital_1lot = net_debit * lot_size
        elif buy_premium > 0:
            # Pure long (straddle/strangle buy)
            capital_1lot = buy_premium * lot_size
        else:
            # Pure credit — use max loss as margin proxy
            if signal.max_loss != 0:
                capital_1lot = abs(signal.max_loss) / lot_size * lot_size
            else:
                capital_1lot = sell_premium * lot_size * 2  # rough margin estimate

        capital_1lot = round(capital_1lot, 2)

        if capital_1lot <= 0:
            return self._no_fit("Cannot compute trade cost")

        if capital_1lot > self.max_trade:
            return self._no_fit(
                f"Needs ₹{capital_1lot:,.0f}/lot but budget allows ₹{self.max_trade:,.0f}. "
                f"Need ₹{capital_1lot - self.max_trade:,.0f} more capital."
            )

        lots       = lot_size          # 1 full lot = lot_size units (e.g. 75 for NIFTY)
        total_cost = capital_1lot      # already the cost for exactly 1 lot
        scale      = 1.0               # already scaled in strategies.py

        mp = abs(signal.max_profit) if signal.max_profit != float("inf") else None
        ml = abs(signal.max_loss)

        adj_legs = [{**leg, "qty": lot_size} for leg in signal.legs]

        return {
            "fits"         : True,
            "lots"         : lots,
            "lot_size"     : lot_size,
            "total_cost"   : total_cost,
            "max_profit"   : mp,
            "max_loss"     : ml,
            "cost_per_lot" : capital_1lot,
            "budget_used"  : round(total_cost / self.total * 100, 1),
            "budget_left"  : round(self.total - total_cost, 2),
            "recommendation": self._rec(signal, lots, total_cost, mp, ml),
            "legs"         : adj_legs,
        }

    def _rec(self, signal, lots, cost, mp, ml) -> str:
        mp_str = f"₹{mp:,.0f}" if mp else "Unlimited"
        tgt_pct = 60 if signal.direction != "neutral" else 50
        lines = [
            f"✅ FITS ₹{self.total:,.0f} BUDGET",
            f"",
            f"Strategy  : {signal.strategy}",
            f"Direction : {signal.direction.upper()}",
            f"DTE       : {signal.dte} days",
            f"",
            f"Capital   : ₹{cost:,.0f}  ({round(cost/self.total*100):.0f}% of budget)",
            f"Reserve   : ₹{self.total - cost:,.0f}",
            f"",
            f"Max Profit: {mp_str}",
            f"Max Loss  : ₹{ml:,.0f}",
            f"",
            f"EXIT RULES:",
            f"  Take profit at {tgt_pct}% of max profit",
            f"  Stop loss if premium drops 50%",
            f"  Exit 1 day before expiry always",
        ]
        return "\n".join(lines)

    def _no_fit(self, reason: str) -> dict:
        return {
            "fits"         : False,
            "lots"         : 0,
            "lot_size"     : 0,
            "total_cost"   : 0,
            "max_profit"   : 0,
            "max_loss"     : 0,
            "cost_per_lot" : 0,
            "budget_used"  : 0,
            "budget_left"  : self.total,
            "recommendation": f"❌ Doesn't fit: {reason}",
            "legs"         : [],
        }

    def summary(self) -> str:
        return (f"Budget ₹{self.total:,.0f} | "
                f"Max/trade ₹{self.max_trade:,.0f} | "
                f"Reserve ₹{self.reserve:,.0f}")
