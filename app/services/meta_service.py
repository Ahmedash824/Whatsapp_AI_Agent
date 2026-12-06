"""Outbound WhatsApp Cloud API calls."""
import logging

from app.config import get_settings
from app.http_client import get_client
from app.retry import request_with_retry

logger = logging.getLogger(__name__)

MAX_BODY = 4096


class MetaSendError(RuntimeError):
    pass


def split_message(body: str, limit: int = MAX_BODY) -> list[str]:
    """Split a long reply into WhatsApp-sized chunks, preferring paragraph/line/word breaks."""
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


async def send_text(to: str, body: str) -> None:
    s = get_settings()
    url = f'https://graph.facebook.com/{s.meta_graph_api_version}/{s.meta_phone_number_id}/messages'
    headers = {'Authorization': f'Bearer {s.meta_access_token.get_secret_value()}'}
    client = get_client()
    for chunk in split_message(body):
        payload = {'messaging_product': 'whatsapp', 'recipient_type': 'individual', 'to': to,
                   'type': 'text', 'text': {'body': chunk}}
        resp = await request_with_retry(lambda: client.post(url, headers=headers, json=payload),
                                        attempts=3, what='WhatsApp send')
        if resp.status_code >= 400:
            raise MetaSendError(f'WhatsApp send failed: HTTP {resp.status_code}: {resp.text[:300]}')


async def mark_read_with_typing(message_id: str) -> None:
    """Blue ticks + 'typing…' indicator (shown until we reply or ~25s). Best effort only."""
    s = get_settings()
    url = f'https://graph.facebook.com/{s.meta_graph_api_version}/{s.meta_phone_number_id}/messages'
    headers = {'Authorization': f'Bearer {s.meta_access_token.get_secret_value()}'}
    payload = {'messaging_product': 'whatsapp', 'status': 'read', 'message_id': message_id,
               'typing_indicator': {'type': 'text'}}
    try:
        resp = await get_client().post(url, headers=headers, json=payload, timeout=10)
        if resp.status_code >= 400:
            logger.warning('mark-as-read failed: HTTP %d: %s', resp.status_code, resp.text[:200])
    except Exception as exc:  # never block the reply on this
        logger.warning('mark-as-read failed: %s', type(exc).__name__)
