import json

import pytest
import respx
from fastapi.testclient import TestClient

ENV = {
    'GEMINI_API_KEY': 'test-gemini-key',
    'TELEGRAM_BOT_TOKEN': '123:test-token',
    'CHAT_API_KEY': 'chat-key',
    'ADMIN_API_KEY': 'admin-key',
    'SEED_DEMO_ORDERS': 'true',
    'DEMO_CUSTOMER_ID': '201000000001',
}
GEMINI_URL = 'https://generativelanguage.googleapis.com/v1beta/models/gemini-3.5-flash-lite:generateContent'
TELEGRAM_URL = 'https://api.telegram.org/bot123:test-token/'
PHONE = '201000000001'  # owns the demo orders


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # ignore any real .env in the project
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv('DATABASE_URL', f'sqlite+aiosqlite:///{(tmp_path / "test.db").as_posix()}')
    from app import config, poller, retry, worker

    async def no_sleep(_):
        return None

    async def no_start(self):
        return None

    monkeypatch.setattr(retry.asyncio, 'sleep', no_sleep)
    monkeypatch.setattr(poller.TelegramPoller, 'start', no_start)  # tests deliver updates themselves
    config.get_settings.cache_clear()
    worker.reset_worker()
    yield
    config.get_settings.cache_clear()


@pytest.fixture
def client():
    from app.main import app
    with TestClient(app) as c:
        yield c


def call(client, fn, *args):
    """Run an async function inside the app's event loop (where the DB and worker live)."""
    return client.portal.call(fn, *args)


def drain(client):
    from app.worker import get_worker
    call(client, get_worker().drain)


def sent_texts(mock_api):
    return [b['text'] for b in sent_bodies(mock_api)]


def sent_bodies(mock_api):
    return [json.loads(c.request.content) for c in mock_api.send.calls]


@pytest.fixture
def mock_api():
    with respx.mock(assert_all_called=False) as router:
        router.gemini = router.post(GEMINI_URL)
        router.send = router.post(TELEGRAM_URL + 'sendMessage').respond(200, json={'ok': True})
        router.typing = router.post(TELEGRAM_URL + 'sendChatAction').respond(200, json={'ok': True})
        router.updates = router.post(TELEGRAM_URL + 'getUpdates')
        yield router


def text_reply(text):
    return {'candidates': [{'content': {'role': 'model', 'parts': [{'text': text}]}}]}


def call_reply(name, **args):
    return {'candidates': [{'content': {'role': 'model', 'parts': [{'functionCall': {'name': name, 'args': args}}]}}]}


def update(mid=1, sender=42, chat_type='private', **content):
    return {'update_id': 1000 + mid, 'message': {
        'message_id': mid, 'from': {'id': sender, 'is_bot': False},
        'chat': {'id': sender, 'type': chat_type}, **content}}


def contact(mid=1, sender=42, phone='+' + PHONE, owner=None):
    return update(mid, sender, contact={'phone_number': phone, 'user_id': owner or sender})


def deliver(client, *updates):
    """Store updates as the poller would, then let the worker answer them."""
    from app.poller import store_updates
    call(client, store_updates, list(updates))
    drain(client)
