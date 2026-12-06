"""Order tools exposed to the model.

Demo data lives in memory until Phase 3 connects the real order system. Every tool is
scoped to the customer who is talking (their WhatsApp number): the model cannot choose
whose orders it reads or changes, and another customer's order looks like "not found".
"""
import time
from dataclasses import dataclass
from threading import Lock

CANCEL_CONFIRM_WINDOW_SECONDS = 10 * 60
NOT_FOUND = {'error': 'Order not found for this customer'}


@dataclass(frozen=True)
class ToolContext:
    customer_id: str
    turn: int  # index of the current user message in this conversation


_lock = Lock()
_orders: dict[str, dict] = {}
# customer_id -> order_id -> (turn when cancellation was requested, monotonic time)
_pending_cancellations: dict[str, dict[str, tuple[int, float]]] = {}


def seed_demo_orders(customer_id: str) -> None:
    with _lock:
        _orders.clear()
        _pending_cancellations.clear()
        _orders.update({
            '152': {'customer_id': customer_id, 'status': 'shipped', 'item': 'Wireless headphones'},
            '153': {'customer_id': customer_id, 'status': 'processing', 'item': 'Phone case'},
            '154': {'customer_id': customer_id, 'status': 'delivered', 'item': 'USB-C charger'},
        })


def _owned(ctx: ToolContext, order_id: str) -> dict | None:
    order = _orders.get(str(order_id).strip().lstrip('#'))
    return order if order and order['customer_id'] == ctx.customer_id else None


def get_order_status(ctx: ToolContext, order_id: str) -> dict:
    with _lock:
        order = _owned(ctx, order_id)
        if not order:
            return NOT_FOUND
        return {'order_id': str(order_id), 'status': order['status'], 'item': order['item']}


def list_my_orders(ctx: ToolContext) -> dict:
    with _lock:
        mine = [{'order_id': oid, 'status': o['status'], 'item': o['item']}
                for oid, o in _orders.items() if o['customer_id'] == ctx.customer_id]
    return {'orders': mine}


def request_order_cancellation(ctx: ToolContext, order_id: str) -> dict:
    order_id = str(order_id).strip().lstrip('#')
    with _lock:
        order = _owned(ctx, order_id)
        if not order:
            return NOT_FOUND
        if order['status'] in ('shipped', 'delivered'):
            return {'error': f"Cannot cancel an order that is {order['status']}"}
        if order['status'] == 'cancelled':
            return {'order_id': order_id, 'status': 'cancelled', 'note': 'Already cancelled'}
        _pending_cancellations.setdefault(ctx.customer_id, {})[order_id] = (ctx.turn, time.monotonic())
    return {'order_id': order_id, 'item': order['item'], 'status': order['status'],
            'next_step': 'Ask the customer to reply yes to confirm the cancellation. Do not confirm it yourself.'}


def confirm_order_cancellation(ctx: ToolContext, order_id: str) -> dict:
    order_id = str(order_id).strip().lstrip('#')
    with _lock:
        order = _owned(ctx, order_id)
        if not order:
            return NOT_FOUND
        pending = _pending_cancellations.get(ctx.customer_id, {}).get(order_id)
        if pending is None:
            return {'error': 'No pending cancellation. Call request_order_cancellation first.'}
        requested_turn, requested_at = pending
        if ctx.turn <= requested_turn:
            # Enforced server-side: the confirmation must come in a later customer message.
            return {'error': 'The customer has not confirmed yet. Ask them to reply yes first.'}
        if time.monotonic() - requested_at > CANCEL_CONFIRM_WINDOW_SECONDS:
            del _pending_cancellations[ctx.customer_id][order_id]
            return {'error': 'Confirmation expired. Call request_order_cancellation again.'}
        del _pending_cancellations[ctx.customer_id][order_id]
        if order['status'] in ('shipped', 'delivered'):
            return {'error': f"Cannot cancel an order that is {order['status']}"}
        order['status'] = 'cancelled'
    return {'order_id': order_id, 'status': 'cancelled'}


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
    _decl('list_my_orders', "List the current customer's orders. Use when they don't know their order number."),
    _decl('request_order_cancellation',
          'Step 1 of cancelling: check the order can be cancelled and start a confirmation. '
          'Only use when the customer explicitly asks to cancel.',
          {'order_id': 'The order number'}),
    _decl('confirm_order_cancellation',
          'Step 2 of cancelling: only after the customer has replied yes to the confirmation question.',
          {'order_id': 'The order number'}),
]
