# WhatsApp Gemini AI Agent (reconstructed)

A FastAPI + Gemini function-calling chatbot with Meta WhatsApp Cloud API webhook support.

## Setup

```bash
python -m venv .venv
source .venv/bin/activate  # Windows PowerShell: .venv\\Scripts\\Activate.ps1
pip install -r requirements.txt
cp .env.example .env  # Windows PowerShell: Copy-Item .env.example .env
```

Fill `.env` with your real Gemini API key and Meta app credentials. **Never commit `.env`.**

## Run

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Try local chat at `http://127.0.0.1:8000/docs`, POST `/chat` with:

```json
{"session_id":"test1","message":"What's the status of order 152?"}
```

## Meta webhook

1. Expose port 8000 over HTTPS using Cloudflare Tunnel or another HTTPS host.
2. In Meta's WhatsApp configuration, set callback URL to `https://YOUR_HOST/webhook` and verify token to `META_VERIFY_TOKEN`.
3. Subscribe the WhatsApp Business Account to the `messages` webhook field.
4. Configure `META_APP_SECRET`, `META_ACCESS_TOKEN`, and `META_PHONE_NUMBER_ID`.
5. Send a WhatsApp text to the configured test/business number.

The GET endpoint verifies the Meta challenge. The POST endpoint validates Meta's SHA-256 signature, handles incoming text, calls Gemini and replies via Graph API.

## Important limitations

- This is a **reconstruction**, not an exact recovery of prior files.
- Memory, order records, and webhook deduplication are in-memory only; use a database and Redis in production.
- The webhook processes requests synchronously and may time out or retry. Production should verify and enqueue messages, respond 200 promptly, and process via workers.
- The local `/chat` endpoint has no authentication: do not expose it publicly without adding authentication.
- Meta's 24-hour customer service window and template-message rules apply.
- Check Meta's supported Graph API version and your Gemini account's supported model if API errors occur.
