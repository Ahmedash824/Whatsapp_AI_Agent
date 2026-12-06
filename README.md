# WhatsApp Gemini AI Agent

A FastAPI + Gemini function-calling order-support bot for the Meta WhatsApp Cloud API.

## Setup

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1          # bash: source .venv/Scripts/activate
pip install -r requirements-dev.txt
Copy-Item .env.example .env         # then fill in real values. Never commit .env.
```

The app checks its settings at startup and refuses to start if a required value is missing or still a placeholder.

## Run & test

```powershell
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
pytest
```

### Local chat (no WhatsApp needed)

Set `CHAT_API_KEY` in `.env` to enable `POST /chat` (it returns 404 while unset). Demo orders 152/153/154 belong to `DEMO_CUSTOMER_ID` (default `test1`):

```powershell
curl -X POST http://127.0.0.1:8000/chat -H "X-API-Key: <CHAT_API_KEY>" -H "Content-Type: application/json" `
  -d '{"session_id":"test1","message":"What is the status of order 152?"}'
```

To test over WhatsApp, set `DEMO_CUSTOMER_ID` to your WhatsApp number in international format without `+`.

## Meta webhook

1. Expose port 8000 over HTTPS (Cloudflare Tunnel, ngrok, or a real host).
2. In Meta's WhatsApp configuration, set the callback URL to `https://YOUR_HOST/webhook` and the verify token to `META_VERIFY_TOKEN`.
3. Subscribe the WhatsApp Business Account to the `messages` field.
4. Set `META_APP_SECRET`, `META_ACCESS_TOKEN` and `META_PHONE_NUMBER_ID`.

## How it behaves

- **Security:** every webhook POST must carry a valid `X-Hub-Signature-256`. The Gemini key is sent as a header, never in the URL. `/chat` requires `X-API-Key`.
- **Customer scoping:** tools only see the sender's own orders. The model cannot pick a different customer.
- **Cancellation** has two steps: `request_order_cancellation`, then `confirm_order_cancellation`. The server only accepts the confirmation in a *later* customer message.
- **No double replies:** each message id is claimed before processing, so Meta retries are skipped. If sending fails, Meta's retry re-sends the stored answer without asking the model again.
- **Failures:** Gemini 429/5xx errors are retried with a growing delay. If Gemini still fails, the customer gets a short "try again later" reply.
- Non-text messages (voice notes, images…) get a polite "text only" reply. Reactions are ignored.
- **Memory:** the last `HISTORY_MAX_TURNS` exchanges per customer, trimmed by whole turns so tool calls stay paired with their results.

## Known limitations (planned for Phase 2+)

- Sessions, orders and the message ledger are **in memory**: per process, lost on restart. Run a single worker.
- The webhook still handles messages before replying to Meta. Phase 2 moves to verify → enqueue → 200 → background worker.
- Orders are demo data until Phase 3 connects the real order system.
- Messages sent more than 24 hours after the customer's last message need approved templates (Phase 4).
