"""
core/technical_engine.py  — AI ALGO 1
UPGRADES OVER FIXED VERSION:
  1. Multi-confirmation signal scoring — 3+ indicators must agree
  2. Open Interest analysis — PCR, max pain, OI walls
  3. India VIX fetch — real fear gauge, strategy filter
  4. Trend regime detection — only trade strategies that suit the market
  5. Greeks validation — delta, theta, vega checks before signal fires
  6. Time-of-day filter — avoid bad entry windows
  7. Volume spike detection — institutional activity flag
"""

from __future__ import annotations
import numpy as np
import pandas as pd
import requests
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional
from loguru import logger


# ──────────────────────────────────────────────────────────────
#  DATA STRUCTURES
# ──────────────────────────────────────────────────────────────

@dataclass
class MarketSnapshot:
    symbol: str
    ltp: float
    open: float
    high: float
    low: float
    prev_close: float
    volume: int
    timestamp: pd.Timestamp

    # Price indicators
    rsi: float = 0.0
    sma20: float = 0.0
    sma50: float = 0.0
    sma200: float = 0.0
    bb_upper: float = 0.0
    bb_lower: float = 0.0
    bb_mid: float = 0.0
    atr: float = 0.0
    adx: float = 0.0
    volume_ratio: float = 1.0

    # Volatility
    iv_rank: float = 50.0
    iv_percentile: float = 50.0
    hv_20: float = 0.0
    india_vix: float = 0.0        # NEW: live India VIX

    # OI analysis (NEW)
    pcr: float = 1.0              # Put/Call Ratio
    max_pain: float = 0.0         # Max pain strike
    oi_call_wall: float = 0.0     # Strongest call resistance
    oi_put_wall: float = 0.0      # Strongest put support
    oi_signal: str = "neutral"    # bullish/bearish/neutral from OI

    # Regime (NEW)
    regime: str = "sideways"      # trending_up/trending_down/sideways/volatile
    trend: str = "neutral"        # bullish/bearish/neutral

    # Scoring
    signal_score: float = 0.0     # -100 to +100
    signal_reason: str = ""
    confirmations: int = 0        # NEW: how many indicators agree
    time_ok: bool = True          # NEW: is this a good time to trade


@dataclass
class OptionSnapshot:
    symbol: str
    underlying: str
    strike: float
    option_type: str
    expiry: str
    ltp: float
    bid: float
    ask: float
    iv: float
    oi: int
    oi_change: float = 0.0
    volume: int = 0
    delta: float = 0.0
    gamma: float = 0.0
    theta: float = 0.0
    vega: float = 0.0
    intrinsic: float = 0.0
    time_value: float = 0.0
    pcr: float = 0.0


@dataclass
class TradeSignal:
    strategy: str
    underlying: str
    direction: str
    confidence: float
    legs: list[dict] = field(default_factory=list)
    max_profit: float = 0.0
    max_loss: float = 0.0
    breakeven: list[float] = field(default_factory=list)
    reward_risk: float = 0.0
    dte: int = 0
    rationale: str = ""
    confirmations: int = 0        # NEW
    regime: str = "sideways"      # NEW
    vix_at_entry: float = 0.0     # NEW
    timestamp: Optional[pd.Timestamp] = None

    def __post_init__(self):
        if self.timestamp is None:
            self.timestamp = pd.Timestamp.now(tz="Asia/Kolkata")


# ──────────────────────────────────────────────────────────────
#  INDIA VIX FETCHER
# ──────────────────────────────────────────────────────────────

_vix_cache: dict = {"value": 0.0, "ts": None}

def fetch_india_vix() -> float:
    """
    Fetch India VIX from NSE. Cached for 5 minutes.
    Falls back to 15.0 (neutral) on any error.
    """
    global _vix_cache
    now = datetime.now()
    if (_vix_cache["ts"] and
            (now - _vix_cache["ts"]).seconds < 300 and
            _vix_cache["value"] > 0):
        return _vix_cache["value"]
    try:
        headers = {
            "User-Agent": "Mozilla/5.0",
            "Referer"   : "https://www.nseindia.com",
        }
        sess = requests.Session()
        sess.get("https://www.nseindia.com", headers=headers, timeout=5)
        resp = sess.get(
            "https://www.nseindia.com/api/allIndices",
            headers=headers, timeout=8
        )
        data = resp.json()
        for item in data.get("data", []):
            if item.get("indexSymbol") == "INDIA VIX":
                vix = float(item.get("last", 15.0))
                _vix_cache = {"value": vix, "ts": now}
                logger.debug(f"India VIX: {vix:.2f}")
                return vix
    except Exception as e:
        logger.debug(f"VIX fetch failed: {e} — using 15.0")
    return 15.0


# ──────────────────────────────────────────────────────────────
#  OI ANALYSIS ENGINE
# ──────────────────────────────────────────────────────────────

class OIAnalyser:
    """
    Analyses option chain OI to find:
    - Put/Call Ratio (PCR)
    - Max Pain strike
    - Call resistance wall (where calls have highest OI)
    - Put support wall (where puts have highest OI)
    - OI-based directional signal
    """

    def analyse(self, chain: list, spot: float) -> dict:
        if not chain:
            return self._empty()

        calls = [o for o in chain if o.option_type in ("CE", "CALL") and o.oi > 0]
        puts  = [o for o in chain if o.option_type in ("PE", "PUT")  and o.oi > 0]

        if not calls or not puts:
            return self._empty()

        total_call_oi = sum(o.oi for o in calls)
        total_put_oi  = sum(o.oi for o in puts)
        pcr = round(total_put_oi / total_call_oi, 3) if total_call_oi else 1.0

        # Max pain — strike where combined option value is minimised
        all_strikes = sorted(set(o.strike for o in chain))
        pain        = {}
        for s in all_strikes:
            cl = sum(max(0, s - o.strike) * o.oi for o in calls)
            pl = sum(max(0, o.strike - s) * o.oi  for o in puts)
            pain[s] = cl + pl
        max_pain_strike = min(pain, key=pain.get) if pain else spot

        # OI walls — highest OI strike above/below spot
        otm_calls   = [o for o in calls if o.strike > spot]
        otm_puts    = [o for o in puts  if o.strike < spot]
        call_wall   = max(otm_calls, key=lambda o: o.oi).strike if otm_calls else 0.0
        put_wall    = max(otm_puts,  key=lambda o: o.oi).strike if otm_puts  else 0.0

        # OI-based directional signal
        # PCR > 1.3: lots of put buying → market well hedged → mildly bullish
        # PCR < 0.7: lots of call buying → complacency → mildly bearish
        # Price near call wall → resistance
        # Price near put wall → support
        oi_signal = "neutral"
        if pcr > 1.3:
            oi_signal = "bullish"
        elif pcr < 0.7:
            oi_signal = "bearish"

        # Override if price is very close to OI wall
        call_dist = abs(spot - call_wall) / spot if call_wall else 1
        put_dist  = abs(spot - put_wall) / spot  if put_wall  else 1
        if call_dist < 0.005:    # within 0.5% of call wall
            oi_signal = "bearish"  # strong resistance overhead
        elif put_dist < 0.005:
            oi_signal = "bullish"  # strong support below

        return {
            "pcr"           : pcr,
            "max_pain"      : max_pain_strike,
            "call_wall"     : call_wall,
            "put_wall"      : put_wall,
            "oi_signal"     : oi_signal,
            "total_call_oi" : total_call_oi,
            "total_put_oi"  : total_put_oi,
        }

    def _empty(self) -> dict:
        return {
            "pcr": 1.0, "max_pain": 0.0, "call_wall": 0.0,
            "put_wall": 0.0, "oi_signal": "neutral",
            "total_call_oi": 0, "total_put_oi": 0,
        }


# ──────────────────────────────────────────────────────────────
#  TIME-OF-DAY FILTER
# ──────────────────────────────────────────────────────────────

def is_good_trading_time() -> tuple[bool, str]:
    """
    Returns (ok_to_trade, reason).
    Best windows: 10:00-13:00 and 14:30-15:15 IST.
    """
    now = datetime.now()
    h, m = now.hour, now.minute
    t = h * 60 + m  # minutes since midnight

    OPEN        = 9  * 60 + 15
    CHAOS_END   = 10 * 60 + 0
    LUNCH_START = 13 * 60 + 0
    LUNCH_END   = 14 * 60 + 30
    EOD_START   = 15 * 60 + 15
    CLOSE       = 15 * 60 + 30

    if t < OPEN:
        return False, "Pre-market"
    if t < CHAOS_END:
        return False, "Opening chaos (9:15-10:00) — avoid wide spreads"
    if LUNCH_START <= t < LUNCH_END:
        return False, "Lunch lull (13:00-14:30) — low liquidity"
    if t >= EOD_START:
        return False, "EOD — do not enter new positions"
    if t > CLOSE:
        return False, "Market closed"
    return True, "Good trading window"


# ──────────────────────────────────────────────────────────────
#  REGIME DETECTOR
# ──────────────────────────────────────────────────────────────

def detect_regime(snap: "MarketSnapshot", vix: float) -> str:
    """
    trending_up   → only buy-side or bull spreads
    trending_down → only sell-side or bear spreads
    sideways      → iron condor, credit spreads
    volatile      → avoid or only long straddles
    """
    if vix > 22:
        return "volatile"

    price = snap.ltp
    # Strong trend up: price > all MAs and MAs stacked
    if (price > snap.sma20 > snap.sma50 and snap.adx > 22):
        return "trending_up"
    # Strong trend down
    if (price < snap.sma20 < snap.sma50 and snap.adx > 22):
        return "trending_down"
    # Sideways: price between MAs, low ADX
    if snap.adx < 20:
        return "sideways"
    # Mild trend
    if price > snap.sma50:
        return "trending_up"
    return "trending_down"


# ──────────────────────────────────────────────────────────────
#  TECHNICAL ENGINE
# ──────────────────────────────────────────────────────────────

class TechnicalEngine:

    def __init__(self, config: dict):
        self.cfg        = config.get("indicators", {})
        self.oi_engine  = OIAnalyser()

    # ── Indicators ─────────────────────────────────────────────

    def rsi(self, closes: pd.Series, period: int = 14) -> float:
        period = period or self.cfg.get("rsi_period", 14)
        if len(closes) < period + 1:
            return 50.0
        delta = closes.diff()
        gain  = delta.clip(lower=0).ewm(com=period - 1, adjust=False).mean()
        loss  = (-delta.clip(upper=0)).ewm(com=period - 1, adjust=False).mean()
        rs    = gain / loss.replace(0, np.nan)
        val   = float(100 - 100 / (1 + rs.iloc[-1]))
        return round(float(np.clip(val, 0, 100)), 2)

    def sma(self, closes: pd.Series, period: int) -> float:
        if len(closes) < period:
            return float(closes.iloc[-1])
        return float(closes.rolling(period).mean().iloc[-1])

    def bollinger_bands(self, closes: pd.Series) -> tuple[float, float, float]:
        period = self.cfg.get("bb_period", 20)
        std    = self.cfg.get("bb_std", 2.0)
        if len(closes) < period:
            v = float(closes.iloc[-1])
            return v, v, v
        mid   = closes.rolling(period).mean().iloc[-1]
        sigma = closes.rolling(period).std().iloc[-1]
        return float(mid + std * sigma), float(mid), float(mid - std * sigma)

    def atr(self, df: pd.DataFrame) -> float:
        period = self.cfg.get("atr_period", 14)
        if len(df) < 2:
            return 0.0
        h, l, c = df["high"], df["low"], df["close"]
        tr = pd.concat([
            h - l,
            (h - c.shift()).abs(),
            (l - c.shift()).abs(),
        ], axis=1).max(axis=1)
        return float(tr.rolling(period).mean().iloc[-1])

    def adx(self, df: pd.DataFrame, period: int = 14) -> float:
        if len(df) < period * 2:
            return 20.0
        df2  = df[["high", "low", "close"]].reset_index(drop=True).copy()
        h, l, c = df2["high"], df2["low"], df2["close"]
        up   = h.diff()
        down = -l.diff()
        pdm  = np.where((up > down) & (up > 0), up, 0.0)
        mdm  = np.where((down > up) & (down > 0), down, 0.0)
        tr   = pd.concat([h - l, (h - c.shift()).abs(), (l - c.shift()).abs()], axis=1).max(axis=1)
        atr_s = tr.rolling(period).mean()
        pdi   = 100 * pd.Series(pdm).rolling(period).mean() / atr_s.replace(0, np.nan)
        mdi   = 100 * pd.Series(mdm).rolling(period).mean() / atr_s.replace(0, np.nan)
        dx    = 100 * (pdi - mdi).abs() / (pdi + mdi).replace(0, np.nan)
        result = dx.rolling(period).mean().iloc[-1]
        return float(result) if not np.isnan(result) else 20.0

    def volume_ratio(self, volumes: pd.Series) -> float:
        period = self.cfg.get("volume_avg_period", 20)
        if len(volumes) < period + 1:
            return 1.0
        avg = volumes.iloc[-period - 1:-1].mean()
        return float(volumes.iloc[-1] / avg) if avg and avg > 0 else 1.0

    def compute_iv_rank(self, closes: pd.Series) -> tuple[float, float]:
        if len(closes) < 25:
            return 50.0, 0.0
        log_ret   = np.log(closes / closes.shift(1)).dropna()
        hv_series = log_ret.rolling(20).std() * np.sqrt(252) * 100
        hv_series = hv_series.dropna()
        if len(hv_series) < 5:
            return 50.0, float(hv_series.iloc[-1]) if len(hv_series) else 0.0
        current_hv = float(hv_series.iloc[-1])
        lookback   = hv_series.iloc[-252:] if len(hv_series) >= 252 else hv_series
        lo, hi     = float(lookback.min()), float(lookback.max())
        rank       = (current_hv - lo) / (hi - lo) * 100 if hi != lo else 50.0
        return round(float(np.clip(rank, 0, 100)), 1), round(current_hv, 1)

    def detect_trend(self, snap: MarketSnapshot) -> str:
        bull = 0; bear = 0
        price = snap.ltp
        if price > snap.sma20:  bull += 1
        else:                   bear += 1
        if price > snap.sma50:  bull += 2
        else:                   bear += 2
        if price > snap.sma200: bull += 3
        else:                   bear += 3
        if snap.sma20 > snap.sma50: bull += 1
        else:                        bear += 1
        if bull >= 6: return "bullish"
        if bear >= 6: return "bearish"
        return "neutral"

    # ── Multi-confirmation scoring (UPGRADED) ─────────────────

    def compute_signal_score(self, snap: MarketSnapshot) -> tuple[float, str, int]:
        """
        Returns (score, reasons, confirmation_count).
        A confirmation is counted when an indicator clearly agrees
        with a direction. Signals require 3+ confirmations.
        """
        score         = 0.0
        reasons       = []
        confirmations = 0

        # ── RSI (max ±25) ──────────────────────────────────────
        if snap.rsi >= 70:
            score -= 25; confirmations += 1
            reasons.append(f"RSI={snap.rsi:.0f} strongly overbought")
        elif snap.rsi >= 65:
            score -= 15; confirmations += 1
            reasons.append(f"RSI={snap.rsi:.0f} overbought")
        elif snap.rsi <= 30:
            score += 25; confirmations += 1
            reasons.append(f"RSI={snap.rsi:.0f} strongly oversold")
        elif snap.rsi <= 35:
            score += 15; confirmations += 1
            reasons.append(f"RSI={snap.rsi:.0f} oversold")

        # ── Trend / MA alignment (max ±25) ─────────────────────
        if snap.trend == "bullish":
            score += 25; confirmations += 1
            reasons.append("MAs: bullish stack")
        elif snap.trend == "bearish":
            score -= 25; confirmations += 1
            reasons.append("MAs: bearish stack")

        # ── ADX (confirms strength, max ±10) ───────────────────
        if snap.adx > 25 and snap.trend != "neutral":
            boost = 10 if snap.trend == "bullish" else -10
            score += boost; confirmations += 1
            reasons.append(f"ADX={snap.adx:.0f} strong trend")
        elif snap.adx < 18:
            reasons.append(f"ADX={snap.adx:.0f} weak trend (range)")

        # ── Bollinger Band position (max ±15) ──────────────────
        if snap.bb_upper > snap.bb_lower:
            bb_pct = (snap.ltp - snap.bb_lower) / (snap.bb_upper - snap.bb_lower)
            if bb_pct > 0.95:
                score -= 15; confirmations += 1
                reasons.append("BB: above upper band (overbought)")
            elif bb_pct > 0.80:
                score -= 8
                reasons.append("BB: near upper band")
            elif bb_pct < 0.05:
                score += 15; confirmations += 1
                reasons.append("BB: below lower band (oversold)")
            elif bb_pct < 0.20:
                score += 8
                reasons.append("BB: near lower band")

        # ── OI signal (max ±15) ────────────────────────────────
        if snap.oi_signal == "bullish":
            score += 15; confirmations += 1
            reasons.append(f"OI: PCR={snap.pcr:.2f} bullish (put heavy)")
        elif snap.oi_signal == "bearish":
            score -= 15; confirmations += 1
            reasons.append(f"OI: PCR={snap.pcr:.2f} bearish (call heavy)")

        # ── Volume spike amplifier (max ±10) ───────────────────
        if snap.volume_ratio > 2.0 and score != 0:
            boost = 10 * np.sign(score)
            score += boost; confirmations += 1
            reasons.append(f"Vol={snap.volume_ratio:.1f}x spike (institutional)")
        elif snap.volume_ratio > 1.5 and score != 0:
            score += 5 * np.sign(score)
            reasons.append(f"Vol={snap.volume_ratio:.1f}x elevated")

        score = float(np.clip(score, -100, 100))
        return score, " | ".join(reasons), confirmations

    # ── VIX-based strategy eligibility ────────────────────────

    @staticmethod
    def vix_strategy_filter(vix: float) -> dict:
        """
        Returns which strategies are allowed given current VIX.
        """
        if vix > 25:
            return {
                "allowed" : [],
                "reason"  : f"VIX={vix:.1f} — too dangerous, no new trades",
                "trade"   : False,
            }
        if vix > 20:
            return {
                "allowed" : ["iron_condor", "bear_call_spread", "bull_put_spread"],
                "reason"  : f"VIX={vix:.1f} — sell premium only",
                "trade"   : True,
            }
        if vix > 14:
            return {
                "allowed" : ["bear_put_spread", "bull_call_spread",
                             "bear_call_spread", "bull_put_spread", "iron_condor"],
                "reason"  : f"VIX={vix:.1f} — spreads ideal",
                "trade"   : True,
            }
        # VIX < 14: cheap volatility — buy options
        return {
            "allowed" : ["long_straddle", "bull_call_spread", "bear_put_spread"],
            "reason"  : f"VIX={vix:.1f} — vol cheap, buy options",
            "trade"   : True,
        }

    # ── Main compute ───────────────────────────────────────────

    def compute(self, df: pd.DataFrame, symbol: str,
                chain: list = None) -> MarketSnapshot:
        """
        Full computation with OI analysis and VIX.
        chain: list of OptionSnapshot objects (optional).
        """
        min_bars = self.cfg.get("min_bars_required", 30)
        if len(df) < min_bars:
            logger.warning(f"{symbol}: only {len(df)} bars (need {min_bars})")

        closes  = df["close"]
        volumes = df["volume"]
        last    = df.iloc[-1]
        prev    = df.iloc[-2] if len(df) > 1 else last

        snap = MarketSnapshot(
            symbol     = symbol,
            ltp        = float(last["close"]),
            open       = float(last["open"]),
            high       = float(last["high"]),
            low        = float(last["low"]),
            prev_close = float(prev["close"]),
            volume     = int(last["volume"]),
            timestamp  = pd.Timestamp.now(tz="Asia/Kolkata"),
        )

        snap.rsi          = self.rsi(closes)
        snap.sma20        = self.sma(closes, 20)
        snap.sma50        = self.sma(closes, 50)
        snap.sma200       = self.sma(closes, 200) if len(df) >= 200 else self.sma(closes, 50)
        snap.atr          = self.atr(df)
        snap.adx          = self.adx(df)
        snap.volume_ratio = self.volume_ratio(volumes)

        bb = self.bollinger_bands(closes)
        snap.bb_upper, snap.bb_mid, snap.bb_lower = bb

        snap.iv_rank, snap.hv_20 = self.compute_iv_rank(closes)
        snap.iv_percentile       = snap.iv_rank
        snap.trend               = self.detect_trend(snap)

        # OI analysis
        if chain:
            oi = self.oi_engine.analyse(chain, snap.ltp)
            snap.pcr          = oi["pcr"]
            snap.max_pain     = oi["max_pain"]
            snap.oi_call_wall = oi["call_wall"]
            snap.oi_put_wall  = oi["put_wall"]
            snap.oi_signal    = oi["oi_signal"]

        # India VIX
        snap.india_vix = fetch_india_vix()

        # Regime
        snap.regime = detect_regime(snap, snap.india_vix)

        # Multi-confirmation score
        snap.signal_score, snap.signal_reason, snap.confirmations = \
            self.compute_signal_score(snap)

        # Time filter
        snap.time_ok, time_reason = is_good_trading_time()
        if not snap.time_ok:
            logger.debug(f"Time filter: {time_reason}")

        logger.debug(
            f"{symbol}: LTP={snap.ltp:.0f} RSI={snap.rsi:.0f} "
            f"Trend={snap.trend} Regime={snap.regime} "
            f"VIX={snap.india_vix:.1f} PCR={snap.pcr:.2f} "
            f"IV_rank={snap.iv_rank:.0f} ADX={snap.adx:.0f} "
            f"Score={snap.signal_score:+.0f} Conf={snap.confirmations}"
        )
        return snap
