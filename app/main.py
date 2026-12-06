import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel, Field

from app.config import get_settings
from app.http_client import close_client
from app.routes.webhook import router as webhook_router
from app.services.agent_service import AgentError, chat
from app.tools.orders import seed_demo_orders


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()  # fails fast with a clear error if required settings are missing
    logging.basicConfig(level=settings.log_level.upper(),
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)  # don't log every request URL
    seed_demo_orders(settings.demo_customer_id)
    if settings.chat_api_key is None:
        logging.getLogger(__name__).info('CHAT_API_KEY not set: /chat test endpoint is disabled')
    yield
    await close_client()


app = FastAPI(title='WhatsApp Gemini AI Agent', lifespan=lifespan)
app.include_router(webhook_router)


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=4000)


@app.get('/')
async def health():
    return {'status': 'running'}


@app.post('/chat')
async def local_chat(request: ChatRequest, x_api_key: str | None = Header(None)):
    key = get_settings().chat_api_key
    if key is None:
        raise HTTPException(status_code=404, detail='Not Found')
    if not hmac.compare_digest(x_api_key or '', key.get_secret_value()):
        raise HTTPException(status_code=401, detail='Invalid API key')
    try:
        answer = await chat(request.session_id, request.message)
    except AgentError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {'status': 'success', 'response': answer}
