import json

import httpx

from app.routes.webhook import UNSUPPORTED_REPLY
from app.services.agent_service import FALLBACK_REPLY
from app.services.meta_service import split_message
from tests.conftest import post_signed, text_msg, text_reply, webhook_body


def sent_bodies(mock_api):
    return [json.loads(c.request.content)['text']['body'] for c in mock_api.meta.calls]


def test_verify(client):
    ok = client.get('/webhook', params={'hub.mode': 'subscribe', 'hub.verify_token': 'verify-me', 'hub.challenge': '42'})
    assert ok.status_code == 200 and ok.text == '42'
    bad = client.get('/webhook', params={'hub.mode': 'subscribe', 'hub.verify_token': 'nope', 'hub.challenge': '42'})
    assert bad.status_code == 403


def test_bad_signature_rejected(client, mock_api):
    assert post_signed(client, webhook_body(text_msg('hi')), secret='wrong').status_code == 403
    assert mock_api.gemini.call_count == 0


def test_text_message_answered_once_even_if_redelivered(client, mock_api):
    mock_api.gemini.respond(200, json=text_reply('Hello!'))
    body = webhook_body(text_msg('hi'))
    assert post_signed(client, body).status_code == 200
    assert post_signed(client, body).status_code == 200
    assert sent_bodies(mock_api) == ['Hello!']
    assert mock_api.gemini.call_count == 1


def test_send_failure_retry_resends_stored_answer(client, mock_api):
    mock_api.gemini.respond(200, json=text_reply('Hello!'))
    mock_api.meta.side_effect = [httpx.Response(400, json={'error': 'x'}), httpx.Response(200, json={})]
    body = webhook_body(text_msg('hi'))
    assert post_signed(client, body).status_code == 503
    assert post_signed(client, body).status_code == 200
    assert mock_api.gemini.call_count == 1  # the model isn't asked again
    assert sent_bodies(mock_api) == ['Hello!', 'Hello!']


def test_non_text_gets_polite_reply(client, mock_api):
    msg = {'from': '201000000001', 'id': 'wamid.a', 'type': 'audio', 'audio': {'id': 'm1'}}
    reaction = {'from': '201000000001', 'id': 'wamid.r', 'type': 'reaction', 'reaction': {'emoji': '👍'}}
    assert post_signed(client, webhook_body(msg, reaction)).status_code == 200
    assert sent_bodies(mock_api) == [UNSUPPORTED_REPLY]


def test_gemini_down_sends_fallback(client, mock_api):
    mock_api.gemini.respond(500)
    assert post_signed(client, webhook_body(text_msg('hi'))).status_code == 200
    assert sent_bodies(mock_api) == [FALLBACK_REPLY]


def test_split_long_message():
    chunks = split_message(('word ' * 2000).strip(), limit=4096)
    assert len(chunks) == 3 and all(len(c) <= 4096 for c in chunks)
    assert ' '.join(chunks) == ('word ' * 2000).strip()
