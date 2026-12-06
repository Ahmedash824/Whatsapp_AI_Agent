from app.tools import orders
from app.tools.orders import ToolContext

OWNER = 'owner'


def setup_function():
    orders.seed_demo_orders(OWNER)


def test_other_customers_cannot_see_or_cancel_orders():
    stranger = ToolContext('stranger', 1)
    assert orders.get_order_status(stranger, '152') == orders.NOT_FOUND
    assert orders.request_order_cancellation(stranger, '153') == orders.NOT_FOUND
    assert orders.list_my_orders(stranger) == {'orders': []}


def test_cancellation_needs_a_later_customer_message():
    assert orders.request_order_cancellation(ToolContext(OWNER, 1), '153')['status'] == 'processing'
    # The model trying to confirm in the same turn is refused.
    assert 'error' in orders.confirm_order_cancellation(ToolContext(OWNER, 1), '153')
    assert orders.confirm_order_cancellation(ToolContext(OWNER, 2), '#153') == {'order_id': '153', 'status': 'cancelled'}
    assert orders.get_order_status(ToolContext(OWNER, 3), '153')['status'] == 'cancelled'


def test_confirm_without_request_is_refused():
    assert 'error' in orders.confirm_order_cancellation(ToolContext(OWNER, 5), '153')


def test_shipped_order_cannot_be_cancelled():
    assert 'error' in orders.request_order_cancellation(ToolContext(OWNER, 1), '152')
