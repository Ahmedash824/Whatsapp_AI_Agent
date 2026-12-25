import httpx
from sqlalchemy import select

from app.db import Conversation, Order, db_session
from app.services import agent_service
from app.tools import orders
from tests.conftest import call, call_reply, text_reply

CUSTOMER = '201000000001'


def chat(client, customer, message):
    return call(client, agent_service.chat, customer, message, customer)


def order_status(client, order_id):
    async def _get():
        async with db_session() as db:
            return (await db.get(Order, order_id)).status
    return call(client, _get)


def sent_contents(mock_api, i):
    return httpx.Response(200, content=mock_api.gemini.calls[i].request.content).json()['contents']


def test_tool_call_and_key_sent_in_header(client, mock_api):
    mock_api.gemini.side_effect = [httpx.Response(200, json=call_reply('get_order_status', order_id='152')),
                                   httpx.Response(200, json=text_reply('Order 152 has shipped.'))]
    assert chat(client, CUSTOMER, 'status of 152?') == 'Order 152 has shipped.'
    req = mock_api.gemini.calls[0].request
    assert req.headers['x-goog-api-key'] == 'test-gemini-key'
    assert 'key=' not in str(req.url)
    fn_resp = sent_contents(mock_api, 1)[-1]['parts'][0]['functionResponse']
    assert fn_resp['response']['result']['status'] == 'shipped'


def test_model_cannot_pick_another_customer(client, mock_api):
    mock_api.gemini.side_effect = [
        httpx.Response(200, json=call_reply('get_order_status', order_id='152', ctx='x', customer_id=CUSTOMER)),
        httpx.Response(200, json=text_reply('Not found.'))]
    chat(client, '209999999999', 'status of 152?')
    assert sent_contents(mock_api, 1)[-1]['parts'][0]['functionResponse']['response']['result'] == orders.NOT_FOUND


def test_history_persisted_and_trimmed_by_whole_turns(client, mock_api):
    def respond(request):
        last = httpx.Response(200, content=request.content).json()['contents'][-1]['parts'][0]
        if 'text' in last:
            return httpx.Response(200, json=call_reply('list_my_orders'))
        return httpx.Response(200, json=text_reply('You have 3 orders.'))

    mock_api.gemini.side_effect = respond
    for i in range(15):
        chat(client, CUSTOMER, f'message {i}')

    async def _load():
        async with db_session() as db:
            return (await db.scalars(select(Conversation))).one()
    conv = call(client, _load)
    assert len(conv.turns) == 10 and conv.turn_count == 15
    history = [c for turn in conv.turns for c in turn]
    assert history[0]['role'] == 'user' and history[0]['parts'][0]['text'] == 'message 5'
    for i, content in enumerate(history):
        if any('functionResponse' in p for p in content['parts']):
            assert any('functionCall' in p for p in history[i - 1]['parts'])
    # The stored history is what the model sees next time.
    chat(client, CUSTOMER, 'again')
    assert sent_contents(mock_api, -1)[0]['parts'][0]['text'] == 'message 5'


def test_retries_then_succeeds(client, mock_api):
    mock_api.gemini.side_effect = [httpx.Response(503), httpx.Response(429), httpx.Response(200, json=text_reply('Hi'))]
    assert chat(client, CUSTOMER, 'hello') == 'Hi'
    assert mock_api.gemini.call_count == 3


def test_failure_raises_and_saves_nothing(client, mock_api):
    mock_api.gemini.respond(500)
    try:
        chat(client, CUSTOMER, 'hello')
        raise AssertionError('expected AgentError')
    except agent_service.AgentError:
        pass

    async def _count():
        async with db_session() as db:
            return len((await db.scalars(select(Conversation))).all())
    assert call(client, _count) == 0


def test_cancel_needs_confirmation_in_a_later_message(client, mock_api):
    mock_api.gemini.side_effect = [
        httpx.Response(200, json=call_reply('request_order_cancellation', order_id='153')),
        httpx.Response(200, json=call_reply('confirm_order_cancellation', order_id='153')),  # model jumps ahead
        httpx.Response(200, json=text_reply('Reply yes to confirm cancelling order 153.')),
        httpx.Response(200, json=call_reply('confirm_order_cancellation', order_id='#153')),
        httpx.Response(200, json=text_reply('Order 153 is cancelled.')),
    ]
    chat(client, CUSTOMER, 'cancel order 153')
    assert 'error' in sent_contents(mock_api, 2)[-1]['parts'][0]['functionResponse']['response']['result']
    assert order_status(client, '153') == 'processing'
    chat(client, CUSTOMER, 'yes')
    assert order_status(client, '153') == 'cancelled'


def test_shipped_and_foreign_orders_cannot_be_cancelled(client, mock_api):
    async def _try(customer, order_id):
        async with db_session() as db:
            return await orders.request_order_cancellation(orders.ToolContext(customer, 1, db), order_id)
    assert 'error' in call(client, _try, CUSTOMER, '152')
    assert call(client, _try, '209999999999', '153') == orders.NOT_FOUND
