"""Meta WhatsApp webhook: verification (GET) and inbound messages (POST).

POST only verifies the signature and stores each message in the inbound queue, then returns
200 straight away; app.worker answers. The message id is the primary key, so Meta's
redeliveries are dropped here. A 503 (database down) makes Meta retry later.
"""
import hashlib
import hmac
import json
import logging

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.config import get_settings
from app.db import InboundMessage, db_session
from app.worker import get_worker

router = APIRouter()
logger = logging.getLogger(__name__)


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


@router.post('/webhook')
async def receive_webhook(request: Request):
    raw = await request.body()
    if not _valid_signature(raw, request.headers.get('x-hub-signature-256', '')):
        raise HTTPException(status_code=403, detail='Invalid Meta signature')
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail='Invalid JSON')

    queued = 0
    try:
        async with db_session() as db:
            for entry in payload.get('entry', []):
                for change in entry.get('changes', []):
                    for msg in (change.get('value') or {}).get('messages', []):
                        message_id, sender = msg.get('id'), msg.get('from')
                        if not message_id or not sender:
                            continue
                        if await db.get(InboundMessage, message_id) is not None:
                            continue  # Meta redelivery
                        db.add(InboundMessage(message_id=message_id, customer_id=sender, payload=msg))
                        try:
                            await db.commit()
                            queued += 1
                        except IntegrityError:
                            await db.rollback()  # concurrent redelivery won the race
    except SQLAlchemyError:
        logger.exception('Could not queue webhook messages')
        raise HTTPException(status_code=503, detail='Temporarily unavailable')
    if queued:
        get_worker().notify()
    return {'status': 'ok'}
