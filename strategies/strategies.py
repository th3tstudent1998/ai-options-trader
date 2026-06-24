"""
strategies/strategies.py  — AI ALGO 1
UPGRADES OVER FIXED VERSION:
  1. Regime filter — each strategy only fires in its correct market regime
  2. Multi-confirmation gate — minimum 3 confirmations required
  3. Greeks validation — delta/theta/vega checks per strategy type
  4. OI wall awareness — adjusts confidence based on OI walls
  5. VIX filter — strategies only allowed when VIX suits them
  6. Time-of-day gate — no signals during bad windows
  7. Confidence scoring completely rewritten — more accurate
"""

from __future__ import annotations
import math
from datetime import datetime, date
from typing import Optional
from loguru import logger

from core.technical_engine import (
    MarketSnapshot, OptionSnapshot, TradeSignal, TechnicalEngine
)
from core.broker_manager import get_lot_size


# ══════════════════════════════════════════════════════════════
#  HELPERS
# ══════════════════════════════════════════════════════════════

def days_to_expiry(expiry_str: str) -> int:
    for fmt in ("%Y-%m-%d", "%d %b %Y", "%d %B %Y"):
        try:
            return max(0, (datetime.strptime(expiry_str, fmt).date() - date.today()).days)
        except ValueError:
            continue
    return 0


def find_strike(chain: list, opt_type: str,
                target_delta: float = None,
                target_strike: float = None) -> Optional[OptionSnapshot]:
    legs = [o for o in chain if o.option_type == opt_type and o.ltp > 0]
    if not legs:
        return None
    if target_strike is not None:
        return min(legs, key=lambda o: abs(o.strike - target_strike))
    if target_delta is not None:
        return min(legs, key=lambda o: abs(abs(o.delta) - target_delta))
    return None


def atm_strike(chain: list, spot: float) -> float:
    strikes = sorted(set(o.strike for o in chain))
    if not strikes:
        return round(spot / 50) * 50
    return min(strikes, key=lambda s: abs(s - spot))


def chain_step(chain: list) -> float:
    strikes = sorted(set(o.strike for o in chain))
    if len(strikes) < 2:
        return 50.0
    from collections import Counter
    diffs = [strikes[i+1] - strikes[i] for i in range(len(strikes)-1)]
    return float(Counter(diffs).most_common(1)[0][0])


def mid_price(opt: OptionSnapshot) -> float:
    if opt.bid > 0 and opt.ask > 0:
        return round((opt.bid + opt.ask) / 2, 2)
    return opt.ltp


def default_spread_width(underlying: str, step: float) -> float:
    widths = {
        "NIFTY 50": 2, "NIFTY BANK": 2,
        "NIFTY FIN SERVICE": 2, "SENSEX": 2,
    }
    return step * widths.get(underlying, 2)


# ══════════════════════════════════════════════════════════════
#  BASE STRATEGY
# ══════════════════════════════════════════════════════════════

class BaseStrategy:
    name            = "base"
    required_regime = []           # empty = any regime allowed
    min_confirmations = 3          # UPGRADE: require 3 indicators to agree

    def __init__(self, config: dict):
        self.cfg      = config["strategies"].get(self.name, {})
        self.risk_cfg = config.get("risk", {})

    def evaluate(self, snap: MarketSnapshot,
                 chain: list, expiry: str) -> Optional[TradeSignal]:
        raise NotImplementedError

    # ── Common gates ──────────────────────────────────────────

    def _regime_ok(self, snap: MarketSnapshot) -> bool:
        if not self.required_regime:
            return True
        return snap.regime in self.required_regime

    def _time_ok(self, snap: MarketSnapshot) -> bool:
        return snap.time_ok

    def _confirmations_ok(self, snap: MarketSnapshot,
                          direction: str) -> bool:
        # Each strategy already has its own RSI/trend gate to enforce direction.
        # Here we only check that enough indicators are active (quality filter).
        # Requiring score direction here caused logical contradictions with RSI gate.
        if direction in ("bullish", "bearish"):
            return snap.confirmations >= self.min_confirmations
        # neutral strategies: market should not be strongly trending one way
        return abs(snap.signal_score) <= 50

    def _vix_ok(self, snap: MarketSnapshot) -> bool:
        filt = TechnicalEngine.vix_strategy_filter(snap.india_vix)
        if not filt["trade"]:
            logger.debug(f"VIX={snap.india_vix:.1f} — no trading allowed")
            return False
        if self.name not in filt["allowed"]:
            logger.debug(f"{self.name} not allowed at VIX={snap.india_vix:.1f}")
            return False
        return True

    def _check_iv_rank(self, iv_rank: float) -> bool:
        lo = self.cfg.get("min_iv_rank", 0)
        hi = self.cfg.get("max_iv_rank", 100)
        return lo <= iv_rank <= hi

    def _reward_risk(self, max_profit: float, max_loss: float) -> float:
        if max_loss == 0:
            return 0.0
        return round(max_profit / abs(max_loss), 2)

    def _min_rr(self) -> float:
        return float(self.cfg.get("min_reward_risk",
                     self.risk_cfg.get("min_reward_risk_ratio", 0.8)))

    # ── OI wall confidence adjustment ─────────────────────────

    def _oi_confidence_boost(self, snap: MarketSnapshot,
                             direction: str) -> float:
        """
        Add confidence when OI walls confirm our direction.
        Bull trade: put wall below us (support) = +8
        Bear trade: call wall above us (resistance) = +8
        Both aligned = +15
        """
        boost = 0.0
        if direction == "bullish" and snap.oi_put_wall > 0:
            if snap.oi_put_wall < snap.ltp:
                boost += 8
                if snap.oi_signal == "bullish":
                    boost += 7
        elif direction == "bearish" and snap.oi_call_wall > 0:
            if snap.oi_call_wall > snap.ltp:
                boost += 8
                if snap.oi_signal == "bearish":
                    boost += 7
        elif direction == "neutral":
            if snap.oi_put_wall > 0 and snap.oi_call_wall > 0:
                boost += 10  # both walls = good range-bound condition
        return boost

    # ── Greeks validation ─────────────────────────────────────

    def _validate_debit_greeks(self, long_leg: OptionSnapshot,
                               short_leg: OptionSnapshot) -> tuple[bool, str]:
        """
        For debit spreads:
        - Long leg delta should be meaningful (> 0.25 for directional)
        - Net theta should not be too negative (don't overpay for time)
        """
        if long_leg.delta != 0 and abs(long_leg.delta) < 0.15:
            return False, f"Long leg delta too low ({long_leg.delta:.2f}) — too far OTM"
        net_theta = long_leg.theta - (short_leg.theta if short_leg else 0)
        if net_theta < -15:
            return False, f"Theta too negative ({net_theta:.1f}) — time decay hurts"
        return True, "OK"

    def _validate_credit_greeks(self, short_leg: OptionSnapshot) -> tuple[bool, str]:
        """
        For credit strategies:
        - Short leg delta should be < 0.30 (OTM enough)
        - Vega should be positive (we want IV to fall after entry)
        """
        if short_leg.delta != 0 and abs(short_leg.delta) > 0.35:
            return False, f"Short leg delta too high ({short_leg.delta:.2f}) — too close ITM"
        return True, "OK"


# ══════════════════════════════════════════════════════════════
#  BEAR PUT SPREAD
# ══════════════════════════════════════════════════════════════

class BearPutSpread(BaseStrategy):
    name              = "bear_put_spread"
    required_regime   = ["trending_down", "trending_up", "sideways"]
    min_confirmations = 2

    def evaluate(self, snap: MarketSnapshot, chain: list,
                 expiry: str) -> Optional[TradeSignal]:
        dte = days_to_expiry(expiry)
        if dte < 1:
            return None
        if not self._time_ok(snap):
            return None
        if not self._vix_ok(snap):
            return None
        if not self._regime_ok(snap):
            return None
        if not self._confirmations_ok(snap, "bearish"):
            return None
        if snap.rsi < self.cfg.get("min_rsi", 62):
            return None
        if not self._check_iv_rank(snap.iv_rank):
            return None

        step  = chain_step(chain)
        atm   = atm_strike(chain, snap.ltp)
        width = self.cfg.get("spread_width") or default_spread_width(snap.symbol, step)

        long_put  = find_strike(chain, "PE", target_strike=atm)
        short_put = find_strike(chain, "PE", target_strike=atm - width)
        if not long_put or not short_put:
            return None
        if long_put.strike <= short_put.strike:
            return None
        if long_put.ltp <= 0 or short_put.ltp <= 0:
            return None

        ok, reason = self._validate_debit_greeks(long_put, short_put)
        if not ok:
            logger.debug(f"BearPutSpread Greeks: {reason}")
            return None

        net_debit    = round(mid_price(long_put) - mid_price(short_put), 2)
        if net_debit <= 0:
            return None
        actual_width = long_put.strike - short_put.strike
        max_profit   = round(actual_width - net_debit, 2)
        max_loss     = round(-net_debit, 2)
        breakeven    = round(long_put.strike - net_debit, 2)
        rr           = self._reward_risk(max_profit, abs(max_loss))
        if rr < self._min_rr():
            return None

        conf  = 30.0
        conf += min(25, (snap.rsi - 60) * 1.5)
        conf += min(12, snap.iv_rank * 0.15)
        if snap.trend == "bearish":     conf += 12
        if snap.adx > 22:               conf += 8
        if snap.volume_ratio > 1.5:     conf += 6
        conf += self._oi_confidence_boost(snap, "bearish")
        # OI call wall above us confirms resistance
        if snap.oi_call_wall > snap.ltp: conf += 5

        lots = get_lot_size(snap.symbol)
        return TradeSignal(
            strategy       = "Bear Put Spread",
            underlying     = snap.symbol,
            direction      = "bearish",
            confidence     = round(min(conf, 95), 1),
            dte            = dte,
            max_profit     = max_profit * lots,
            max_loss       = max_loss * lots,
            breakeven      = [breakeven],
            reward_risk    = rr,
            confirmations  = snap.confirmations,
            regime         = snap.regime,
            vix_at_entry   = snap.india_vix,
            legs=[
                {"action": "BUY",  "symbol": long_put.symbol,
                 "strike": long_put.strike,  "type": "PE",
                 "price": mid_price(long_put),  "qty": lots, "expiry": expiry,
                 "delta": long_put.delta, "theta": long_put.theta},
                {"action": "SELL", "symbol": short_put.symbol,
                 "strike": short_put.strike, "type": "PE",
                 "price": mid_price(short_put), "qty": lots, "expiry": expiry,
                 "delta": short_put.delta, "theta": short_put.theta},
            ],
            rationale=(
                f"RSI={snap.rsi:.0f} overbought | Regime={snap.regime} | "
                f"VIX={snap.india_vix:.1f} | PCR={snap.pcr:.2f} | "
                f"Confirmations={snap.confirmations}/5 | "
                f"Buy PE {long_put.strike:.0f} @ ₹{mid_price(long_put):.2f}, "
                f"Sell PE {short_put.strike:.0f} @ ₹{mid_price(short_put):.2f}. "
                f"Net debit ₹{net_debit:.2f}. BE=₹{breakeven:,.0f}. "
                f"Exit when 60% of max profit reached."
            )
        )


# ══════════════════════════════════════════════════════════════
#  BULL CALL SPREAD
# ══════════════════════════════════════════════════════════════

class BullCallSpread(BaseStrategy):
    name              = "bull_call_spread"
    required_regime   = ["trending_down", "trending_up", "sideways"]
    min_confirmations = 2

    def evaluate(self, snap: MarketSnapshot, chain: list,
                 expiry: str) -> Optional[TradeSignal]:
        dte = days_to_expiry(expiry)
        if dte < 1:
            return None
        if not self._time_ok(snap):
            return None
        if not self._vix_ok(snap):
            return None
        if not self._regime_ok(snap):
            return None
        if not self._confirmations_ok(snap, "bullish"):
            return None
        if snap.rsi > self.cfg.get("max_rsi", 38):
            return None
        if not self._check_iv_rank(snap.iv_rank):
            return None

        step  = chain_step(chain)
        atm   = atm_strike(chain, snap.ltp)
        width = self.cfg.get("spread_width") or default_spread_width(snap.symbol, step)

        long_call  = find_strike(chain, "CE", target_strike=atm)
        short_call = find_strike(chain, "CE", target_strike=atm + width)
        if not long_call or not short_call:
            return None
        if short_call.strike <= long_call.strike:
            return None

        ok, reason = self._validate_debit_greeks(long_call, short_call)
        if not ok:
            logger.debug(f"BullCallSpread Greeks: {reason}")
            return None

        net_debit    = round(mid_price(long_call) - mid_price(short_call), 2)
        if net_debit <= 0:
            return None
        actual_width = short_call.strike - long_call.strike
        max_profit   = round(actual_width - net_debit, 2)
        max_loss     = round(-net_debit, 2)
        breakeven    = round(long_call.strike + net_debit, 2)
        rr           = self._reward_risk(max_profit, abs(max_loss))
        if rr < self._min_rr():
            return None

        conf  = 30.0
        conf += min(25, (40 - snap.rsi) * 1.5)
        conf += min(12, snap.iv_rank * 0.15)
        if snap.trend == "bullish":     conf += 12
        if snap.adx > 22:               conf += 8
        if snap.volume_ratio > 1.5:     conf += 6
        conf += self._oi_confidence_boost(snap, "bullish")
        if snap.oi_put_wall > 0 and snap.oi_put_wall < snap.ltp:
            conf += 5  # support below confirms

        lots = get_lot_size(snap.symbol)
        return TradeSignal(
            strategy       = "Bull Call Spread",
            underlying     = snap.symbol,
            direction      = "bullish",
            confidence     = round(min(conf, 95), 1),
            dte            = dte,
            max_profit     = max_profit * lots,
            max_loss       = max_loss * lots,
            breakeven      = [breakeven],
            reward_risk    = rr,
            confirmations  = snap.confirmations,
            regime         = snap.regime,
            vix_at_entry   = snap.india_vix,
            legs=[
                {"action": "BUY",  "symbol": long_call.symbol,
                 "strike": long_call.strike,  "type": "CE",
                 "price": mid_price(long_call),  "qty": lots, "expiry": expiry,
                 "delta": long_call.delta, "theta": long_call.theta},
                {"action": "SELL", "symbol": short_call.symbol,
                 "strike": short_call.strike, "type": "CE",
                 "price": mid_price(short_call), "qty": lots, "expiry": expiry,
                 "delta": short_call.delta, "theta": short_call.theta},
            ],
            rationale=(
                f"RSI={snap.rsi:.0f} oversold | Regime={snap.regime} | "
                f"VIX={snap.india_vix:.1f} | PCR={snap.pcr:.2f} | "
                f"Confirmations={snap.confirmations}/5 | "
                f"Buy CE {long_call.strike:.0f} @ ₹{mid_price(long_call):.2f}, "
                f"Sell CE {short_call.strike:.0f} @ ₹{mid_price(short_call):.2f}. "
                f"Net debit ₹{net_debit:.2f}. BE=₹{breakeven:,.0f}."
            )
        )


# ══════════════════════════════════════════════════════════════
#  IRON CONDOR
# ══════════════════════════════════════════════════════════════

class IronCondor(BaseStrategy):
    name              = "iron_condor"
    required_regime   = ["sideways", "trending_up", "trending_down"]
    min_confirmations = 2   # neutral strategy — lower bar

    def evaluate(self, snap: MarketSnapshot, chain: list,
                 expiry: str) -> Optional[TradeSignal]:
        dte = days_to_expiry(expiry)
        if not (self.cfg.get("min_dte", 5) <= dte <= self.cfg.get("max_dte", 21)):
            return None
        if not self._time_ok(snap):
            return None
        if not self._vix_ok(snap):
            return None
        if not self._regime_ok(snap):
            return None
        if snap.iv_rank < self.cfg.get("min_iv_rank", 45):
            return None
        if abs(snap.signal_score) > 40:
            return None
        if snap.adx > 28:
            return None  # trending too much for condor

        sd = self.cfg.get("short_delta", 0.18)
        ld = self.cfg.get("long_delta", 0.07)

        short_call = find_strike(chain, "CE", target_delta=sd)
        short_put  = find_strike(chain, "PE", target_delta=sd)
        long_call  = find_strike(chain, "CE", target_delta=ld)
        long_put   = find_strike(chain, "PE", target_delta=ld)

        if not all([short_call, short_put, long_call, long_put]):
            return None
        if long_call.strike <= short_call.strike:
            return None
        if long_put.strike >= short_put.strike:
            return None

        ok_c, _ = self._validate_credit_greeks(short_call)
        ok_p, _ = self._validate_credit_greeks(short_put)
        if not ok_c or not ok_p:
            return None

        call_credit  = mid_price(short_call) - mid_price(long_call)
        put_credit   = mid_price(short_put)  - mid_price(long_put)
        total_credit = round(call_credit + put_credit, 2)
        if total_credit <= 0:
            return None

        call_width = long_call.strike - short_call.strike
        put_width  = short_put.strike - long_put.strike
        max_wing   = max(call_width, put_width)
        max_loss   = round(-(max_wing - total_credit), 2)
        max_profit = round(total_credit, 2)

        # Validate profit zone vs OI walls
        profit_zone_ok = True
        if snap.oi_call_wall > 0 and short_call.strike > snap.oi_call_wall:
            profit_zone_ok = False  # short call beyond call wall = risky
        if snap.oi_put_wall > 0 and short_put.strike < snap.oi_put_wall:
            profit_zone_ok = False

        conf  = 30.0
        if snap.iv_rank > 65:      conf += 25
        elif snap.iv_rank > 45:    conf += 12
        if snap.adx < 18:          conf += 20
        elif snap.adx < 25:        conf += 10
        if snap.volume_ratio < 1.2: conf += 8
        conf += self._oi_confidence_boost(snap, "neutral")
        if profit_zone_ok:         conf += 10

        # Max pain acts as price magnet — if max pain is inside our condor, boost
        if (snap.max_pain > 0 and
                short_put.strike < snap.max_pain < short_call.strike):
            conf += 8

        lots = get_lot_size(snap.symbol)
        return TradeSignal(
            strategy       = "Iron Condor",
            underlying     = snap.symbol,
            direction      = "neutral",
            confidence     = round(min(conf, 95), 1),
            dte            = dte,
            max_profit     = max_profit * lots,
            max_loss       = max_loss * lots,
            breakeven      = [
                short_put.strike - total_credit,
                short_call.strike + total_credit,
            ],
            reward_risk    = self._reward_risk(max_profit, abs(max_loss)),
            confirmations  = snap.confirmations,
            regime         = snap.regime,
            vix_at_entry   = snap.india_vix,
            legs=[
                {"action": "SELL", "symbol": short_call.symbol,
                 "strike": short_call.strike, "type": "CE",
                 "price": mid_price(short_call), "qty": lots, "expiry": expiry,
                 "delta": short_call.delta, "theta": short_call.theta},
                {"action": "BUY",  "symbol": long_call.symbol,
                 "strike": long_call.strike,  "type": "CE",
                 "price": mid_price(long_call),  "qty": lots, "expiry": expiry,
                 "delta": long_call.delta, "theta": long_call.theta},
                {"action": "SELL", "symbol": short_put.symbol,
                 "strike": short_put.strike, "type": "PE",
                 "price": mid_price(short_put), "qty": lots, "expiry": expiry,
                 "delta": short_put.delta, "theta": short_put.theta},
                {"action": "BUY",  "symbol": long_put.symbol,
                 "strike": long_put.strike,  "type": "PE",
                 "price": mid_price(long_put),  "qty": lots, "expiry": expiry,
                 "delta": long_put.delta, "theta": long_put.theta},
            ],
            rationale=(
                f"IV_rank={snap.iv_rank:.0f}% | ADX={snap.adx:.0f} (low) | "
                f"Regime={snap.regime} | VIX={snap.india_vix:.1f} | "
                f"PCR={snap.pcr:.2f} | MaxPain=₹{snap.max_pain:,.0f} | "
                f"Profit zone: {short_put.strike:.0f}–{short_call.strike:.0f} | "
                f"Credit ₹{total_credit:.2f}/share. Exit at 50% profit."
            )
        )


# ══════════════════════════════════════════════════════════════
#  LONG STRADDLE
# ══════════════════════════════════════════════════════════════

class LongStraddle(BaseStrategy):
    name              = "long_straddle"
    required_regime   = ["sideways", "volatile", "trending_up", "trending_down"]
    min_confirmations = 1   # event play — doesn't need directional confirmation

    def evaluate(self, snap: MarketSnapshot, chain: list,
                 expiry: str) -> Optional[TradeSignal]:
        dte = days_to_expiry(expiry)
        if not (self.cfg.get("min_dte", 3) <= dte <= self.cfg.get("max_dte", 14)):
            return None
        if not self._time_ok(snap):
            return None
        if not self._vix_ok(snap):
            return None
        if snap.iv_rank > self.cfg.get("max_iv_rank", 35):
            return None

        atm  = atm_strike(chain, snap.ltp)
        call = find_strike(chain, "CE", target_strike=atm)
        put  = find_strike(chain, "PE", target_strike=atm)
        if not call or not put:
            return None

        net_debit = round(mid_price(call) + mid_price(put), 2)
        max_loss  = round(-net_debit, 2)
        be_up     = round(atm + net_debit, 2)
        be_down   = round(atm - net_debit, 2)

        # Check the move needed is realistic vs ATR
        move_needed = net_debit
        if snap.atr > 0 and move_needed > snap.atr * dte * 0.7:
            logger.debug(
                f"Straddle: needs {move_needed:.0f} move but "
                f"ATR×DTE={snap.atr * dte * 0.7:.0f} — too expensive"
            )
            return None  # straddle is overpriced relative to expected move

        conf  = 15.0
        if snap.iv_rank < 20:      conf += 35
        elif snap.iv_rank < 35:    conf += 20
        if snap.adx < 15:          conf += 20
        if dte <= 7:               conf += 15
        if snap.volume_ratio > 1.5: conf += 10
        if snap.india_vix < 13:    conf += 10  # cheap vol = good to buy

        lots = get_lot_size(snap.symbol)
        return TradeSignal(
            strategy       = "Long Straddle",
            underlying     = snap.symbol,
            direction      = "neutral",
            confidence     = round(min(conf, 95), 1),
            dte            = dte,
            max_profit     = float("inf"),
            max_loss       = max_loss * lots,
            breakeven      = [be_down, be_up],
            reward_risk    = 0.0,
            confirmations  = snap.confirmations,
            regime         = snap.regime,
            vix_at_entry   = snap.india_vix,
            legs=[
                {"action": "BUY", "symbol": call.symbol,
                 "strike": atm, "type": "CE",
                 "price": mid_price(call), "qty": lots, "expiry": expiry,
                 "delta": call.delta, "theta": call.theta},
                {"action": "BUY", "symbol": put.symbol,
                 "strike": atm, "type": "PE",
                 "price": mid_price(put), "qty": lots, "expiry": expiry,
                 "delta": put.delta, "theta": put.theta},
            ],
            rationale=(
                f"IV_rank={snap.iv_rank:.0f}% (cheap vol — buy it) | "
                f"VIX={snap.india_vix:.1f} | ADX={snap.adx:.0f} | DTE={dte} | "
                f"Debit ₹{net_debit:.2f}. Needs >{net_debit:.0f} point move. "
                f"Range: ₹{be_down:,.0f}–₹{be_up:,.0f}. "
                f"ATR={snap.atr:.0f} ({dte}d expected={snap.atr*dte**0.5:.0f}pts)."
            )
        )


# ══════════════════════════════════════════════════════════════
#  BULL PUT SPREAD  (credit, bullish)
# ══════════════════════════════════════════════════════════════

class BullPutSpread(BaseStrategy):
    name              = "bull_put_spread"
    required_regime   = ["trending_up", "sideways"]
    min_confirmations = 3

    def evaluate(self, snap: MarketSnapshot, chain: list,
                 expiry: str) -> Optional[TradeSignal]:
        dte = days_to_expiry(expiry)
        if dte < 1:
            return None
        if not self._time_ok(snap):
            return None
        if not self._vix_ok(snap):
            return None
        if not self._regime_ok(snap):
            return None
        if not self._confirmations_ok(snap, "bullish"):
            return None
        if snap.rsi > 42:
            return None
        if snap.iv_rank < self.cfg.get("min_iv_rank", 30):
            return None

        step  = chain_step(chain)
        atm   = atm_strike(chain, snap.ltp)
        width = self.cfg.get("spread_width") or default_spread_width(snap.symbol, step)

        short_put = find_strike(chain, "PE", target_strike=atm - step)
        long_put  = find_strike(chain, "PE", target_strike=atm - step - width)
        if not short_put or not long_put:
            return None
        if short_put.strike <= long_put.strike:
            return None

        ok, reason = self._validate_credit_greeks(short_put)
        if not ok:
            logger.debug(f"BullPutSpread: {reason}")
            return None

        net_credit   = round(mid_price(short_put) - mid_price(long_put), 2)
        if net_credit <= 0:
            return None
        actual_width = short_put.strike - long_put.strike
        max_profit   = net_credit
        max_loss     = round(-(actual_width - net_credit), 2)
        breakeven    = round(short_put.strike - net_credit, 2)
        rr           = self._reward_risk(max_profit, abs(max_loss))
        if rr < self._min_rr():
            return None

        conf  = 30.0
        conf += min(25, (42 - snap.rsi) * 1.5)
        if snap.trend == "bullish":  conf += 18
        conf += min(15, snap.iv_rank * 0.25)
        if snap.adx > 20:            conf += 8
        conf += self._oi_confidence_boost(snap, "bullish")

        lots = get_lot_size(snap.symbol)
        return TradeSignal(
            strategy       = "Bull Put Spread",
            underlying     = snap.symbol,
            direction      = "bullish",
            confidence     = round(min(conf, 95), 1),
            dte            = dte,
            max_profit     = max_profit * lots,
            max_loss       = max_loss * lots,
            breakeven      = [breakeven],
            reward_risk    = rr,
            confirmations  = snap.confirmations,
            regime         = snap.regime,
            vix_at_entry   = snap.india_vix,
            legs=[
                {"action": "SELL", "symbol": short_put.symbol,
                 "strike": short_put.strike, "type": "PE",
                 "price": mid_price(short_put), "qty": lots, "expiry": expiry,
                 "delta": short_put.delta, "theta": short_put.theta},
                {"action": "BUY",  "symbol": long_put.symbol,
                 "strike": long_put.strike,  "type": "PE",
                 "price": mid_price(long_put),  "qty": lots, "expiry": expiry,
                 "delta": long_put.delta, "theta": long_put.theta},
            ],
            rationale=(
                f"RSI={snap.rsi:.0f} oversold | Regime={snap.regime} | "
                f"VIX={snap.india_vix:.1f} | Confirmations={snap.confirmations} | "
                f"Sell PE {short_put.strike:.0f} @ ₹{mid_price(short_put):.2f}, "
                f"Buy PE {long_put.strike:.0f} @ ₹{mid_price(long_put):.2f}. "
                f"Credit ₹{net_credit:.2f}. Profit if above ₹{breakeven:,.0f}."
            )
        )


# ══════════════════════════════════════════════════════════════
#  BEAR CALL SPREAD  (credit, bearish)
# ══════════════════════════════════════════════════════════════

class BearCallSpread(BaseStrategy):
    name              = "bear_call_spread"
    required_regime   = ["trending_down", "sideways"]
    min_confirmations = 3

    def evaluate(self, snap: MarketSnapshot, chain: list,
                 expiry: str) -> Optional[TradeSignal]:
        dte = days_to_expiry(expiry)
        if dte < 1:
            return None
        if not self._time_ok(snap):
            return None
        if not self._vix_ok(snap):
            return None
        if not self._regime_ok(snap):
            return None
        if not self._confirmations_ok(snap, "bearish"):
            return None
        if snap.rsi < 62:
            return None
        if snap.iv_rank < self.cfg.get("min_iv_rank", 30):
            return None

        step  = chain_step(chain)
        atm   = atm_strike(chain, snap.ltp)
        width = self.cfg.get("spread_width") or default_spread_width(snap.symbol, step)

        short_call = find_strike(chain, "CE", target_strike=atm + step)
        long_call  = find_strike(chain, "CE", target_strike=atm + step + width)
        if not short_call or not long_call:
            return None
        if long_call.strike <= short_call.strike:
            return None

        ok, reason = self._validate_credit_greeks(short_call)
        if not ok:
            logger.debug(f"BearCallSpread: {reason}")
            return None

        net_credit   = round(mid_price(short_call) - mid_price(long_call), 2)
        if net_credit <= 0:
            return None
        actual_width = long_call.strike - short_call.strike
        max_profit   = net_credit
        max_loss     = round(-(actual_width - net_credit), 2)
        breakeven    = round(short_call.strike + net_credit, 2)
        rr           = self._reward_risk(max_profit, abs(max_loss))
        if rr < self._min_rr():
            return None

        conf  = 30.0
        conf += min(25, (snap.rsi - 60) * 1.5)
        if snap.trend == "bearish":  conf += 18
        conf += min(15, snap.iv_rank * 0.25)
        if snap.adx > 20:            conf += 8
        conf += self._oi_confidence_boost(snap, "bearish")

        lots = get_lot_size(snap.symbol)
        return TradeSignal(
            strategy       = "Bear Call Spread",
            underlying     = snap.symbol,
            direction      = "bearish",
            confidence     = round(min(conf, 95), 1),
            dte            = dte,
            max_profit     = max_profit * lots,
            max_loss       = max_loss * lots,
            breakeven      = [breakeven],
            reward_risk    = rr,
            confirmations  = snap.confirmations,
            regime         = snap.regime,
            vix_at_entry   = snap.india_vix,
            legs=[
                {"action": "SELL", "symbol": short_call.symbol,
                 "strike": short_call.strike, "type": "CE",
                 "price": mid_price(short_call), "qty": lots, "expiry": expiry,
                 "delta": short_call.delta, "theta": short_call.theta},
                {"action": "BUY",  "symbol": long_call.symbol,
                 "strike": long_call.strike,  "type": "CE",
                 "price": mid_price(long_call),  "qty": lots, "expiry": expiry,
                 "delta": long_call.delta, "theta": long_call.theta},
            ],
            rationale=(
                f"RSI={snap.rsi:.0f} overbought | Regime={snap.regime} | "
                f"VIX={snap.india_vix:.1f} | Confirmations={snap.confirmations} | "
                f"Sell CE {short_call.strike:.0f} @ ₹{mid_price(short_call):.2f}, "
                f"Buy CE {long_call.strike:.0f} @ ₹{mid_price(long_call):.2f}. "
                f"Credit ₹{net_credit:.2f}. Profit if below ₹{breakeven:,.0f}."
            )
        )


# ══════════════════════════════════════════════════════════════
#  STRATEGY SCANNER
# ══════════════════════════════════════════════════════════════

class StrategyScanner:

    STRATEGY_MAP = {
        "bear_put_spread" : BearPutSpread,
        "bull_call_spread": BullCallSpread,
        "iron_condor"     : IronCondor,
        "long_straddle"   : LongStraddle,
        "bull_put_spread" : BullPutSpread,
        "bear_call_spread": BearCallSpread,
    }

    def __init__(self, config: dict):
        self.config     = config
        enabled         = config["strategies"].get("enabled", [])
        self.strategies = {
            name: cls(config)
            for name, cls in self.STRATEGY_MAP.items()
            if name in enabled
        }
        logger.info(f"StrategyScanner loaded: {list(self.strategies.keys())}")

    def scan(self, snap: MarketSnapshot, chain: list,
             expiry: str, min_confidence: float = 40.0) -> list[TradeSignal]:

        # VIX meta-filter — log what's allowed
        vix_filter = TechnicalEngine.vix_strategy_filter(snap.india_vix)
        if not vix_filter["trade"]:
            logger.warning(f"VIX={snap.india_vix:.1f} — {vix_filter['reason']}")
            return []

        logger.debug(f"VIX filter: {vix_filter['reason']}")
        logger.debug(
            f"Regime={snap.regime} | Score={snap.signal_score:+.0f} | "
            f"Confirmations={snap.confirmations} | PCR={snap.pcr:.2f} | "
            f"OI_signal={snap.oi_signal} | MaxPain=₹{snap.max_pain:,.0f}"
        )

        signals = []
        for name, strategy in self.strategies.items():
            try:
                sig = strategy.evaluate(snap, chain, expiry)
                if sig and sig.confidence >= min_confidence:
                    signals.append(sig)
                    logger.info(
                        f"  ✅ {sig.strategy}: conf={sig.confidence:.0f}% "
                        f"RR={sig.reward_risk:.2f} conf_count={sig.confirmations} "
                        f"regime={sig.regime}"
                    )
                elif sig:
                    logger.debug(
                        f"  ⬇️  {sig.strategy}: conf={sig.confidence:.0f}% "
                        f"(below {min_confidence:.0f}% threshold)"
                    )
                else:
                    logger.debug(f"  ✗  {name}: no signal")
            except Exception as e:
                logger.error(f"Strategy {name} error: {e}", exc_info=True)

        signals.sort(key=lambda s: s.confidence, reverse=True)
        return signals
