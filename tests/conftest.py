import hashlib
import hmac
import json

import pytest
import respx
from fastapi.testclient import TestClient

ENV = {
    'GEMINI_API_KEY': 'test-gemini-key',
    'META_VERIFY_TOKEN': 'verify-me',
    'META_ACCESS_TOKEN': 'meta-token',
    'META_PHONE_NUMBER_ID': '999',
    'META_APP_SECRET': 'app-secret',
    'CHAT_API_KEY': 'chat-key',
    'ADMIN_API_KEY': 'admin-key',
    'SEED_DEMO_ORDERS': 'true',
    'DEMO_CUSTOMER_ID': '201000000001',
}
GEMINI_URL = 'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.5-flash:generateContent'
META_URL = 'https://graph.facebook.com/v23.0/999/messages'


@pytest.fixture(autouse=True)
def env(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)  # ignore any real .env in the project
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv('DATABASE_URL', f'sqlite+aiosqlite:///{(tmp_path / "test.db").as_posix()}')
    from app import config, retry, worker

    async def no_sleep(_):
        return None

    monkeypatch.setattr(retry.asyncio, 'sleep', no_sleep)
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
    """Bodies of WhatsApp text messages sent (ignores read receipts)."""
    bodies = [json.loads(c.request.content) for c in mock_api.meta.calls]
    return [b['text']['body'] for b in bodies if b.get('type') == 'text']


@pytest.fixture
def mock_api():
    with respx.mock(assert_all_called=False) as router:
        router.gemini = router.post(GEMINI_URL)
        router.meta = router.post(META_URL).respond(200, json={'messages': [{'id': 'wamid.out'}]})
        yield router


def text_reply(text):
    return {'candidates': [{'content': {'role': 'model', 'parts': [{'text': text}]}}]}


def call_reply(name, **args):
    return {'candidates': [{'content': {'role': 'model', 'parts': [{'functionCall': {'name': name, 'args': args}}]}}]}


def webhook_body(*messages):
    return {'object': 'whatsapp_business_account',
            'entry': [{'changes': [{'field': 'messages', 'value': {'messages': list(messages)}}]}]}


def text_msg(body, mid='wamid.1', sender='201000000001'):
    return {'from': sender, 'id': mid, 'type': 'text', 'text': {'body': body}}


def post_signed(client, payload, secret='app-secret'):
    raw = json.dumps(payload).encode()
    sig = 'sha256=' + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return client.post('/webhook', content=raw,
                       headers={'x-hub-signature-256': sig, 'content-type': 'application/json'})
