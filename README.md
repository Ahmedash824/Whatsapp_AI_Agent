# WhatsApp Gemini AI Agent

A FastAPI + Gemini function-calling order-support bot for the Meta WhatsApp Cloud API.

```
Meta ──POST /webhook──▶ verify signature ─▶ store in inbound_messages ─▶ 200 (≈100 ms)
                                                     │
                         background worker ◀─────────┘
                         ├─ mark read + typing indicator
                         ├─ Gemini (+ order tools, conversation memory in DB)
                         └─ send reply (retries with backoff, never re-asks the model)
```

## Setup (local)

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements-dev.txt
Copy-Item .env.example .env         # fill in real values. Never commit .env.
uvicorn app.main:app --reload
pytest
```

The app checks its settings at startup and refuses to start if a required value is missing or still a placeholder.
Data is stored in `./data/app.db` (SQLite) by default.

> **Windows Application Control:** if `import sqlalchemy` fails with *"An Application Control policy has blocked this file"*,
> install SQLAlchemy without its compiled extensions:
> `$env:DISABLE_SQLALCHEMY_CEXT=1; pip install --force-reinstall --no-deps --no-binary sqlalchemy sqlalchemy==2.1.10`

### Try it without WhatsApp

Set `CHAT_API_KEY` and `SEED_DEMO_ORDERS=true` (demo orders 152/153/154 belong to `DEMO_CUSTOMER_ID`, default `test1`):

```powershell
curl -X POST http://127.0.0.1:8000/chat -H "X-API-Key: <CHAT_API_KEY>" -H "Content-Type: application/json" `
  -d '{"session_id":"test1","message":"What is the status of order 152?"}'
```

## Deploy (Docker)

```bash
cp .env.example .env    # real values; SEED_DEMO_ORDERS=false, long random ADMIN_API_KEY, CHAT_API_KEY empty
docker compose up -d --build
```

- The container listens on `127.0.0.1:8000`. Put HTTPS in front of it, for example Cloudflare Tunnel (`cloudflared tunnel --url http://localhost:8000`) or Caddy/nginx.
- The SQLite database lives in the `app-data` volume. To use Postgres, set `DATABASE_URL=postgresql+asyncpg://...` (asyncpg is included in the image).
- Run **one instance / one process**: the worker runs inside the web process. Scaling out means moving the worker to Redis/arq first.
- Use a **permanent System User access token** from Meta Business Settings, not the 24-hour temporary token.

## Meta webhook

1. In Meta's WhatsApp configuration, set the callback URL to `https://YOUR_HOST/webhook` and the verify token to `META_VERIFY_TOKEN`.
2. Subscribe the WhatsApp Business Account to the `messages` field.
3. Set `META_APP_SECRET`, `META_ACCESS_TOKEN` and `META_PHONE_NUMBER_ID`.

## Loading real orders: `/admin` API

Enabled when `ADMIN_API_KEY` is set. Send it as the `X-Admin-Key` header. Your shop system or a cron job pushes orders in:

```bash
curl -X POST https://YOUR_HOST/admin/orders -H "X-Admin-Key: $ADMIN_API_KEY" -H "Content-Type: application/json" \
  -d '[{"order_id":"1001","customer_id":"+20 100 123 4567","status":"shipped","item":"Blue lamp"}]'
```

`customer_id` is the customer's WhatsApp number. Spaces, `+`, `-` and brackets are stripped. Up to 1000 orders per call; existing orders are updated.

| Endpoint | Purpose |
|---|---|
| `POST /admin/orders` | Create/update orders |
| `GET /admin/orders/{id}` | Inspect one order |
| `GET /admin/messages?status=failed` | Queue inspection (`pending`, `processing`, `answered`, `done`, `failed`) |
| `POST /admin/messages/{id}/retry` | Re-queue a failed message, e.g. after fixing an expired token |

## How it behaves

- **Security:**
  - Every webhook POST must carry a valid `X-Hub-Signature-256`.
  - The Gemini key is sent as a header and never appears in URLs or logs.
  - `/chat` and `/admin` need their own keys and are disabled without them.
- **Customer scoping:** tools only see the sender's own orders.
- **Cancellation** has two steps: `request_order_cancellation`, then `confirm_order_cancellation`. The server only accepts the confirmation in a *later* customer message.
- **Reliable delivery:**
  - The message id is the primary key, so Meta's redeliveries are ignored.
  - Messages survive restarts, and each customer's messages are answered in order.
  - A generated reply is stored before sending. Failed sends are retried with backoff (`MAX_SEND_ATTEMPTS`) and then marked `failed`.
- **When Gemini fails** after retrying 429/5xx errors, the customer gets a short "try again later" reply.
- **Non-text messages** (voice notes, images…) get a polite "text only" reply. Reactions are ignored.
- **Cost control:** `RATE_LIMIT_PER_HOUR` per customer. Conversation memory is the last `HISTORY_MAX_TURNS` exchanges, trimmed by whole turns. Done messages are deleted after `MESSAGE_RETENTION_DAYS`.

## Next steps

- **Phase 3:** connect the real order source directly (Shopify/WooCommerce/custom API) if pushing to `/admin/orders` isn't enough, and add FAQ / human-handoff tools.
- **Phase 4:** template messages for replies outside Meta's 24-hour window. Voice-note support.
- **Phase 5+:** error tracking (Sentry), Alembic migrations before the first schema change, and an admin UI for conversations.
