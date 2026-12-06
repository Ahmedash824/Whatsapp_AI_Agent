from threading import Lock
_lock = Lock()
ORDERS = {'152': 'shipped', '153': 'processing', '154': 'delivered'}

def get_order_status(order_id: str):
    with _lock:
        status = ORDERS.get(str(order_id))
    return {'order_id': str(order_id), 'status': status} if status else {'error': 'Order not found'}

def cancel_order(order_id: str):
    with _lock:
        status = ORDERS.get(str(order_id))
        if status is None:
            return {'error': 'Order not found'}
        if status in ('shipped', 'delivered'):
            return {'error': f'Cannot cancel an order that is {status}'}
        if status == 'cancelled':
            return {'order_id': str(order_id), 'status': 'cancelled'}
        ORDERS[str(order_id)] = 'cancelled'
    return {'order_id': str(order_id), 'status': 'cancelled'}

FUNCTIONS = {'get_order_status': get_order_status, 'cancel_order': cancel_order}
DECLARATIONS = [
    {'name': 'get_order_status', 'description': 'Look up the status of an order by ID.', 'parameters': {'type': 'OBJECT', 'properties': {'order_id': {'type': 'STRING'}}, 'required': ['order_id']}},
    {'name': 'cancel_order', 'description': 'Cancel an order if it has not shipped or been delivered. Only use when the user explicitly asks to cancel.', 'parameters': {'type': 'OBJECT', 'properties': {'order_id': {'type': 'STRING'}}, 'required': ['order_id']}}
]
