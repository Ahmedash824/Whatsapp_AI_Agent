"""Telegram alerts for the shop owner, queued in the same transaction as the change they report."""
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db import OwnerAlert


def queue_owner_alert(db: AsyncSession, text: str) -> None:
    """Add an alert to this transaction; the worker sends it. No-op without OWNER_TELEGRAM_ID."""
    if get_settings().owner_telegram_id:
        db.add(OwnerAlert(text=text))
