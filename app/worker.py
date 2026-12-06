"""In-process background worker: turns queued WhatsApp messages into replies.

The webhook only stores messages (fast 200 to Meta); this worker answers them. Because the
queue lives in the database, messages survive restarts and failed sends are retried with
backoff. Messages from one customer are handled one at a time, oldest first.
Runs inside the web process, so deploy a single instance (see README).
"""
import asyncio
import logging
from datetime import timedelta

from sqlalchemy import delete, func, select, update

from app.config import get_settings
from app.db import InboundMessage, db_session, utcnow
from app.services.agent_service import FALLBACK_REPLY, chat
from app.services.meta_service import mark_read_with_typing, send_text

logger = logging.getLogger(__name__)

UNSUPPORTED_REPLY = 'Sorry, I can only read text messages for now. Please type your question.'
MEDIA_TYPES = {'audio', 'image', 'video', 'document', 'sticker', 'location', 'contacts', 'unsupported'}
# 'reaction', 'system', 'button', 'interactive', 'order' etc. get no reply.
POLL_SECONDS = 2.0
CLEANUP_EVERY = timedelta(hours=1)


async def reply_for(msg: dict) -> str | None:
    """The reply for one inbound message, or None if it needs no reply."""
    msg_type = msg.get('type')
    if msg_type == 'text':
        text = (msg.get('text') or {}).get('body', '').strip()
        if not text:
            return None
        try:
            return await chat(msg['from'], text)
        except Exception:
            # Gemini down / bad response: tell the customer rather than stay silent.
            logger.exception('Agent failed for message %s', msg.get('id'))
            return FALLBACK_REPLY
    if msg_type in MEDIA_TYPES:
        return UNSUPPORTED_REPLY
    return None


class MessageWorker:
    def __init__(self):
        self._wake = asyncio.Event()
        self._tasks: list[asyncio.Task] = []
        self._busy_customers: set[str] = set()
        self._last_cleanup = utcnow() - CLEANUP_EVERY

    def notify(self) -> None:
        self._wake.set()

    async def start(self) -> None:
        # Anything left 'processing' by a crash/restart goes back in the queue.
        async with db_session() as db:
            await db.execute(update(InboundMessage)
                             .where(InboundMessage.status == 'processing', InboundMessage.answer.is_(None))
                             .values(status='pending'))
            await db.execute(update(InboundMessage)
                             .where(InboundMessage.status == 'processing', InboundMessage.answer.is_not(None))
                             .values(status='answered'))
            await db.commit()
        n = max(1, get_settings().worker_concurrency)
        self._tasks = [asyncio.create_task(self._loop(), name=f'message-worker-{i}') for i in range(n)]

    async def stop(self) -> None:
        for t in self._tasks:
            t.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []

    async def drain(self, timeout: float = 10) -> None:
        """Wait until nothing is runnable right now (used by tests)."""
        async def _idle():
            while True:
                async with db_session() as db:
                    n = await db.scalar(select(func.count()).select_from(InboundMessage).where(
                        InboundMessage.status.in_(('pending', 'processing')) |
                        ((InboundMessage.status == 'answered') & (InboundMessage.next_attempt_at <= utcnow()))))
                if not n and not self._busy_customers:
                    return
                self.notify()
                await asyncio.sleep(0.01)
        await asyncio.wait_for(_idle(), timeout)

    async def _loop(self) -> None:
        while True:
            try:
                await self._maybe_cleanup()
                job = await self._claim_next()
                if job is None:
                    self._wake.clear()
                    try:
                        await asyncio.wait_for(self._wake.wait(), POLL_SECONDS)
                    except TimeoutError:
                        pass
                    continue
                try:
                    await self._process(job)
                finally:
                    self._busy_customers.discard(job.customer_id)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception('Worker loop error')
                await asyncio.sleep(POLL_SECONDS)

    async def _claim_next(self) -> InboundMessage | None:
        async with db_session() as db:
            candidates = (await db.scalars(
                select(InboundMessage)
                .where(InboundMessage.status.in_(('pending', 'answered')), InboundMessage.next_attempt_at <= utcnow())
                .order_by(InboundMessage.created_at).limit(50))).all()
            for m in candidates:
                if m.customer_id in self._busy_customers:
                    continue
                self._busy_customers.add(m.customer_id)  # reserve before any await
                result = await db.execute(
                    update(InboundMessage)
                    .where(InboundMessage.message_id == m.message_id, InboundMessage.status == m.status)
                    .values(status='processing', updated_at=utcnow()))
                await db.commit()
                if result.rowcount == 1:
                    return m
                self._busy_customers.discard(m.customer_id)
        return None

    async def _save(self, message_id: str, **values) -> None:
        async with db_session() as db:
            await db.execute(update(InboundMessage).where(InboundMessage.message_id == message_id)
                             .values(updated_at=utcnow(), **values))
            await db.commit()

    async def _rate_limited(self, job: InboundMessage) -> bool:
        """True if the customer already sent `limit` messages in the hour before this one."""
        limit = get_settings().rate_limit_per_hour
        if limit <= 0:
            return False
        async with db_session() as db:
            earlier = await db.scalar(select(func.count()).select_from(InboundMessage).where(
                InboundMessage.customer_id == job.customer_id,
                InboundMessage.created_at < job.created_at,
                InboundMessage.created_at > job.created_at - timedelta(hours=1)))
        return earlier >= limit

    async def _process(self, job: InboundMessage) -> None:
        s = get_settings()
        answer = job.answer
        if answer is None:
            if await self._rate_limited(job):
                logger.warning('Rate limit hit for %s; message %s not answered', job.customer_id, job.message_id)
                await self._save(job.message_id, status='done', last_error='rate limited')
                return
            if job.payload.get('type') == 'text':
                await mark_read_with_typing(job.message_id)
            answer = await reply_for(job.payload)
            if answer is None:
                await self._save(job.message_id, status='done')
                return
            # Persist before sending: a send retry re-sends this instead of asking the model again.
            await self._save(job.message_id, status='processing', answer=answer)
        try:
            await send_text(job.customer_id, answer)
        except Exception as exc:
            attempts = job.attempts + 1
            logger.exception('Send failed for %s (attempt %d/%d)', job.message_id, attempts, s.max_send_attempts)
            if attempts >= s.max_send_attempts:
                await self._save(job.message_id, status='failed', attempts=attempts, last_error=str(exc)[:500])
            else:
                await self._save(job.message_id, status='answered', attempts=attempts, last_error=str(exc)[:500],
                                 next_attempt_at=utcnow() + timedelta(seconds=5 * 2 ** attempts))
            return
        await self._save(job.message_id, status='done', last_error=None)

    async def _maybe_cleanup(self) -> None:
        now = utcnow()
        if now - self._last_cleanup < CLEANUP_EVERY:
            return
        self._last_cleanup = now
        cutoff = now - timedelta(days=get_settings().message_retention_days)
        async with db_session() as db:
            result = await db.execute(delete(InboundMessage).where(
                InboundMessage.status.in_(('done', 'failed')), InboundMessage.created_at < cutoff))
            await db.commit()
        if result.rowcount:
            logger.info('Deleted %d old inbound messages', result.rowcount)


_worker: MessageWorker | None = None


def get_worker() -> MessageWorker:
    global _worker
    if _worker is None:
        _worker = MessageWorker()
    return _worker


def reset_worker() -> None:
    global _worker
    _worker = None
