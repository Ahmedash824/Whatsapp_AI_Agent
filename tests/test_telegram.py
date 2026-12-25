import json

import httpx
import pytest
from sqlalchemy import update as sql_update

from app import poller
from app.db import InboundMessage, db_session, utcnow
from app.retry import _retry_after
from app.services.agent_service import FALLBACK_REPLY
from app.services.telegram_service import REMOVE_KEYBOARD, SHARE_PHONE_KEYBOARD, split_message
from app.tools.orders import NOT_LINKED
from app.worker import LINKED_REPLY, NOT_YOUR_CONTACT_REPLY, SHARE_PHONE_HINT, UNSUPPORTED_REPLY, linked_phone
from tests.conftest import (PHONE, call, call_reply, contact, deliver, drain, sent_bodies, sent_texts, text_reply,
                            update)

ADMIN = {'X-Admin-Key': 'admin-key'}


def make_due_now(client):
    async def _due():
        async with db_session() as db:
            await db.execute(sql_update(InboundMessage).values(next_attempt_at=utcnow()))
            await db.commit()
    call(client, _due)


def test_text_answered_once(client, mock_api):
    mock_api.gemini.respond(200, json=text_reply('Hello!'))
    deliver(client, update(text='hi'))
    deliver(client, update(text='hi'))  # redelivery
    assert sent_texts(mock_api) == ['Hello!']
    assert sent_bodies(mock_api)[0]['chat_id'] == '42'
    assert mock_api.gemini.call_count == 1 and mock_api.typing.call_count == 1


def test_poller_confirms_only_after_storing(client, mock_api, monkeypatch):
    mock_api.gemini.respond(200, json=text_reply('Hello!'))
    mock_api.updates.respond(200, json={'ok': True, 'result': [update(5, text='hi')]})
    p = poller.TelegramPoller()
    real_store = poller.store_updates

    async def db_down(_):
        raise RuntimeError('db down')
    monkeypatch.setattr(poller, 'store_updates', db_down)
    with pytest.raises(RuntimeError):
        call(client, p.poll_once)
    monkeypatch.setattr(poller, 'store_updates', real_store)
    call(client, p.poll_once)
    call(client, p.poll_once)
    drain(client)
    offsets = [json.loads(c.request.content).get('offset') for c in mock_api.updates.calls]
    assert offsets == [None, None, 1006]
    assert sent_texts(mock_api) == ['Hello!']


def test_group_messages_ignored(client, mock_api):
    deliver(client, update(text='hi', chat_type='group'))
    assert sent_texts(mock_api) == [] and mock_api.gemini.call_count == 0


def ask_152(mock_api):
    """Have the model look up order 152; returns a function giving the tool result it saw."""
    mock_api.gemini.side_effect = [httpx.Response(200, json=call_reply('get_order_status', order_id='152')),
                                   httpx.Response(200, json=text_reply('answer'))]
    return lambda: json.loads(mock_api.gemini.calls[-1].request.content)[
        'contents'][-1]['parts'][0]['functionResponse']['response']['result']


def test_orders_hidden_until_own_phone_is_shared(client, mock_api):
    result = ask_152(mock_api)
    deliver(client, update(1, text='status of 152?'))
    assert result() == NOT_LINKED
    assert sent_bodies(mock_api)[-1]['reply_markup'] == SHARE_PHONE_KEYBOARD

    deliver(client, contact(2, owner=999))  # someone else's contact card
    assert sent_texts(mock_api)[-1] == NOT_YOUR_CONTACT_REPLY
    result = ask_152(mock_api)
    deliver(client, update(3, text='and now?'))
    assert result() == NOT_LINKED

    deliver(client, contact(4))
    assert sent_texts(mock_api)[-1] == LINKED_REPLY
    assert sent_bodies(mock_api)[-1]['reply_markup'] == REMOVE_KEYBOARD
    result = ask_152(mock_api)
    deliver(client, update(5, text='and now?'))
    assert result()['status'] == 'shipped'
    assert 'reply_markup' not in sent_bodies(mock_api)[-1]


def test_phone_moves_to_newest_account(client, mock_api):
    deliver(client, contact(1, sender=42))
    deliver(client, contact(1, sender=43))
    assert call(client, linked_phone, '42') is None and call(client, linked_phone, '43') == PHONE


def test_start_asks_for_phone_without_using_the_model(client, mock_api):
    deliver(client, update(text='/start'))
    assert SHARE_PHONE_HINT in sent_texts(mock_api)[0] and mock_api.gemini.call_count == 0


def test_telegram_flood_wait_is_respected():
    r = httpx.Response(429, json={'ok': False, 'parameters': {'retry_after': 7}})
    assert _retry_after(r) == 7 and _retry_after(httpx.Response(503, text='x')) is None


def test_messages_from_one_customer_answered_in_order(client, mock_api):
    def respond(request):
        text = httpx.Response(200, content=request.content).json()['contents'][-1]['parts'][0]['text']
        return httpx.Response(200, json=text_reply(f're: {text}'))
    mock_api.gemini.side_effect = respond
    msgs = [update(i + 1, text=f'm{i}') for i in range(4)]
    deliver(client, *msgs)
    assert sent_texts(mock_api) == ['re: m0', 're: m1', 're: m2', 're: m3']


def test_send_failure_is_retried_without_asking_model_again(client, mock_api):
    mock_api.gemini.respond(200, json=text_reply('Hello!'))
    def text_sends_fail(request):
        return httpx.Response(400, json={'ok': False})
    mock_api.send.side_effect = text_sends_fail
    deliver(client, update(text='hi'))
    assert sent_texts(mock_api) == ['Hello!']  # first attempt failed, retry is scheduled with backoff
    mock_api.send.side_effect = None
    mock_api.send.respond(200, json={})
    make_due_now(client)
    drain(client)
    assert sent_texts(mock_api) == ['Hello!', 'Hello!']
    assert mock_api.gemini.call_count == 1


def test_failed_message_visible_and_requeueable_via_admin(client, mock_api, monkeypatch):
    monkeypatch.setenv('MAX_SEND_ATTEMPTS', '1')
    from app.config import get_settings
    get_settings.cache_clear()
    mock_api.gemini.respond(200, json=text_reply('Hello!'))
    mock_api.send.respond(401, json={'error': 'token expired'})
    deliver(client, update(7, text='hi'))
    failed = client.get('/admin/messages', params={'status': 'failed'}, headers=ADMIN).json()
    assert [m['message_id'] for m in failed] == ['42:7']
    mock_api.send.respond(200, json={})
    assert client.post('/admin/messages/42:7/retry', headers=ADMIN).status_code == 200
    drain(client)
    assert mock_api.gemini.call_count == 1
    assert client.get('/admin/messages', params={'status': 'done'}, headers=ADMIN).json()[0]['message_id'] == '42:7'


def test_non_text_gets_polite_reply(client, mock_api):
    deliver(client, update(1, voice={'file_id': 'v'}), update(2, pinned_message={}))
    assert sent_texts(mock_api) == [UNSUPPORTED_REPLY]


def test_gemini_down_sends_fallback(client, mock_api):
    mock_api.gemini.respond(500)
    deliver(client, update(text='hi'))
    assert sent_texts(mock_api) == [FALLBACK_REPLY]


def test_rate_limit(client, mock_api, monkeypatch):
    monkeypatch.setenv('RATE_LIMIT_PER_HOUR', '2')
    from app.config import get_settings
    get_settings.cache_clear()
    mock_api.gemini.respond(200, json=text_reply('ok'))
    deliver(client, *[update(i + 1, text=f'm{i}') for i in range(4)])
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
            call(c, poller.store_updates, [update(text='hi')])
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
