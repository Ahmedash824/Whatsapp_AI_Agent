from tests.conftest import text_reply


def test_requires_key(client, mock_api):
    mock_api.gemini.respond(200, json=text_reply('Hi'))
    body = {'session_id': 's1', 'message': 'hello'}
    assert client.post('/chat', json=body).status_code == 401
    assert client.post('/chat', json=body, headers={'X-API-Key': 'wrong'}).status_code == 401
    ok = client.post('/chat', json=body, headers={'X-API-Key': 'chat-key'})
    assert ok.status_code == 200 and ok.json()['response'] == 'Hi'


def test_disabled_without_key(monkeypatch, mock_api):
    monkeypatch.setenv('CHAT_API_KEY', '')
    from fastapi.testclient import TestClient
    from app.main import app
    with TestClient(app) as c:
        assert c.post('/chat', json={'session_id': 's', 'message': 'x'}).status_code == 404
