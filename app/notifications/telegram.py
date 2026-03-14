"""
Telegram Notification Service
Supports both group and individual notifications
"""
import requests
import logging
from flask import current_app
from typing import Optional

logger = logging.getLogger(__name__)

TELEGRAM_API = "https://api.telegram.org/bot{token}/sendMessage"


def send_telegram_message(chat_id: str, message: str, parse_mode: str = 'Markdown') -> bool:
    """
    Send a Telegram message to a specific chat or group.
    Returns True on success.
    """
    token = current_app.config.get('TELEGRAM_BOT_TOKEN')
    if not token:
        logger.warning("TELEGRAM_BOT_TOKEN not configured")
        return False

    try:
        url = TELEGRAM_API.format(token=token)
        payload = {
            'chat_id': chat_id,
            'text': message,
            'parse_mode': parse_mode,
            'disable_web_page_preview': True
        }
        response = requests.post(url, json=payload, timeout=10)
        result = response.json()

        if result.get('ok'):
            logger.info(f"Telegram message sent to {chat_id}")
            return True
        else:
            logger.error(f"Telegram error: {result.get('description')}")
            return False

    except Exception as e:
        logger.exception(f"Telegram send error: {e}")
        return False


def send_group_recommendation(recommendation) -> bool:
    """
    Send a new stock recommendation to the Telegram group.
    Called when admin publishes a recommendation.
    """
    chat_id = current_app.config.get('TELEGRAM_GROUP_CHAT_ID')
    if not chat_id:
        logger.warning("TELEGRAM_GROUP_CHAT_ID not configured")
        return False

    risk_emoji = {'low': '🟢', 'medium': '🟡', 'high': '🔴'}.get(
        recommendation.risk_category.value, '⚪'
    )

    message = (
        f"📈 *New Stock Recommendation*\n\n"
        f"🏢 *Stock:* `{recommendation.symbol}` ({recommendation.exchange})\n"
        f"💰 *Entry Price:* ₹{recommendation.entry_price}\n"
        f"🎯 *Target Price:* ₹{recommendation.target_price}\n"
        f"🛑 *Stop Loss:* ₹{recommendation.stop_loss}\n"
        f"📉 *Trailing SL:* {recommendation.trailing_stop_pct}%\n"
        f"{risk_emoji} *Risk:* {recommendation.risk_category.value.title()}\n\n"
        f"📝 *Analysis:*\n{recommendation.reasoning or 'See dashboard for details'}\n\n"
        f"_Auto-trading will execute at 09:15 AM IST_\n"
        f"_Published: {recommendation.publish_date.strftime('%d %b %Y %H:%M')}_"
    )

    return send_telegram_message(chat_id, message)


def send_trade_alert(user, symbol: str, quantity: int, price: float, tsl: float) -> bool:
    """Send individual trade execution alert to user."""
    if not user.telegram_chat_id:
        return False

    message = (
        f"✅ *Trade Executed*\n\n"
        f"📊 Stock: `{symbol}`\n"
        f"📦 Quantity: {quantity}\n"
        f"💵 Price: ₹{price:.2f}\n"
        f"🛑 TSL Set: ₹{tsl:.2f}\n\n"
        f"_Your portfolio is being monitored_"
    )
    return send_telegram_message(user.telegram_chat_id, message)
