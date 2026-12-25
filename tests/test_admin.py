import httpx

from tests.conftest import PHONE, call, call_reply, contact, deliver, sent_texts, text_reply, update
from app.db import db_session
from app.tools import orders
from app.worker import LINKED_REPLY

ADMIN = {'X-Admin-Key': 'admin-key'}


def test_admin_requires_key(client):
    assert client.get('/admin/messages').status_code == 401
    assert client.get('/admin/messages', headers={'X-Admin-Key': 'wrong'}).status_code == 401


def test_admin_disabled_without_key(monkeypatch):
    monkeypatch.setenv('ADMIN_API_KEY', '')
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        assert c.get('/admin/messages', headers=ADMIN).status_code == 404


def test_upsert_orders_then_customer_can_ask(client, mock_api):
    r = client.post('/admin/orders', headers=ADMIN, json=[
        {'order_id': '#A-100', 'customer_id': '+20 100 555 0000', 'status': 'Out for delivery', 'item': 'Lamp'}])
    assert r.json() == {'status': 'ok', 'upserted': 1, 'kept_cancelled': []}
    assert client.get('/admin/orders/A-100', headers=ADMIN).json() == {
        'order_id': 'A-100', 'customer_id': '201005550000', 'status': 'out for delivery', 'item': 'Lamp'}
    mock_api.gemini.side_effect = [httpx.Response(200, json=call_reply('get_order_status', order_id='A-100')),
                                   httpx.Response(200, json=text_reply('On its way!'))]
    deliver(client, contact(1, phone='201005550000'), update(2, text='where is A-100?'))
    result = httpx.Response(200, content=mock_api.gemini.calls[1].request.content).json()
    assert result['contents'][-1]['parts'][0]['functionResponse']['response']['result']['status'] == 'out for delivery'
    assert sent_texts(mock_api) == [LINKED_REPLY, 'On its way!']


def cancel(client, order_id):
    async def _cancel():
        async with db_session() as db:
            await orders.request_order_cancellation(orders.ToolContext(PHONE, 1, db), order_id)
            return await orders.confirm_order_cancellation(orders.ToolContext(PHONE, 2, db), order_id)
    return call(client, _cancel)


def push(client, status, order_id='153'):
    return client.post('/admin/orders', headers=ADMIN, json=[
        {'order_id': order_id, 'customer_id': PHONE, 'status': status}]).json()['kept_cancelled']


def status_of(client, order_id='153'):
    return client.get(f'/admin/orders/{order_id}', headers=ADMIN).json()['status']


def open_cancellations(client):
    return [c['order_id'] for c in client.get('/admin/cancellations', headers=ADMIN).json()]


def test_shop_update_cannot_undo_cancellation_until_acknowledged(client):
    assert cancel(client, '153')['status'] == 'cancelled'
    assert push(client, 'processing') == ['153']
    assert status_of(client) == 'cancelled' and open_cancellations(client) == ['153']
    assert client.post('/admin/cancellations/153/ack', headers=ADMIN).status_code == 200
    assert client.post('/admin/cancellations/153/ack', headers=ADMIN).status_code == 404
    assert open_cancellations(client) == []
    assert push(client, 'processing') == [] and status_of(client) == 'processing'
    # A second cancellation of the same order is reported again.
    assert cancel(client, '153')['status'] == 'cancelled'
    assert open_cancellations(client) == ['153']


def test_shop_sending_cancelled_acknowledges(client):
    cancel(client, '153')
    assert push(client, 'cancelled') == [] and open_cancellations(client) == []


def test_order_shipped_before_confirmation_is_not_cancelled(client):
    async def _run():
        async with db_session() as db:
            await orders.request_order_cancellation(orders.ToolContext(PHONE, 1, db), '153')
            # db now holds a stale 'processing' copy while the shop ships the order.
            async with db_session() as other:
                (await other.get(orders.Order, '153')).status = 'shipped'
                await other.commit()
            return await orders.confirm_order_cancellation(orders.ToolContext(PHONE, 2, db), '153')
    assert 'shipped' in call(client, _run)['error']
    assert status_of(client) == 'shipped' and open_cancellations(client) == []
