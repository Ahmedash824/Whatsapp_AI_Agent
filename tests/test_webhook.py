import json

import httpx
from sqlalchemy import update

from app.db import InboundMessage, db_session, utcnow
from app.services.agent_service import FALLBACK_REPLY
from app.services.meta_service import split_message
from app.worker import UNSUPPORTED_REPLY
from tests.conftest import call, drain, post_signed, sent_texts, text_msg, text_reply, webhook_body

ADMIN = {'X-Admin-Key': 'admin-key'}


def make_due_now(client):
    async def _due():
        async with db_session() as db:
            await db.execute(update(InboundMessage).values(next_attempt_at=utcnow()))
            await db.commit()
    call(client, _due)


def test_verify(client):
    ok = client.get('/webhook', params={'hub.mode': 'subscribe', 'hub.verify_token': 'verify-me', 'hub.challenge': '42'})
    assert ok.status_code == 200 and ok.text == '42'
    bad = client.get('/webhook', params={'hub.mode': 'subscribe', 'hub.verify_token': 'nope', 'hub.challenge': '42'})
    assert bad.status_code == 403


def test_bad_signature_rejected(client, mock_api):
    assert post_signed(client, webhook_body(text_msg('hi')), secret='wrong').status_code == 403
    drain(client)
    assert mock_api.gemini.call_count == 0


def test_text_answered_once_with_read_receipt(client, mock_api):
    mock_api.gemini.respond(200, json=text_reply('Hello!'))
    body = webhook_body(text_msg('hi'))
    assert post_signed(client, body).status_code == 200
    assert post_signed(client, body).status_code == 200  # Meta redelivery
    drain(client)
    assert post_signed(client, body).status_code == 200  # redelivery after it was answered
    drain(client)
    assert sent_texts(mock_api) == ['Hello!']
    assert mock_api.gemini.call_count == 1
    receipts = [c for c in mock_api.meta.calls if json.loads(c.request.content).get('status') == 'read']
    assert len(receipts) == 1


def test_messages_from_one_customer_answered_in_order(client, mock_api):
    def respond(request):
        text = httpx.Response(200, content=request.content).json()['contents'][-1]['parts'][0]['text']
        return httpx.Response(200, json=text_reply(f're: {text}'))
    mock_api.gemini.side_effect = respond
    msgs = [text_msg(f'm{i}', mid=f'wamid.{i}') for i in range(4)]
    assert post_signed(client, webhook_body(*msgs)).status_code == 200
    drain(client)
    assert sent_texts(mock_api) == ['re: m0', 're: m1', 're: m2', 're: m3']


def test_send_failure_is_retried_without_asking_model_again(client, mock_api):
    mock_api.gemini.respond(200, json=text_reply('Hello!'))
    def text_sends_fail(request):
        is_text = json.loads(request.content).get('type') == 'text'
        return httpx.Response(400, json={'error': 'x'}) if is_text else httpx.Response(200, json={})
    mock_api.meta.side_effect = text_sends_fail
    post_signed(client, webhook_body(text_msg('hi')))
    drain(client)
    assert sent_texts(mock_api) == ['Hello!']  # first attempt failed, retry is scheduled with backoff
    mock_api.meta.side_effect = None
    mock_api.meta.respond(200, json={})
    make_due_now(client)
    drain(client)
    assert sent_texts(mock_api) == ['Hello!', 'Hello!']
    assert mock_api.gemini.call_count == 1


def test_failed_message_visible_and_requeueable_via_admin(client, mock_api, monkeypatch):
    monkeypatch.setenv('MAX_SEND_ATTEMPTS', '1')
    from app.config import get_settings
    get_settings.cache_clear()
    mock_api.gemini.respond(200, json=text_reply('Hello!'))
    mock_api.meta.respond(401, json={'error': 'token expired'})
    post_signed(client, webhook_body(text_msg('hi', mid='wamid.f')))
    drain(client)
    failed = client.get('/admin/messages', params={'status': 'failed'}, headers=ADMIN).json()
    assert [m['message_id'] for m in failed] == ['wamid.f']
    mock_api.meta.respond(200, json={})
    assert client.post('/admin/messages/wamid.f/retry', headers=ADMIN).status_code == 200
    drain(client)
    assert mock_api.gemini.call_count == 1
    assert client.get('/admin/messages', params={'status': 'done'}, headers=ADMIN).json()[0]['message_id'] == 'wamid.f'


def test_non_text_gets_polite_reply(client, mock_api):
    audio = {'from': '201000000001', 'id': 'wamid.a', 'type': 'audio', 'audio': {'id': 'm1'}}
    reaction = {'from': '201000000002', 'id': 'wamid.r', 'type': 'reaction', 'reaction': {'emoji': '👍'}}
    assert post_signed(client, webhook_body(audio, reaction)).status_code == 200
    drain(client)
    assert sent_texts(mock_api) == [UNSUPPORTED_REPLY]


def test_gemini_down_sends_fallback(client, mock_api):
    mock_api.gemini.respond(500)
    post_signed(client, webhook_body(text_msg('hi')))
    drain(client)
    assert sent_texts(mock_api) == [FALLBACK_REPLY]


def test_rate_limit(client, mock_api, monkeypatch):
    monkeypatch.setenv('RATE_LIMIT_PER_HOUR', '2')
    from app.config import get_settings
    get_settings.cache_clear()
    mock_api.gemini.respond(200, json=text_reply('ok'))
    post_signed(client, webhook_body(*[text_msg(f'm{i}', mid=f'wamid.{i}') for i in range(4)]))
    drain(client)
    assert sent_texts(mock_api) == ['ok', 'ok']


def test_messages_survive_restart(mock_api):
    """A message queued but not yet answered is processed after the app restarts."""
    from fastapi.testclient import TestClient
    from app.main import app
    from app import worker as worker_mod

    original = worker_mod.MessageWorker.start

    async def no_start(self):
        return None
    worker_mod.MessageWorker.start = no_start
    try:
        with TestClient(app) as c:
            post_signed(c, webhook_body(text_msg('hi')))
    finally:
        worker_mod.MessageWorker.start = original
    assert sent_texts(mock_api) == []
    mock_api.gemini.respond(200, json=text_reply('Back!'))
    with TestClient(app) as c:
        drain(c)
    assert sent_texts(mock_api) == ['Back!']


def test_split_long_message():
    chunks = split_message(('word ' * 2000).strip(), limit=4096)
    assert len(chunks) == 3 and all(len(c) <= 4096 for c in chunks)
    assert ' '.join(chunks) == ('word ' * 2000).strip()
