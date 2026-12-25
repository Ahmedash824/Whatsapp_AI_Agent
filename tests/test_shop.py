import json
import logging

import httpx
import pytest
from sqlalchemy import select, update as sql_update

from app.db import OwnerAlert, PendingOrder, Product, db_session, utcnow
from app.tools import orders, shop
from app.tools.orders import NOT_LINKED
from tests.conftest import PHONE, call, call_reply, contact, deliver, drain, sent_bodies, sent_texts, text_reply, update

ADMIN = {'X-Admin-Key': 'admin-key'}
OWNER = '777'
DETAILS = dict(product_id='CASE', quantity=2, recipient_name='Mona Ali', delivery_address='12 Nile Street, Cairo')


@pytest.fixture(autouse=True)
def shop_env(env, monkeypatch):
    monkeypatch.setenv('OWNER_TELEGRAM_ID', OWNER)


def load(client, price='150.50', stock=5, **extra):
    r = client.post('/admin/products', headers=ADMIN, json=[
        {'product_id': 'CASE', 'name': 'Clear case', 'price': price, 'stock': stock, **extra}])
    assert r.status_code == 200


def tool(client, fn, turn, customer=PHONE, **args):
    async def _run():
        async with db_session() as db:
            return await fn(orders.ToolContext(customer, turn, db), **args)
    return call(client, _run)


def place(client):
    assert 'total' in tool(client, shop.request_order, 1, **DETAILS)
    return tool(client, shop.confirm_order, 2)


def stock(client):
    return client.get('/admin/products', headers=ADMIN).json()[0]['stock']


def bot_orders(client):
    return client.get('/admin/bot-orders', headers=ADMIN).json()


def owner_texts(mock_api):
    return [b['text'] for b in sent_bodies(mock_api) if b['chat_id'] == OWNER]


def script(mock_api, *replies):
    mock_api.gemini.side_effect = [r if isinstance(r, httpx.Response) else httpx.Response(200, json=r) for r in replies]


def test_full_order_through_chat(client, mock_api, caplog):
    caplog.set_level(logging.INFO)
    load(client)
    deliver(client, contact(1))
    script(mock_api, call_reply('request_order', **DETAILS),
           call_reply('confirm_order'),  # model jumps ahead: must be refused
           text_reply('Total 301.00 EGP. Reply yes.'))
    deliver(client, update(2, text='2 clear cases to Mona Ali, 12 Nile Street, Cairo'))
    assert bot_orders(client) == [] and stock(client) == 5
    script(mock_api, call_reply('confirm_order'), text_reply('Order T1001 is placed.'))
    deliver(client, update(3, text='yes'))
    [order] = bot_orders(client)
    assert (order['order_id'], order['status'], order['total'], order['currency']) == ('T1001', 'pending', '301.00', 'EGP')
    assert order['customer_id'] == PHONE and stock(client) == 3
    [alert] = owner_texts(mock_api)
    for part in ('T1001', '2 x Clear case', '301.00 EGP', 'Mona Ali', '+' + PHONE, '12 Nile Street'):
        assert part in alert
    assert 'Nile' not in caplog.text and 'Mona' not in caplog.text


def test_unlinked_customer_can_browse_but_not_order(client, mock_api):
    load(client)
    for name, args in (('list_products', {}), ('request_order', DETAILS)):
        script(mock_api, call_reply(name, **args), text_reply('ok'))
        deliver(client, update(1 if name == 'list_products' else 2, text='x'))
        result = json.loads(mock_api.gemini.calls[-1].request.content)[
            'contents'][-1]['parts'][0]['functionResponse']['response']['result']
        if name == 'list_products':
            assert result['products'][0]['price'] == '150.50 EGP' and result['products'][0]['in_stock']
        else:
            assert result == NOT_LINKED


def test_confirm_places_once(client):
    load(client)
    assert place(client)['order_id'] == 'T1001'
    assert 'error' in tool(client, shop.confirm_order, 3)
    assert len(bot_orders(client)) == 1 and stock(client) == 3


@pytest.mark.parametrize('change', [{'price': '999'}, {'stock': 1}, {'active': False}])
def test_not_placed_if_price_stock_or_availability_changed(client, change):
    load(client)
    tool(client, shop.request_order, 1, **DETAILS)
    load(client, **change)
    before = stock(client)
    assert 'NOT placed' in tool(client, shop.confirm_order, 2)['error']
    assert bot_orders(client) == [] and stock(client) == before


def test_expired_confirmation(client):
    load(client)
    tool(client, shop.request_order, 1, **DETAILS)

    async def _age():
        async with db_session() as db:
            await db.execute(sql_update(PendingOrder).values(requested_at=utcnow() - 2 * shop.CONFIRM_WINDOW))
            await db.commit()
    call(client, _age)
    assert 'expired' in tool(client, shop.confirm_order, 2)['error'] and bot_orders(client) == []


@pytest.mark.parametrize('bad', [{'quantity': 0}, {'quantity': -1}, {'quantity': 21}, {'quantity': 6},
                                 {'product_id': 'NOPE'}, {'recipient_name': ' '}, {'delivery_address': 'Cairo'}])
def test_bad_requests_refused(client, bad):
    load(client)
    assert 'error' in tool(client, shop.request_order, 1, **{**DETAILS, **bad})
    assert 'error' in tool(client, shop.confirm_order, 2)


def test_cancelling_restocks_once_and_alerts_owner(client, mock_api):
    load(client)
    place(client)
    tool(client, orders.request_order_cancellation, 3, order_id='t1001')
    assert tool(client, orders.confirm_order_cancellation, 4, order_id='#T1001')['status'] == 'cancelled'
    assert stock(client) == 5
    client.post('/admin/orders', headers=ADMIN, json=[{'order_id': 'T1001', 'customer_id': PHONE, 'status': 'cancelled'}])
    assert stock(client) == 5
    drain(client)
    texts = owner_texts(mock_api)
    assert len(texts) == 2 and 'New order' in texts[0] and 'cancelled by the customer' in texts[1]


def test_owner_status_command(client, mock_api):
    load(client)
    place(client)
    mock_api.gemini.respond(200, json=text_reply('no'))
    deliver(client, update(1, sender=42, text='/status T1001 delivered'))  # not the owner
    assert bot_orders(client)[0]['status'] == 'pending'
    deliver(client, update(1, sender=777, text='/status t1001 shipped'))
    assert bot_orders(client)[0]['status'] == 'shipped' and sent_texts(mock_api)[-1] == 'Order T1001 is now shipped.'
    deliver(client, update(2, sender=777, text='/status T1001 lost'), update(3, sender=777, text='/status T9 shipped'))
    assert 'Usage' in sent_texts(mock_api)[-2] and 'not found' in sent_texts(mock_api)[-1]
    deliver(client, update(4, sender=777, text='/status T1001 cancelled'), update(5, sender=777, text='/status T1001 shipped'))
    assert 'already cancelled' in sent_texts(mock_api)[-1]
    assert bot_orders(client)[0]['status'] == 'cancelled' and stock(client) == 5


def test_customer_told_order_is_placed_even_if_model_then_fails(client, mock_api):
    load(client)
    deliver(client, contact(1))
    script(mock_api, call_reply('request_order', **DETAILS), text_reply('Reply yes.'))
    deliver(client, update(2, text='order'))
    script(mock_api, call_reply('confirm_order'), *[httpx.Response(500)] * 3)
    deliver(client, update(3, text='yes'))
    customer = [b['text'] for b in sent_bodies(mock_api) if b['chat_id'] == '42']
    assert 'Order T1001 is placed' in customer[-1]


def test_failed_owner_alert_is_retried(client, mock_api):
    load(client)
    mock_api.send.respond(400, json={'ok': False})
    place(client)
    drain(client)
    assert len(owner_texts(mock_api)) == 1
    mock_api.send.respond(200, json={'ok': True})

    async def _due():
        async with db_session() as db:
            assert (await db.scalar(select(OwnerAlert))).attempts == 1
            await db.execute(sql_update(OwnerAlert).values(next_attempt_at=utcnow()))
            await db.commit()
    call(client, _due)
    drain(client)
    assert len(owner_texts(mock_api)) == 2


def test_shop_order_numbers_are_untouched():
    assert orders.normalize_order_id('t1001') == 'T1001'
    for other in ('#A-100', 't5', '152', 'T', 'T²', 'T' + '9' * 40):
        assert orders.normalize_order_id(other) == other.lstrip('#')


def test_demo_products_do_not_overwrite_edits(client):
    async def _seed():
        async with db_session() as db:
            await shop.seed_demo_products(db)
            (await db.get(Product, 'CASE-CLEAR')).active = False
            await db.commit()
            await shop.seed_demo_products(db)
            return (await db.get(Product, 'CASE-CLEAR')).active
    assert call(client, _seed) is False


def test_stock_running_out_before_yes_keeps_the_conversation_working(client, mock_api):
    load(client)
    deliver(client, contact(1))
    script(mock_api, call_reply('request_order', **DETAILS), text_reply('Reply yes.'))
    deliver(client, update(2, text='order'))
    load(client, stock=0)
    script(mock_api, call_reply('confirm_order'), text_reply('Sorry, it just sold out.'))
    deliver(client, update(3, text='yes'))
    assert sent_texts(mock_api)[-1] == 'Sorry, it just sold out.'
    assert bot_orders(client) == [] and stock(client) == 0
