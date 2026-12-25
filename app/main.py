import hmac
import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.config import get_settings
from app.db import close_db, db_session, init_db
from app.http_client import close_client
from app.poller import TelegramPoller
from app.routes.admin import router as admin_router
from app.routes.dashboard import router as dashboard_router
from app.services.agent_service import AgentError, chat
from app.tools.orders import seed_demo_orders
from app.tools.shop import seed_demo_products
from app.worker import get_worker, reset_worker

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(_: FastAPI):
    settings = get_settings()  # fails fast with a clear error if required settings are missing
    logging.basicConfig(level=settings.log_level.upper(),
                        format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    logging.getLogger('httpx').setLevel(logging.WARNING)  # request URLs contain the bot token
    await init_db(settings.database_url)
    if settings.seed_demo_orders:
        async with db_session() as db:
            await seed_demo_orders(db, settings.demo_customer_id)
        logger.info('Demo orders 152/153/154 seeded for %s', settings.demo_customer_id)
    if settings.seed_demo_products:
        async with db_session() as db:
            await seed_demo_products(db)
    if not settings.owner_telegram_id:
        logger.warning('OWNER_TELEGRAM_ID is not set: nobody is alerted about new orders')
    for name, key in (('/chat', settings.chat_api_key), ('/admin', settings.admin_api_key),
                      ('/dashboard', settings.dashboard_password)):
        if key is None:
            logger.info('%s is disabled (no key configured)', name)
    worker = get_worker()
    await worker.start()
    poller = TelegramPoller()
    await poller.start()
    try:
        yield
    finally:
        await poller.stop()
        await worker.stop()
        reset_worker()
        await close_client()
        await close_db()


app = FastAPI(title='Telegram Gemini AI Agent', lifespan=lifespan)
app.include_router(admin_router)
app.include_router(dashboard_router)


class ChatRequest(BaseModel):
    session_id: str = Field(min_length=1, max_length=64)
    message: str = Field(min_length=1, max_length=4000)


@app.get('/')
async def health():
    try:
        async with db_session() as db:
            await db.execute(text('SELECT 1'))
    except Exception:
        logger.exception('Health check: database unavailable')
        return JSONResponse({'status': 'degraded', 'database': 'unavailable'}, status_code=503)
    return {'status': 'running'}


@app.post('/chat')
async def local_chat(request: ChatRequest, x_api_key: str | None = Header(None)):
    key = get_settings().chat_api_key
    if key is None:
        raise HTTPException(status_code=404, detail='Not Found')
    if not hmac.compare_digest(x_api_key or '', key.get_secret_value()):
        raise HTTPException(status_code=401, detail='Invalid API key')
    try:
        answer = await chat(request.session_id, request.message, customer_id=request.session_id)
    except AgentError as exc:
        raise HTTPException(status_code=502, detail=str(exc))
    return {'status': 'success', 'response': answer}
