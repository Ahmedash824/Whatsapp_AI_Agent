import httpx

from tests.conftest import post_signed, drain, sent_texts, text_msg, call_reply, text_reply, webhook_body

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
    assert r.json() == {'status': 'ok', 'upserted': 1}
    assert client.get('/admin/orders/A-100', headers=ADMIN).json() == {
        'order_id': 'A-100', 'customer_id': '201005550000', 'status': 'out for delivery', 'item': 'Lamp'}
    mock_api.gemini.side_effect = [httpx.Response(200, json=call_reply('get_order_status', order_id='A-100')),
                                   httpx.Response(200, json=text_reply('On its way!'))]
    post_signed(client, webhook_body(text_msg('where is A-100?', sender='201005550000')))
    drain(client)
    result = httpx.Response(200, content=mock_api.gemini.calls[1].request.content).json()
    assert result['contents'][-1]['parts'][0]['functionResponse']['response']['result']['status'] == 'out for delivery'
    assert sent_texts(mock_api) == ['On its way!']
