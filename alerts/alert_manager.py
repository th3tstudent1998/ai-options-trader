"""
alerts/alert_manager.py  
FIX: Replaced aiohttp async Telegram with synchronous requests.
     No more 'No module named aiohttp' error.
     All channels send reliably.
"""

from __future__ import annotations
import smtplib, json, requests as _req
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from datetime import datetime
from typing import Optional
from loguru import logger

from core.technical_engine import TradeSignal


# ══════════════════════════════════════════════════════════════
#  MESSAGE TEMPLATES
# ══════════════════════════════════════════════════════════════

def _fmt_signal(signal: TradeSignal, budget_info: dict = None) -> str:
    dir_emoji = {"bullish": "📈", "bearish": "📉", "neutral": "↔️"}.get(signal.direction, "🔔")
    legs_text = "\n".join(
        f"  {'🟢 BUY ' if l['action']=='BUY' else '🔴 SELL'} {l['type']} "
        f"Strike ₹{l['strike']:,.0f}  @ ₹{l['price']:.2f}  × {l['qty']} lots"
        for l in signal.legs
    )
    be_text = " | ".join(f"₹{b:,.0f}" for b in signal.breakeven)
    mp = f"₹{signal.max_profit:,.0f}" if signal.max_profit != float("inf") else "Unlimited"

    budget_section = ""
    if budget_info and budget_info.get("fits"):
        budget_section = (
            f"\n💰 *BUDGET:*\n"
            f"  Capital needed : ₹{budget_info['total_cost']:,.0f} "
            f"({budget_info['budget_used']:.0f}% of ₹1,000)\n"
            f"  Reserve left   : ₹{budget_info['budget_left']:,.0f}\n"
        )
    elif budget_info:
        budget_section = f"\n⚠️ {budget_info.get('recommendation','Does not fit budget')}\n"

    return (
        f"🚨 *TRADE SIGNAL* 🚨\n\n"
        f"{dir_emoji} *{signal.strategy.upper()}*\n"
        f"📌 Symbol: `{signal.underlying}`\n"
        f"🗓️ Expiry: `{signal.dte} DTE`\n"
        f"💡 Confidence: `{signal.confidence:.0f}%`\n\n"
        f"*LEGS — exactly what to trade:*\n"
        f"```\n{legs_text}\n```\n"
        f"{budget_section}\n"
        f"*P&L PROFILE:*\n"
        f"• Max Profit  : {mp}\n"
        f"• Max Loss    : ₹{abs(signal.max_loss):,.0f}\n"
        f"• Reward/Risk : {signal.reward_risk:.2f}x\n"
        f"• Breakevens  : {be_text}\n\n"
        f"*WHY:* _{signal.rationale}_\n\n"
        f"⏰ {signal.timestamp.strftime('%d %b %Y %H:%M IST')}"
    )


def _fmt_exit(underlying: str, strategy: str, pnl: float, reason: str) -> str:
    emoji = "🟢" if pnl >= 0 else "🔴"
    return (f"{emoji} *POSITION EXITED*\n"
            f"Strategy: `{strategy}` | `{underlying}`\n"
            f"P&L: ₹{pnl:+,.0f}\n"
            f"Reason: _{reason}_")


def _fmt_daily_summary(positions: list, funds: dict, trades_today: list) -> str:
    total_pnl = sum(t.exit_pnl for t in trades_today)
    emoji = "🟢" if total_pnl >= 0 else "🔴"
    wins  = sum(1 for t in trades_today if t.exit_pnl > 0)
    total = len(trades_today)
    return (
        f"{emoji} *DAILY SUMMARY — {datetime.now().strftime('%d %b %Y')}*\n\n"
        f"*Today's P&L:* ₹{total_pnl:+,.0f}\n"
        f"*Trades:* {wins} wins / {total} total\n"
        f"*Available:* ₹{funds.get('available', 0):,.0f}"
    )


# ══════════════════════════════════════════════════════════════
#  TELEGRAM  — pure requests, no aiohttp
# ══════════════════════════════════════════════════════════════

class TelegramAlert:
    def __init__(self, bot_token: str, chat_id: str):
        self.token   = bot_token
        self.chat_id = chat_id
        self._url    = f"https://api.telegram.org/bot{bot_token}/sendMessage"

    def send(self, text: str) -> bool:
        # Skip if not configured
        if not self.token or self.token.startswith("YOUR_"):
            logger.debug("Telegram not configured — skipping")
            return False
        try:
            resp = _req.post(
                self._url,
                json={
                    "chat_id"                  : self.chat_id,
                    "text"                     : text,
                    "parse_mode"               : "Markdown",
                    "disable_web_page_preview" : True,
                },
                timeout=10,
            )
            if resp.status_code != 200:
                logger.warning(f"Telegram {resp.status_code}: {resp.text[:120]}")
                return False
            return True
        except Exception as e:
            logger.error(f"Telegram send failed: {e}")
            return False


# ══════════════════════════════════════════════════════════════
#  EMAIL CHANNEL
# ══════════════════════════════════════════════════════════════

class EmailAlert:
    def __init__(self, smtp_host, smtp_port, username, password, recipients):
        self.host       = smtp_host
        self.port       = smtp_port
        self.username   = username
        self.password   = password
        self.recipients = recipients

    def send(self, subject: str, body: str) -> bool:
        if not self.recipients or not self.password:
            return False
        try:
            msg = MIMEMultipart("alternative")
            msg["Subject"] = subject
            msg["From"]    = self.username
            msg["To"]      = ", ".join(self.recipients)
            msg.attach(MIMEText(body, "plain"))
            with smtplib.SMTP(self.host, self.port) as srv:
                srv.starttls()
                srv.login(self.username, self.password)
                srv.sendmail(self.username, self.recipients, msg.as_string())
            return True
        except Exception as e:
            logger.error(f"Email failed: {e}")
            return False


# ══════════════════════════════════════════════════════════════
#  UNIFIED ALERT MANAGER
# ══════════════════════════════════════════════════════════════

class AlertManager:
    def __init__(self, config: dict):
        cfg = config["alerts"]
        self.cfg = cfg

        tg_cfg = cfg.get("telegram", {})
        self.telegram = TelegramAlert(
            tg_cfg.get("bot_token", ""),
            tg_cfg.get("chat_id", ""),
        ) if tg_cfg.get("enabled") else None

        em_cfg = cfg.get("email", {})
        self.email = EmailAlert(
            em_cfg.get("smtp_host", ""),
            em_cfg.get("smtp_port", 587),
            em_cfg.get("username", ""),
            em_cfg.get("password", ""),
            em_cfg.get("recipients", []),
        ) if em_cfg.get("enabled") else None

        channels = (["Telegram"] if self.telegram else []) + (["Email"] if self.email else [])
        logger.info(f"Alert channels: {', '.join(channels) or 'none configured'}")

    def _send(self, text: str, subject: str = "Algo Options") -> None:
        if self.telegram:
            self.telegram.send(text)
        if self.email:
            self.email.send(subject, text)

    def alert_signal(self, signal: TradeSignal, budget_info: dict = None) -> None:
        if not self.cfg.get("on_signal"):
            return
        self._send(_fmt_signal(signal, budget_info),
                   f"Signal: {signal.strategy} — {signal.underlying}")

    def alert_execution(self, order_id: str, leg: dict, status: str) -> None:
        if not self.cfg.get("on_execution"):
            return
        emoji = "✅" if status == "FILLED" else "⚠️"
        self._send(
            f"{emoji} *ORDER {status}*\nID: `{order_id}`\n"
            f"{leg['action']} {leg['type']} {leg['strike']:,.0f} "
            f"@ ₹{leg['price']:.2f} × {leg['qty']} lots",
            f"Order {status}"
        )

    def alert_exit(self, underlying: str, strategy: str, pnl: float, reason: str) -> None:
        if not self.cfg.get("on_exit"):
            return
        self._send(_fmt_exit(underlying, strategy, pnl, reason),
                   f"Exit: {underlying} P&L {pnl:+,.0f}")

    def alert_stop_loss(self, underlying: str, strategy: str, pnl: float) -> None:
        if not self.cfg.get("on_stop_loss"):
            return
        self._send(
            f"🛑 *STOP LOSS HIT*\nStrategy: `{strategy}` | `{underlying}`\n"
            f"Loss: ₹{abs(pnl):,.0f}",
            f"STOP LOSS: {underlying}"
        )

    def alert_daily_summary(self, positions, funds, trades_today) -> None:
        if not self.cfg.get("on_daily_summary"):
            return
        self._send(_fmt_daily_summary(positions, funds, trades_today), "Daily Summary")

    def alert_info(self, message: str) -> None:
        self._send(f"ℹ️ {message}", "Algo Options Info")

    def alert_error(self, error: str) -> None:
        logger.error(error)
        self._send(f"❌ *ERROR*\n_{error}_", "Algo Options ERROR")
