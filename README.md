# Telegram Gemini AI Agent

A FastAPI + Gemini function-calling shop bot for Telegram: customers browse products, order (cash on delivery), and check or cancel orders.

```
Telegram ◀──getUpdates (long polling)── poller ─▶ store in inbound_messages ─▶ confirm to Telegram
                                                          │
                              background worker ◀─────────┘
                              ├─ typing indicator
                              ├─ Gemini (+ order tools, conversation memory in DB)
                              └─ send reply (retries with backoff, never re-asks the model)
```

The bot fetches its messages itself, so it needs no public URL, HTTPS or webhook.

## Create the bot

1. In Telegram, open **@BotFather**, send `/newbot` and follow the steps.
2. Put the token it gives you in `.env` as `TELEGRAM_BOT_TOKEN`. Anyone with the token controls the bot, so keep it private.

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

### Try it without Telegram

Set `CHAT_API_KEY` and `SEED_DEMO_ORDERS=true` (demo orders 152/153/154 belong to `DEMO_CUSTOMER_ID`, default `test1`).
To try the demo orders in Telegram, set `DEMO_CUSTOMER_ID` to your own phone number (digits only, with country code).

```powershell
curl -X POST http://127.0.0.1:8000/chat -H "X-API-Key: <CHAT_API_KEY>" -H "Content-Type: application/json" `
  -d '{"session_id":"test1","message":"What is the status of order 152?"}'
```

## Deploy (Docker)

```bash
cp .env.example .env    # real values; long random ADMIN_API_KEY, CHAT_API_KEY empty
docker compose up -d --build
```

- The container listens on `127.0.0.1:8000` (change it with `APP_PORT`), used only by `/admin` and `/chat`. If your shop system runs on another machine, put HTTPS in front (Caddy, nginx or a Cloudflare Tunnel).
- The SQLite database lives in the `app-data` volume. To use Postgres, set `DATABASE_URL=postgresql+asyncpg://...` in `.env` (asyncpg is included in the image).
- Run **one instance only**: Telegram allows one poller per bot, and the worker runs inside the web process.
- Telegram keeps unread messages for up to 24 hours, so longer downtime loses messages.

## Shop admin page

Set `DASHBOARD_PASSWORD` (10+ characters) in `.env`, restart, and open `http://127.0.0.1:8000/dashboard` (use your `APP_PORT`).

The page is in Arabic. Set `SHOP_NAME` to show your shop's name at the top.

- **الطلبات (orders):** new → preparing → with the courier → delivered, plus returned and cancelled. A bot order can only go to the courier after its item is marked as collected. Cancelling or returning puts the items back in stock, unless the item was reported missing. Customers are not notified automatically.
- **المخزن (inventory):** stock by model and color. Tap a cell to add arrived pieces or remove damaged ones, or edit prices, places and limits. The name customers see is built from type, model and color.
- **أماكن البضاعة (shelves):** what is on each shelf (`أ١`, `ب٢`…), and where one order's items are.
- **النواقص (shortages):** products below their reorder limit, with suggested quantities. The order text opens in WhatsApp; you choose the supplier and send it.
- **موبايل عامل المخزن (warehouse worker):** a phone screen at `/dashboard#worker` that shows one item to collect at a time. A missing item can be swapped for another color at the same price from the orders page. The worker signs in with the same password as the owner.

The page is only reachable from this machine. Put HTTPS in front of it before opening it to other devices.
Changing the password signs everyone out.

## Products and ordering

Set `CURRENCY` and `OWNER_TELEGRAM_ID` in `.env` (send `/myid` to the bot to get your ID), then load your products. The easiest way
is the shop admin page. To load many at once, use the form at `http://127.0.0.1:8000/docs` under `POST /admin/products`, with your `ADMIN_API_KEY` as `x-admin-key`:

```json
[{"product_id": "CASE-IP15-BLACK", "name": "iPhone 15 case, black", "description": "Silicone", "price": "150.00", "stock": 20}]
```

- Sending the same `product_id` again updates the product. `"active": false` hides it. The bot shows at most 100 products.
- `SEED_DEMO_PRODUCTS=true` adds three sample cases. To remove them, turn it off and set them to `"active": false`.
- The customer sees the details and total, and the order is placed only after they reply yes in a *later* message.
- Placing an order takes the stock and cancelling returns it. Each order holds one product. Delivery fees are not included.
- The owner gets a Telegram alert for each new or cancelled order and updates orders by sending the bot `/status T1001 shipped`
  (or `processing`, `delivered`, `returned`, `cancelled`). Customers see the new status when they ask.

## Loading real orders: `/admin` API

Enabled when `ADMIN_API_KEY` is set. Send it as the `X-Admin-Key` header. Your shop system or a cron job pushes orders in:

```bash
curl -X POST https://YOUR_HOST/admin/orders -H "X-Admin-Key: $ADMIN_API_KEY" -H "Content-Type: application/json" \
  -d '[{"order_id":"1001","customer_id":"+20 100 123 4567","status":"shipped","item":"Blue lamp"}]'
```

`customer_id` is the customer's phone number in international format. Spaces, `+`, `-` and brackets are stripped. Up to 1000 orders per call; existing orders are updated.

### Cancellations

When a customer cancels through the bot, your shop has to find out:

1. Poll `GET /admin/cancellations` for new cancellations.
2. Cancel the order in your shop, then call `POST /admin/cancellations/{order_id}/ack`. Pushing the order with status `cancelled` also acknowledges it.

Until then the order stays `cancelled` in the bot, whatever status you push; such orders are listed in `kept_cancelled` in the
`POST /admin/orders` response. After the acknowledgement your updates apply normally, for example if it had already shipped.

| Endpoint | Purpose |
|---|---|
| `POST /admin/orders` | Create/update orders |
| `GET /admin/orders/{id}` | Inspect one order |
| `GET /admin/cancellations` | Customer cancellations not yet acknowledged |
| `POST /admin/cancellations/{id}/ack` | Mark a cancellation as handled |
| `POST /admin/products`, `GET /admin/products` | Create/update and list products |
| `GET /admin/bot-orders` | Orders placed through the bot, with delivery details |
| `GET /admin/messages?status=failed` | Queue inspection (`pending`, `processing`, `answered`, `done`, `failed`) |
| `POST /admin/messages/{id}/retry` | Re-queue a failed message, e.g. after fixing an expired token |

## How it behaves

- **Security:**
  - The bot only answers private chats, never groups.
  - The Gemini key is sent as a header and never appears in URLs or logs.
  - `/chat` and `/admin` need their own keys and are disabled without them.
- **Customer scoping:** customers tap *Share my phone number* once. Only their own Telegram contact is accepted, never a typed number, and tools only see orders for that number.
- **Cancellation** has two steps: `request_order_cancellation`, then `confirm_order_cancellation`. The server only accepts the confirmation in a *later* customer message.
- **Reliable delivery:**
  - Messages are confirmed to Telegram only after they are stored, and redeliveries are ignored.
  - Messages survive restarts, and each customer's messages are answered in order.
  - A generated reply is stored before sending. Failed sends are retried with backoff (`MAX_SEND_ATTEMPTS`) and then marked `failed`.
- **When Gemini fails** after retrying 429/5xx errors, the customer gets a short "try again later" reply.
- **Gemini free tier:** `gemini-3.5-flash-lite` allows 15 requests a minute, and each customer message uses 1 to 4. For more than about five messages a minute, enable billing on the Gemini key.
- **Non-text messages** (voice notes, images…) get a polite "text only" reply. Service messages are ignored.
- **Cost control:** `RATE_LIMIT_PER_HOUR` per customer. Conversation memory is the last `HISTORY_MAX_TURNS` exchanges, trimmed by whole turns. Done messages are deleted after `MESSAGE_RETENTION_DAYS`.

## Next steps

- **Phase 3:** connect the real order source directly (Shopify/WooCommerce/custom API) if pushing to `/admin/orders` isn't enough, and add FAQ / human-handoff tools.
- **Phase 4:** voice-note support.
- **Phase 5+:** error tracking (Sentry), Alembic migrations before the first change to an existing table, and an admin UI for conversations.
