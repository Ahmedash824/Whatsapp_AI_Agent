"""Admin API (X-Admin-Key): load orders from your shop system, inspect the message queue.

Disabled (404) unless ADMIN_API_KEY is set.
"""
import hmac
import re

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.config import get_settings
from app.db import InboundMessage, Order, db_session, utcnow
from app.tools.orders import normalize_order_id
from app.worker import get_worker


def require_admin(x_admin_key: str | None = Header(None)) -> None:
    key = get_settings().admin_api_key
    if key is None:
        raise HTTPException(status_code=404, detail='Not Found')
    if not hmac.compare_digest(x_admin_key or '', key.get_secret_value()):
        raise HTTPException(status_code=401, detail='Invalid admin key')


router = APIRouter(prefix='/admin', dependencies=[Depends(require_admin)])


class OrderIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    customer_id: str = Field(min_length=1, max_length=64,
                             description='WhatsApp number in international format, e.g. 201001234567')
    status: str = Field(min_length=1, max_length=32)
    item: str = Field('', max_length=255)

    @field_validator('order_id')
    @classmethod
    def _order_id(cls, v):
        return normalize_order_id(v)

    @field_validator('customer_id')
    @classmethod
    def _customer_id(cls, v):
        return re.sub(r'[\s\-+()]', '', v)  # WhatsApp sends numbers as bare digits

    @field_validator('status')
    @classmethod
    def _status(cls, v):
        return v.strip().lower()


@router.post('/orders')
async def upsert_orders(orders: list[OrderIn]):
    if len(orders) > 1000:
        raise HTTPException(status_code=413, detail='At most 1000 orders per request')
    async with db_session() as db:
        for o in orders:
            await db.merge(Order(**o.model_dump(), updated_at=utcnow()))
        await db.commit()
    return {'status': 'ok', 'upserted': len(orders)}


@router.get('/orders/{order_id}')
async def get_order(order_id: str):
    async with db_session() as db:
        order = await db.get(Order, normalize_order_id(order_id))
    if order is None:
        raise HTTPException(status_code=404, detail='Order not found')
    return {'order_id': order.order_id, 'customer_id': order.customer_id, 'status': order.status, 'item': order.item}


@router.get('/messages')
async def list_messages(status: str | None = None, limit: int = 50):
    async with db_session() as db:
        q = select(InboundMessage).order_by(InboundMessage.created_at.desc()).limit(min(max(limit, 1), 500))
        if status:
            q = q.where(InboundMessage.status == status)
        rows = (await db.scalars(q)).all()
    return [{'message_id': m.message_id, 'customer_id': m.customer_id, 'type': m.payload.get('type'),
             'status': m.status, 'attempts': m.attempts, 'last_error': m.last_error,
             'created_at': m.created_at.isoformat() + 'Z'} for m in rows]


@router.post('/messages/{message_id}/retry')
async def retry_message(message_id: str):
    """Re-queue a failed message (e.g. after fixing a Meta token).

    A message that already has a stored answer is re-sent, not re-asked.
    """
    async with db_session() as db:
        msg = await db.get(InboundMessage, message_id)
        if msg is None or msg.status != 'failed':
            raise HTTPException(status_code=404, detail='No failed message with that id')
        msg.status = 'answered' if msg.answer is not None else 'pending'
        msg.attempts = 0
        msg.next_attempt_at = utcnow()
        await db.commit()
    get_worker().notify()
    return {'status': 'requeued'}
