"""Meta WhatsApp webhook: verification (GET) and inbound messages (POST)."""
import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse

from app.config import get_settings
from app.services.agent_service import FALLBACK_REPLY, chat
from app.services.meta_service import send_text
from app.stores import MessageLedger

router = APIRouter()
logger = logging.getLogger(__name__)

UNSUPPORTED_REPLY = 'Sorry, I can only read text messages for now. Please type your question.'
MEDIA_TYPES = {'audio', 'image', 'video', 'document', 'sticker', 'location', 'contacts', 'unsupported'}
# 'reaction', 'system', 'button', 'interactive', 'order' etc. are ignored silently.

_ledger: MessageLedger | None = None


def get_ledger() -> MessageLedger:
    global _ledger
    if _ledger is None:
        _ledger = MessageLedger(get_settings().dedup_ttl_seconds)
    return _ledger


@router.get('/webhook')
async def verify_webhook(
    mode: str | None = Query(None, alias='hub.mode'),
    token: str | None = Query(None, alias='hub.verify_token'),
    challenge: str | None = Query(None, alias='hub.challenge'),
):
    expected = get_settings().meta_verify_token.get_secret_value()
    if mode == 'subscribe' and expected and hmac.compare_digest(token or '', expected):
        return PlainTextResponse(challenge or '')
    raise HTTPException(status_code=403, detail='Verification failed')


def _valid_signature(raw: bytes, signature: str) -> bool:
    secret = get_settings().meta_app_secret.get_secret_value().encode()
    expected = 'sha256=' + hmac.new(secret, raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(signature, expected)


async def _reply_for(msg: dict) -> str | None:
    """The reply for one inbound message, or None if it needs no reply."""
    msg_type = msg.get('type')
    if msg_type == 'text':
        text = (msg.get('text') or {}).get('body', '').strip()
        if not text:
            return None
        try:
            return await chat(msg['from'], text)
        except Exception:
            # Gemini down / bad response: tell the customer instead of making Meta retry forever.
            logger.exception('Agent failed for message %s', msg.get('id'))
            return FALLBACK_REPLY
    if msg_type in MEDIA_TYPES:
        return UNSUPPORTED_REPLY
    return None


@router.post('/webhook')
async def receive_webhook(request: Request):
    raw = await request.body()
    if not _valid_signature(raw, request.headers.get('x-hub-signature-256', '')):
        raise HTTPException(status_code=403, detail='Invalid Meta signature')
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail='Invalid JSON')

    ledger = get_ledger()
    failed = False
    for entry in payload.get('entry', []):
        for change in entry.get('changes', []):
            for msg in (change.get('value') or {}).get('messages', []):
                message_id, sender = msg.get('id'), msg.get('from')
                if not message_id or not sender:
                    continue
                # Claim before processing, so a Meta retry that arrives mid-flight is skipped.
                should_process, stored_answer = ledger.claim(message_id)
                if not should_process:
                    continue
                try:
                    answer = stored_answer if stored_answer is not None else await _reply_for(msg)
                    if answer is None:
                        ledger.mark_done(message_id)
                        continue
                    ledger.mark_answered(message_id, answer)
                    await send_text(sender, answer)
                    ledger.mark_done(message_id)
                except Exception:
                    logger.exception('Failed to deliver reply for message %s', message_id)
                    ledger.release(message_id)  # retry will re-send the stored answer
                    failed = True
    if failed:
        # Non-2xx makes Meta retry; already-handled messages in the batch are skipped then.
        raise HTTPException(status_code=503, detail='Processing failed')
    return {'status': 'ok'}
