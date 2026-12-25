"""Order tools exposed to the model, backed by the `orders` table.

Every tool is scoped to the customer who is talking (their verified phone number): the model cannot
choose whose orders it reads or changes, and another customer's order looks like "not found".
Orders get into the table via POST /admin/orders (or the demo seed); Phase 3 can swap in a
Shopify/WooCommerce/custom backend behind these same functions.
"""
from dataclasses import dataclass
from datetime import timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.db import Cancellation, Order, PendingCancellation, utcnow

CANCEL_CONFIRM_WINDOW = timedelta(minutes=10)
NOT_FOUND = {'error': 'Order not found for this customer'}
NOT_LINKED = {'error': "The customer's phone number is not verified yet, so their orders cannot be accessed. Ask them to "
                       'tap the "Share my phone number" button below. A typed phone number is not accepted.'}
NOT_CANCELLABLE = ('shipped', 'delivered', 'cancelled')


@dataclass(frozen=True)
class ToolContext:
    customer_id: str | None  # None until the customer has shared their phone number
    turn: int  # index of the current user message in this conversation
    db: AsyncSession


def normalize_order_id(order_id) -> str:
    return str(order_id).strip().lstrip('#').strip()


async def _owned(ctx: ToolContext, order_id: str) -> Order | None:
    order = await ctx.db.get(Order, normalize_order_id(order_id))
    return order if order and order.customer_id == ctx.customer_id else None


async def get_order_status(ctx: ToolContext, order_id: str) -> dict:
    order = await _owned(ctx, order_id)
    if not order:
        return NOT_FOUND
    return {'order_id': order.order_id, 'status': order.status, 'item': order.item}


async def list_my_orders(ctx: ToolContext) -> dict:
    rows = await ctx.db.scalars(
        select(Order).where(Order.customer_id == ctx.customer_id).order_by(Order.updated_at.desc()).limit(10))
    return {'orders': [{'order_id': o.order_id, 'status': o.status, 'item': o.item} for o in rows]}


async def request_order_cancellation(ctx: ToolContext, order_id: str) -> dict:
    order = await _owned(ctx, order_id)
    if not order:
        return NOT_FOUND
    if order.status == 'cancelled':
        return {'order_id': order.order_id, 'status': 'cancelled', 'note': 'Already cancelled'}
    if order.status in NOT_CANCELLABLE:
        return {'error': f'Cannot cancel an order that is {order.status}'}
    await ctx.db.merge(PendingCancellation(customer_id=ctx.customer_id, order_id=order.order_id,
                                           requested_turn=ctx.turn, requested_at=utcnow()))
    await ctx.db.commit()
    return {'order_id': order.order_id, 'item': order.item, 'status': order.status,
            'next_step': 'Ask the customer to reply yes to confirm the cancellation. Do not confirm it yourself.'}


async def confirm_order_cancellation(ctx: ToolContext, order_id: str) -> dict:
    order = await _owned(ctx, order_id)
    if not order:
        return NOT_FOUND
    pending = await ctx.db.get(PendingCancellation, (ctx.customer_id, order.order_id))
    if pending is None:
        return {'error': 'No pending cancellation. Call request_order_cancellation first.'}
    if ctx.turn <= pending.requested_turn:
        # Enforced server-side: the confirmation must come in a later customer message.
        return {'error': 'The customer has not confirmed yet. Ask them to reply yes first.'}
    await ctx.db.delete(pending)
    if utcnow() - pending.requested_at > CANCEL_CONFIRM_WINDOW:
        await ctx.db.commit()
        return {'error': 'Confirmation expired. Call request_order_cancellation again.'}
    # Check and change in one statement: the shop may be updating this order right now.
    result = await ctx.db.execute(
        update(Order).where(Order.order_id == order.order_id, Order.status.not_in(NOT_CANCELLABLE))
        .values(status='cancelled', updated_at=utcnow()))
    if result.rowcount == 0:
        await ctx.db.commit()
        await ctx.db.refresh(order)
        return {'error': f'Cannot cancel an order that is {order.status}'}
    await ctx.db.merge(Cancellation(order_id=order.order_id, customer_id=ctx.customer_id,
                                    cancelled_at=utcnow(), acknowledged_at=None))
    await ctx.db.commit()
    return {'order_id': order.order_id, 'status': 'cancelled'}


async def seed_demo_orders(db: AsyncSession, customer_id: str) -> None:
    for oid, status, item in (('152', 'shipped', 'Wireless headphones'),
                              ('153', 'processing', 'Phone case'),
                              ('154', 'delivered', 'USB-C charger')):
        if await db.get(Order, oid) is None:
            db.add(Order(order_id=oid, customer_id=customer_id, status=status, item=item))
    await db.commit()


def _decl(name: str, description: str, params: dict[str, str] | None = None) -> dict:
    decl = {'name': name, 'description': description}
    if params:
        decl['parameters'] = {
            'type': 'OBJECT',
            'properties': {p: {'type': 'STRING', 'description': d} for p, d in params.items()},
            'required': list(params),
        }
    return decl


FUNCTIONS = {
    'get_order_status': get_order_status,
    'list_my_orders': list_my_orders,
    'request_order_cancellation': request_order_cancellation,
    'confirm_order_cancellation': confirm_order_cancellation,
}
DECLARATIONS = [
    _decl('get_order_status', "Look up the status of one of the customer's orders.",
          {'order_id': 'The order number, e.g. 152'}),
    _decl('list_my_orders', "List the current customer's recent orders. Use when they don't know their order number."),
    _decl('request_order_cancellation',
          'Step 1 of cancelling: check the order can be cancelled and start a confirmation. '
          'Only use when the customer explicitly asks to cancel.',
          {'order_id': 'The order number'}),
    _decl('confirm_order_cancellation',
          'Step 2 of cancelling: only after the customer has replied yes to the confirmation question.',
          {'order_id': 'The order number'}),
]
