import hashlib
import hmac
import json
import logging
from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from app.config import META_VERIFY_TOKEN, META_APP_SECRET
from app.services.agent_service import chat
from app.services.meta_service import send_text

router = APIRouter()
logger = logging.getLogger(__name__)
_seen_ids = set()  # Demo only; use Redis/DB for production deduplication.

@router.get('/webhook')
async def verify_webhook(
    mode: str | None = Query(None, alias='hub.mode'),
    token: str | None = Query(None, alias='hub.verify_token'),
    challenge: str | None = Query(None, alias='hub.challenge'),
):
    if mode == 'subscribe' and META_VERIFY_TOKEN and hmac.compare_digest(token or '', META_VERIFY_TOKEN):
        return PlainTextResponse(challenge or '')
    raise HTTPException(status_code=403, detail='Verification failed')

@router.post('/webhook')
async def receive_webhook(request: Request):
    raw = await request.body()
    if not META_APP_SECRET:
        raise HTTPException(status_code=503, detail='META_APP_SECRET is not configured')
    signature = request.headers.get('x-hub-signature-256', '')
    expected = 'sha256=' + hmac.new(META_APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature, expected):
        raise HTTPException(status_code=403, detail='Invalid Meta signature')
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail='Invalid JSON')
    for entry in payload.get('entry', []):
        for change in entry.get('changes', []):
            value = change.get('value', {})
            for msg in value.get('messages', []):
                if msg.get('type') != 'text':
                    continue
                message_id = msg.get('id')
                if message_id and message_id in _seen_ids:
                    continue
                sender = msg.get('from')
                text = msg.get('text', {}).get('body', '')
                if not sender or not text:
                    continue
                try:
                    answer = await chat(sender, text)
                    await send_text(sender, answer)
                    if message_id:
                        _seen_ids.add(message_id)
                except Exception:
                    logger.exception('Failed to process WhatsApp message')
                    # Let Meta retry after a failure; production should use a durable queue.
                    raise HTTPException(status_code=503, detail='Processing failed')
    return {'status': 'ok'}
