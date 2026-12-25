"""Telegram Bot API calls.

The bot token is part of every URL, so never log or raise anything containing the URL.
"""
import logging

import httpx

from app.config import get_settings
from app.http_client import get_client
from app.retry import request_with_retry

logger = logging.getLogger(__name__)

# Telegram allows 4096 UTF-16 units; an emoji can take two, so 2048 characters always fit.
MAX_BODY = 2048
POLL_TIMEOUT_SECONDS = 50

SHARE_PHONE_KEYBOARD = {
    'keyboard': [[{'text': '📱 Share my phone number', 'request_contact': True}]],
    'resize_keyboard': True,
}
REMOVE_KEYBOARD = {'remove_keyboard': True}


class TelegramError(RuntimeError):
    def __init__(self, message: str, status: int):
        super().__init__(message)
        self.status = status


def _url(method: str) -> str:
    return f'https://api.telegram.org/bot{get_settings().telegram_bot_token.get_secret_value()}/{method}'


def split_message(body: str, limit: int = MAX_BODY) -> list[str]:
    """Split a long reply into Telegram-sized chunks, preferring paragraph/line/word breaks."""
    chunks = []
    body = body.strip()
    while len(body) > limit:
        cut = max(body.rfind(sep, 0, limit) for sep in ('\n\n', '\n', ' '))
        if cut <= 0:
            cut = limit
        chunks.append(body[:cut].rstrip())
        body = body[cut:].lstrip()
    if body:
        chunks.append(body)
    return chunks


async def send_text(chat_id: str, body: str, reply_markup: dict | None = None) -> None:
    client, url = get_client(), _url('sendMessage')
    chunks = split_message(body)
    for i, chunk in enumerate(chunks):
        payload = {'chat_id': chat_id, 'text': chunk}
        if reply_markup and i == len(chunks) - 1:
            payload['reply_markup'] = reply_markup
        resp = await request_with_retry(lambda: client.post(url, json=payload), attempts=3, what='Telegram send')
        if resp.status_code >= 400:
            raise TelegramError(f'Telegram send failed: HTTP {resp.status_code}: {resp.text[:300]}', resp.status_code)


async def send_typing(chat_id: str) -> None:
    """'typing…' indicator (about 5s, or until we reply). Best effort only."""
    try:
        resp = await get_client().post(_url('sendChatAction'), json={'chat_id': chat_id, 'action': 'typing'}, timeout=10)
        if resp.status_code >= 400:
            logger.warning('typing indicator failed: HTTP %d: %s', resp.status_code, resp.text[:200])
    except Exception as exc:  # never block the reply on this
        logger.warning('typing indicator failed: %s', type(exc).__name__)


async def get_updates(offset: int | None) -> list[dict]:
    """Wait for new messages (long polling). Asking with an offset confirms everything before it."""
    payload = {'timeout': POLL_TIMEOUT_SECONDS, 'allowed_updates': ['message']}
    if offset is not None:
        payload['offset'] = offset
    resp = await get_client().post(_url('getUpdates'), json=payload,
                                   timeout=httpx.Timeout(POLL_TIMEOUT_SECONDS + 15, connect=10))
    if resp.status_code != 200:
        raise TelegramError(f'Telegram getUpdates failed: HTTP {resp.status_code}: {resp.text[:300]}', resp.status_code)
    return resp.json()['result']
