"""Fetches Telegram messages by long polling and stores them in the inbound queue.

Polling needs no public URL or HTTPS. Updates are only confirmed to Telegram after they are
committed to the database, so a crash or database outage loses nothing (Telegram keeps
unconfirmed updates for up to 24 hours).
"""
import asyncio
import logging
from datetime import timedelta

import httpx

from app.db import InboundMessage, db_session, utcnow
from app.services.telegram_service import TelegramError, get_updates
from app.worker import get_worker

logger = logging.getLogger(__name__)

ERROR_DELAY_SECONDS = 5
HINTS = {
    401: 'Check TELEGRAM_BOT_TOKEN.',
    404: 'Check TELEGRAM_BOT_TOKEN.',
    409: 'Another copy of this bot is running, or the bot has a webhook set (remove it with deleteWebhook).',
}


async def store_updates(updates: list[dict]) -> int:
    """Queue the messages in these updates; returns how many were new."""
    queued, now = 0, utcnow()
    async with db_session() as db:
        for i, update in enumerate(updates):
            msg = update.get('message') or {}
            chat, sender = msg.get('chat') or {}, msg.get('from') or {}
            # Private chats only: in a group, everyone would see the customer's orders.
            if chat.get('type') != 'private' or not sender.get('id') or sender.get('is_bot'):
                continue
            key = f"{chat['id']}:{msg['message_id']}"
            if await db.get(InboundMessage, key) is not None:
                continue  # redelivery
            # Distinct timestamps keep a customer's messages in order within one batch.
            db.add(InboundMessage(message_id=key, customer_id=str(chat['id']), payload=msg,
                                  created_at=now + timedelta(microseconds=i)))
            queued += 1
        await db.commit()
    if queued:
        get_worker().notify()
    return queued


class TelegramPoller:
    def __init__(self):
        self._offset: int | None = None
        self._task: asyncio.Task | None = None

    async def start(self) -> None:
        self._task = asyncio.create_task(self._loop(), name='telegram-poller')

    async def stop(self) -> None:
        if self._task is not None:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            self._task = None

    async def poll_once(self) -> None:
        updates = await get_updates(self._offset)
        if updates:
            await store_updates(updates)
            self._offset = max(u['update_id'] for u in updates) + 1  # only after the commit

    async def _loop(self) -> None:
        while True:
            try:
                await self.poll_once()
                continue
            except TelegramError as exc:
                logger.error('%s %s', exc, HINTS.get(exc.status, ''))
            except httpx.TransportError as exc:
                logger.warning('Telegram getUpdates: network error: %s', type(exc).__name__)
            except Exception:
                logger.exception('Could not fetch or store Telegram messages')
            await asyncio.sleep(ERROR_DELAY_SECONDS)
