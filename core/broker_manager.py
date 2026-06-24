"""
core/broker_manager.py
======================
Broker abstraction layer. All broker credentials and settings come from
config/config.yaml (or environment variables — see .env.example).

Currently supported brokers:
  - angelone  (Angel One SmartAPI)

To add a new broker, implement the BaseBroker interface below and register
it in create_broker().
"""

from __future__ import annotations
import pyotp, requests, time, logging, os
from datetime import datetime, date, timedelta
from typing import Optional
from loguru import logger

# Suppress noisy third-party loggers
for _lib in ("SmartApi", "smartConnect", "SmartApi.smartConnect"):
    logging.getLogger(_lib).setLevel(logging.CRITICAL)


# ── Angel One endpoints ──────────────────────────────────────────

_AO_BASE = "https://apiconnect.angelone.in"

_AO_ENDPOINTS = {
    "login"    : f"{_AO_BASE}/rest/auth/angelbroking/user/v1/loginByPassword",
    "funds"    : f"{_AO_BASE}/rest/secure/angelbroking/user/v1/getRMS",
    "positions": f"{_AO_BASE}/rest/secure/angelbroking/order/v1/getPosition",
    "orders"   : f"{_AO_BASE}/rest/secure/angelbroking/order/v1/getOrderBook",
    "place"    : f"{_AO_BASE}/rest/secure/angelbroking/order/v1/placeOrder",
    "modify"   : f"{_AO_BASE}/rest/secure/angelbroking/order/v1/modifyOrder",
    "cancel"   : f"{_AO_BASE}/rest/secure/angelbroking/order/v1/cancelOrder",
    "ltp"      : f"{_AO_BASE}/rest/secure/angelbroking/order/v1/getLtpData",
    "candle"   : f"{_AO_BASE}/rest/secure/angelbroking/historical/v1/getCandleData",
}

# Scrip tokens for NSE/BSE indices and popular stocks
SYMBOL_TOKENS = {
    "NIFTY 50"         : "99926000",
    "NIFTY BANK"       : "99926009",
    "NIFTY FIN SERVICE": "99926037",
    "NIFTY NEXT 50"    : "99926013",
    "SENSEX"           : "99919000",
    "RELIANCE"         : "2885",
    "TCS"              : "11536",
    "INFY"             : "1594",
    "HDFCBANK"         : "1333",
    "ICICIBANK"        : "4963",
    "SBIN"             : "3045",
    "WIPRO"            : "3787",
    "AXISBANK"         : "5900",
    "KOTAKBANK"        : "1922",
    "BAJFINANCE"       : "317",
    "TATAMOTORS"       : "3432",
    "HINDUNILVR"       : "1394",
    "HCLTECH"          : "7229",
}

# Maps display names to the option chain API prefix
OPTION_CHAIN_NAMES = {
    "NIFTY 50"         : "NIFTY",
    "NIFTY BANK"       : "BANKNIFTY",
    "NIFTY FIN SERVICE": "FINNIFTY",
    "NIFTY NEXT 50"    : "NIFTYNXT50",
    "SENSEX"           : "SENSEX",
}

# Current SEBI lot sizes — update here if SEBI revises them
LOT_SIZES = {
    "NIFTY 50"         : 75,
    "NIFTY BANK"       : 15,
    "NIFTY FIN SERVICE": 65,
    "NIFTY NEXT 50"    : 25,
    "SENSEX"           : 20,
    "RELIANCE"         : 250,
    "TCS"              : 150,
    "INFY"             : 300,
    "HDFCBANK"         : 550,
    "ICICIBANK"        : 700,
    "SBIN"             : 1500,
    "WIPRO"            : 1500,
    "AXISBANK"         : 1200,
    "KOTAKBANK"        : 400,
    "BAJFINANCE"       : 125,
    "TATAMOTORS"       : 1425,
    "HINDUNILVR"       : 300,
    "HCLTECH"          : 350,
}


def get_lot_size(symbol: str) -> int:
    return LOT_SIZES.get(symbol, 1)


def _retry(fn, retries: int = 3, backoff: float = 1.5):
    """Call fn() with exponential backoff on failure."""
    for attempt in range(retries):
        try:
            return fn()
        except Exception as e:
            if attempt == retries - 1:
                raise
            wait = backoff ** attempt
            logger.warning(f"Retry {attempt + 1}/{retries} after {wait:.1f}s — {e}")
            time.sleep(wait)


class AngelOneBroker:
    """
    Wrapper around Angel One's SmartAPI REST endpoints.

    Credentials are read from the config dict (which itself can pull from
    environment variables — see load_config() in main.py).
    """

    def __init__(self, cfg: dict):
        ao = cfg["broker"]["angelone"]

        # Environment variables take precedence over config file values
        self.api_key     = os.getenv("AO_API_KEY",     ao.get("api_key", ""))
        self.client_id   = os.getenv("AO_CLIENT_ID",   ao.get("client_id", ""))
        self.mpin        = os.getenv("AO_MPIN",        str(ao.get("mpin", "")))
        self.totp_secret = os.getenv("AO_TOTP_SECRET", ao.get("totp_secret", ""))

        self.paper_mode = not cfg["broker"].get("auto_execute", False)
        self._token     = None
        self._feed_token = None
        self._scrip_master: list[dict] = []

    # ── Auth ────────────────────────────────────────────────────

    def login(self) -> bool:
        try:
            totp = pyotp.TOTP(self.totp_secret).now()
            payload = {
                "clientcode": self.client_id,
                "password"  : self.mpin,
                "totp"      : totp,
            }
            headers = self._base_headers()
            resp = requests.post(_AO_ENDPOINTS["login"], json=payload,
                                 headers=headers, timeout=10)
            data = resp.json()
            if data.get("status") and data.get("data"):
                self._token      = data["data"]["jwtToken"]
                self._feed_token = data["data"].get("feedToken", "")
                logger.info("Angel One login successful")
                self._load_scrip_master()
                return True
            logger.error(f"Login failed: {data.get('message', 'Unknown error')}")
            return False
        except Exception as e:
            logger.error(f"Login exception: {e}")
            return False

    def _base_headers(self) -> dict:
        return {
            "Content-Type" : "application/json",
            "Accept"       : "application/json",
            "X-UserType"   : "USER",
            "X-SourceID"   : "WEB",
            "X-ClientLocalIP" : "127.0.0.1",
            "X-ClientPublicIP": "127.0.0.1",
            "X-MACAddress" : "00:00:00:00:00:00",
            "X-PrivateKey" : self.api_key,
        }

    def _auth_headers(self) -> dict:
        return {**self._base_headers(), "Authorization": f"Bearer {self._token}"}

    # ── Market data ─────────────────────────────────────────────

    def _load_scrip_master(self):
        """Download the full scrip master (needed for option symbol lookups)."""
        try:
            url  = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
            resp = requests.get(url, timeout=30)
            self._scrip_master = resp.json()
            logger.info(f"Scrip master loaded: {len(self._scrip_master):,} instruments")
        except Exception as e:
            logger.warning(f"Scrip master load failed: {e}")
            self._scrip_master = []

    def get_ltp(self, symbol: str, exchange: str = "NSE") -> Optional[float]:
        token = SYMBOL_TOKENS.get(symbol)
        if not token:
            return None
        try:
            payload = {"exchange": exchange, "tradingsymbol": symbol, "symboltoken": token}
            resp = requests.post(_AO_ENDPOINTS["ltp"], json=payload,
                                 headers=self._auth_headers(), timeout=10)
            data = resp.json()
            if data.get("status") and data.get("data"):
                return float(data["data"].get("ltp", 0))
        except Exception as e:
            logger.error(f"LTP fetch failed for {symbol}: {e}")
        return None

    def get_historical(self, symbol: str, interval: str = "ONE_DAY",
                       days: int = 100, exchange: str = "NSE") -> list[dict]:
        """Fetch OHLCV candles. Returns a list of dicts with keys: date, open, high, low, close, volume."""
        token = SYMBOL_TOKENS.get(symbol)
        if not token:
            return []

        # BSE indices need a wider window (fewer trading days in data)
        if exchange == "BSE":
            days = max(days, 200)

        results: list[dict] = []
        end   = datetime.now()
        start = end - timedelta(days=days)

        # Chunk into 60-day windows to stay within API limits
        chunk_days = 60
        cursor = start
        while cursor < end:
            chunk_end = min(cursor + timedelta(days=chunk_days), end)
            try:
                payload = {
                    "exchange"   : exchange,
                    "symboltoken": token,
                    "interval"   : interval,
                    "fromdate"   : cursor.strftime("%Y-%m-%d %H:%M"),
                    "todate"     : chunk_end.strftime("%Y-%m-%d %H:%M"),
                }
                resp = requests.post(_AO_ENDPOINTS["candle"], json=payload,
                                     headers=self._auth_headers(), timeout=15)
                data = resp.json()
                if data.get("status") and data.get("data"):
                    for row in data["data"]:
                        ts = row[0][:10]          # YYYY-MM-DD
                        if not any(r["date"] == ts for r in results):
                            results.append({
                                "date"  : ts,
                                "open"  : float(row[1]),
                                "high"  : float(row[2]),
                                "low"   : float(row[3]),
                                "close" : float(row[4]),
                                "volume": int(row[5]),
                            })
            except Exception as e:
                logger.warning(f"Historical chunk failed ({cursor.date()} → {chunk_end.date()}): {e}")
            cursor = chunk_end + timedelta(days=1)

        results.sort(key=lambda r: r["date"])
        return results

    def get_option_chain(self, symbol: str, expiry: str,
                         spot: float, width: int = 10) -> list[dict]:
        """
        Return option chain rows near the spot price.

        expiry : YYYY-MM-DD format
        width  : number of strikes each side of ATM to include
        """
        chain_name = OPTION_CHAIN_NAMES.get(symbol, symbol)
        exp_obj    = datetime.strptime(expiry, "%Y-%m-%d")
        exp_fmt    = exp_obj.strftime("%d%b%Y").upper()   # e.g. 03JUL2025

        # Round spot to nearest strike step
        step = self._strike_step(spot)
        atm  = round(spot / step) * step

        rows: list[dict] = []
        for i in range(-width, width + 1):
            strike = atm + i * step
            for opt_type in ("CE", "PE"):
                sym_str = f"{chain_name}{exp_fmt}{int(strike)}{opt_type}"
                entry = self._fetch_option_ltp(sym_str, exp_obj, strike, opt_type, symbol)
                if entry:
                    rows.append(entry)
        return rows

    def _fetch_option_ltp(self, trading_symbol: str, exp_obj, strike: float,
                          opt_type: str, underlying: str) -> Optional[dict]:
        exchange = "BFO" if underlying == "SENSEX" else "NFO"
        match = next(
            (s for s in self._scrip_master
             if s.get("tradingsymbol") == trading_symbol
             and s.get("exch_seg") == exchange),
            None
        )
        if not match:
            return None
        try:
            payload = {
                "exchange"     : exchange,
                "tradingsymbol": trading_symbol,
                "symboltoken"  : match["token"],
            }
            resp = requests.post(_AO_ENDPOINTS["ltp"], json=payload,
                                 headers=self._auth_headers(), timeout=8)
            data = resp.json()
            if data.get("status") and data.get("data"):
                ltp = float(data["data"].get("ltp", 0))
                if ltp <= 0:
                    return None
                dte = (exp_obj.date() - date.today()).days
                return {
                    "symbol"         : trading_symbol,
                    "token"          : match["token"],
                    "exchange"       : exchange,
                    "strike"         : strike,
                    "option_type"    : opt_type,
                    "ltp"            : ltp,
                    "expiry"         : exp_obj.strftime("%Y-%m-%d"),
                    "dte"            : dte,
                    "iv"             : float(match.get("iv", 0) or 0),
                    "oi"             : int(match.get("oi", 0) or 0),
                    "lot_size"       : get_lot_size(underlying),
                }
        except Exception as e:
            logger.debug(f"Option LTP failed for {trading_symbol}: {e}")
        return None

    @staticmethod
    def _strike_step(spot: float) -> int:
        if spot > 40000: return 100
        if spot > 20000: return 100
        if spot > 10000: return 50
        return 50

    def get_nearest_expiry(self, symbol: str, spot: float, min_dte: int = 1) -> Optional[str]:
        """Find the nearest valid expiry that has live option chain data."""
        chain_name = OPTION_CHAIN_NAMES.get(symbol, symbol)
        step = self._strike_step(spot)
        atm  = round(spot / step) * step
        exchange = "BFO" if symbol == "SENSEX" else "NFO"

        today = date.today()
        for delta in range(0, 35):
            candidate = today + timedelta(days=delta)
            if candidate.weekday() > 4:
                continue
            dte = (candidate - today).days
            if dte < min_dte:
                continue
            exp_fmt = candidate.strftime("%d%b%Y").upper()
            test_sym = f"{chain_name}{exp_fmt}{int(atm)}CE"
            match = next(
                (s for s in self._scrip_master
                 if s.get("tradingsymbol") == test_sym
                 and s.get("exch_seg") == exchange),
                None
            )
            if match:
                return candidate.strftime("%Y-%m-%d")
        return None

    # ── Account ─────────────────────────────────────────────────

    def get_funds(self) -> dict:
        try:
            resp = requests.get(_AO_ENDPOINTS["funds"],
                                headers=self._auth_headers(), timeout=10)
            data = resp.json()
            if data.get("status") and data.get("data"):
                d = data["data"]
                return {
                    "available": float(d.get("availablecash", 0)),
                    "used"     : float(d.get("utiliseddebits", 0)),
                    "total"    : float(d.get("net", 0)),
                }
        except Exception as e:
            logger.error(f"Funds fetch failed: {e}")
        return {"available": 0, "used": 0, "total": 0}

    def get_positions(self) -> list[dict]:
        try:
            resp = requests.get(_AO_ENDPOINTS["positions"],
                                headers=self._auth_headers(), timeout=10)
            data = resp.json()
            if data.get("status") and data.get("data"):
                return data["data"]
        except Exception as e:
            logger.error(f"Positions fetch failed: {e}")
        return []

    # ── Order execution ─────────────────────────────────────────

    def place_order(self, symbol: str, token: str, exchange: str,
                    action: str, qty: int, order_type: str = "MARKET",
                    price: float = 0.0) -> Optional[str]:
        if self.paper_mode:
            logger.info(f"[PAPER] {action} {qty} × {symbol} @ {'MKT' if order_type == 'MARKET' else price}")
            return f"PAPER-{int(time.time())}"

        payload = {
            "variety"      : "NORMAL",
            "tradingsymbol": symbol,
            "symboltoken"  : token,
            "transactiontype": action,
            "exchange"     : exchange,
            "ordertype"    : order_type,
            "producttype"  : "CARRYFORWARD",
            "duration"     : "DAY",
            "quantity"     : str(qty),
            "price"        : str(price) if order_type != "MARKET" else "0",
        }
        try:
            resp = requests.post(_AO_ENDPOINTS["place"], json=payload,
                                 headers=self._auth_headers(), timeout=10)
            data = resp.json()
            if data.get("status"):
                order_id = data["data"].get("orderid")
                logger.info(f"Order placed: {action} {qty} × {symbol} → ID {order_id}")
                return order_id
            logger.error(f"Order rejected: {data.get('message')}")
        except Exception as e:
            logger.error(f"Order placement failed: {e}")
        return None

    def cancel_order(self, order_id: str, variety: str = "NORMAL") -> bool:
        if self.paper_mode:
            logger.info(f"[PAPER] Cancel order {order_id}")
            return True
        try:
            payload = {"variety": variety, "orderid": order_id}
            resp = requests.post(_AO_ENDPOINTS["cancel"], json=payload,
                                 headers=self._auth_headers(), timeout=10)
            return resp.json().get("status", False)
        except Exception as e:
            logger.error(f"Cancel failed: {e}")
            return False


def create_broker(cfg: dict):
    """
    Factory function — returns the right broker instance based on config.
    Add new brokers here.
    """
    name = cfg["broker"].get("name", "angelone").lower()
    if name == "angelone":
        broker = AngelOneBroker(cfg)
        broker.login()
        return broker
    raise ValueError(f"Unknown broker '{name}'. Supported: angelone")
