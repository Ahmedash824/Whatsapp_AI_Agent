import asyncio

import httpx
import pytest

from app.services import agent_service
from app.tools import orders
from tests.conftest import call_reply, text_reply

CUSTOMER = '201000000001'


def run(coro):
    return asyncio.run(coro)


@pytest.fixture(autouse=True)
def seeded():
    orders.seed_demo_orders(CUSTOMER)


def test_tool_call_and_key_sent_in_header(mock_api):
    mock_api.gemini.side_effect = [httpx.Response(200, json=call_reply('get_order_status', order_id='152')),
                                   httpx.Response(200, json=text_reply('Order 152 has shipped.'))]
    assert run(agent_service.chat(CUSTOMER, 'status of 152?')) == 'Order 152 has shipped.'
    req = mock_api.gemini.calls[0].request
    assert req.headers['x-goog-api-key'] == 'test-gemini-key'
    assert 'key=' not in str(req.url)
    second = httpx.Response(200, content=mock_api.gemini.calls[1].request.content).json()
    fn_resp = second['contents'][-1]['parts'][0]['functionResponse']
    assert fn_resp['response']['result']['status'] == 'shipped'


def test_model_cannot_pick_another_customer(mock_api):
    mock_api.gemini.side_effect = [
        httpx.Response(200, json=call_reply('get_order_status', order_id='152', ctx='x', customer_id=CUSTOMER)),
        httpx.Response(200, json=text_reply('Not found.'))]
    run(agent_service.chat('someone-else', 'status of 152?'))
    second = httpx.Response(200, content=mock_api.gemini.calls[1].request.content).json()
    assert second['contents'][-1]['parts'][0]['functionResponse']['response']['result'] == orders.NOT_FOUND


def test_history_trimmed_by_whole_turns(mock_api):
    # Every turn includes a tool call; after trimming, history must still start with a user text
    # message and never with an orphaned functionCall/functionResponse.
    def respond(request):
        body = httpx.Response(200, content=request.content).json()
        last = body['contents'][-1]['parts'][0]
        if 'text' in last:
            return httpx.Response(200, json=call_reply('list_my_orders'))
        return httpx.Response(200, json=text_reply('You have 3 orders.'))

    mock_api.gemini.side_effect = respond
    for i in range(15):
        run(agent_service.chat(CUSTOMER, f'message {i}'))
    session = agent_service.get_sessions().get(CUSTOMER)
    history = session.history()
    assert len(session.turns) == 10 and session.turn_count == 15
    assert history[0]['role'] == 'user' and history[0]['parts'][0]['text'] == 'message 5'
    for content in history:
        if any('functionResponse' in p for p in content['parts']):
            prev = history[history.index(content) - 1]
            assert any('functionCall' in p for p in prev['parts'])


def test_retries_then_succeeds(mock_api):
    mock_api.gemini.side_effect = [httpx.Response(503), httpx.Response(429), httpx.Response(200, json=text_reply('Hi'))]
    assert run(agent_service.chat(CUSTOMER, 'hello')) == 'Hi'
    assert mock_api.gemini.call_count == 3


def test_failure_raises_and_leaves_memory_untouched(mock_api):
    mock_api.gemini.respond(500)
    with pytest.raises(agent_service.AgentError):
        run(agent_service.chat(CUSTOMER, 'hello'))
    assert agent_service.get_sessions().get(CUSTOMER).turns == []


def test_cancel_flow_across_two_messages(mock_api):
    mock_api.gemini.side_effect = [
        httpx.Response(200, json=call_reply('request_order_cancellation', order_id='153')),
        httpx.Response(200, json=call_reply('confirm_order_cancellation', order_id='153')),  # model jumps ahead
        httpx.Response(200, json=text_reply('Reply yes to confirm cancelling order 153.')),
        httpx.Response(200, json=call_reply('confirm_order_cancellation', order_id='153')),
        httpx.Response(200, json=text_reply('Order 153 is cancelled.')),
    ]
    run(agent_service.chat(CUSTOMER, 'cancel order 153'))
    assert orders.get_order_status(orders.ToolContext(CUSTOMER, 0), '153')['status'] == 'processing'
    run(agent_service.chat(CUSTOMER, 'yes'))
    assert orders.get_order_status(orders.ToolContext(CUSTOMER, 0), '153')['status'] == 'cancelled'
