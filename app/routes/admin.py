"""Admin API (X-Admin-Key): sync orders with your shop system, inspect the message queue.

Disabled (404) unless ADMIN_API_KEY is set.
"""
import hmac
from decimal import Decimal

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select

from app.config import get_settings
from app.db import BotOrder, Cancellation, InboundMessage, Order, Product, db_session, utcnow
from app.phone import normalize_phone
from app.tools.orders import FINAL_STATUSES, normalize_order_id, restock
from app.worker import get_worker, message_kind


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
                             description='Phone number in international format, e.g. 201001234567')
    status: str = Field(min_length=1, max_length=32)
    item: str = Field('', max_length=255)

    @field_validator('order_id')
    @classmethod
    def _order_id(cls, v):
        return normalize_order_id(v)

    @field_validator('customer_id')
    @classmethod
    def _customer_id(cls, v):
        return normalize_phone(v)

    @field_validator('status')
    @classmethod
    def _status(cls, v):
        return v.strip().lower()


@router.post('/orders')
async def upsert_orders(orders: list[OrderIn]):
    """Create/update orders. Orders the customer cancelled stay cancelled until acknowledged."""
    if len(orders) > 1000:
        raise HTTPException(status_code=413, detail='At most 1000 orders per request')
    async with db_session() as db:
        for o in orders:
            await db.merge(Order(**o.model_dump(), updated_at=utcnow()))
        # Write first, then look for cancellations: the write lock means a customer cancelling at
        # this moment is either visible here or applied after this commit, never overwritten.
        await db.flush()
        final_status = {o.order_id: o.status for o in orders}
        open_cancellations = (await db.scalars(select(Cancellation).where(
            Cancellation.order_id.in_(final_status), Cancellation.acknowledged_at.is_(None)))).all()
        kept = []
        for c in open_cancellations:
            if final_status[c.order_id] == 'cancelled':
                c.acknowledged_at = utcnow()  # the shop already knows
            else:
                (await db.get(Order, c.order_id)).status = 'cancelled'
                kept.append(c.order_id)
        for order_id, status in final_status.items():
            if status in FINAL_STATUSES:
                await restock(db, order_id)
        await db.commit()
    return {'status': 'ok', 'upserted': len(orders), 'kept_cancelled': sorted(kept)}


@router.get('/cancellations')
async def list_cancellations():
    """Cancellations made through the bot that the shop has not acknowledged yet, oldest first."""
    async with db_session() as db:
        rows = (await db.scalars(select(Cancellation).where(Cancellation.acknowledged_at.is_(None))
                                 .order_by(Cancellation.cancelled_at).limit(1000))).all()
    return [{'order_id': c.order_id, 'customer_id': c.customer_id,
             'cancelled_at': c.cancelled_at.isoformat() + 'Z'} for c in rows]


@router.post('/cancellations/{order_id}/ack')
async def acknowledge_cancellation(order_id: str):
    """The shop has handled this cancellation; from now on its order updates apply normally."""
    async with db_session() as db:
        c = await db.get(Cancellation, normalize_order_id(order_id))
        if c is None or c.acknowledged_at is not None:
            raise HTTPException(status_code=404, detail='No open cancellation for that order')
        c.acknowledged_at = utcnow()
        await db.commit()
    return {'status': 'acknowledged'}


@router.get('/orders/{order_id}')
async def get_order(order_id: str):
    async with db_session() as db:
        order = await db.get(Order, normalize_order_id(order_id))
    if order is None:
        raise HTTPException(status_code=404, detail='Order not found')
    return {'order_id': order.order_id, 'customer_id': order.customer_id, 'status': order.status, 'item': order.item}


class ProductIn(BaseModel):
    product_id: str = Field(min_length=1, max_length=64, pattern=r'^\S+$', examples=['CASE-IP15-BLACK'])
    name: str = Field(min_length=1, max_length=200)
    description: str = Field('', max_length=1000)
    price: Decimal = Field(ge=0, le=10_000_000, decimal_places=2, examples=['150.00'])
    stock: int = Field(ge=0, le=1_000_000)
    active: bool = Field(True, description='false hides the product from customers')


@router.post('/products')
async def upsert_products(products: list[ProductIn]):
    """Create/update products. Stock is set to the number given."""
    if len(products) > 1000:
        raise HTTPException(status_code=413, detail='At most 1000 products per request')
    async with db_session() as db:
        for p in products:
            await db.merge(Product(**p.model_dump(exclude={'price'}), price_minor=int(p.price * 100)))
        await db.commit()
    return {'status': 'ok', 'upserted': len(products)}


@router.get('/products')
async def list_products():
    async with db_session() as db:
        rows = (await db.scalars(select(Product).order_by(Product.name))).all()
    return [{'product_id': p.product_id, 'name': p.name, 'description': p.description,
             'price': f'{Decimal(p.price_minor) / 100:.2f}', 'stock': p.stock, 'active': p.active} for p in rows]


@router.get('/bot-orders')
async def list_bot_orders(limit: int = 50):
    """Orders placed through the bot, newest first, with delivery details."""
    async with db_session() as db:
        rows = (await db.scalars(select(BotOrder).order_by(BotOrder.id.desc()).limit(min(max(limit, 1), 500)))).all()
        orders = {o.order_id: o.status for o in await db.scalars(
            select(Order).where(Order.order_id.in_([r.order_id for r in rows])))}
    return [{'order_id': r.order_id, 'status': orders.get(r.order_id), 'customer_id': r.customer_id,
             'product_id': r.product_id, 'product_name': r.product_name, 'quantity': r.quantity,
             'total': f'{Decimal(r.unit_price_minor * r.quantity) / 100:.2f}', 'currency': r.currency,
             'recipient_name': r.recipient_name, 'delivery_address': r.delivery_address,
             'created_at': r.created_at.isoformat() + 'Z'} for r in rows]


@router.get('/messages')
async def list_messages(status: str | None = None, limit: int = 50):
    async with db_session() as db:
        q = select(InboundMessage).order_by(InboundMessage.created_at.desc()).limit(min(max(limit, 1), 500))
        if status:
            q = q.where(InboundMessage.status == status)
        rows = (await db.scalars(q)).all()
    return [{'message_id': m.message_id, 'customer_id': m.customer_id, 'type': message_kind(m.payload),
             'status': m.status, 'attempts': m.attempts, 'last_error': m.last_error,
             'created_at': m.created_at.isoformat() + 'Z'} for m in rows]


@router.post('/messages/{message_id}/retry')
async def retry_message(message_id: str):
    """Re-queue a failed message (e.g. after fixing the bot token).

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
