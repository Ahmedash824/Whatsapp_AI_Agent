"""In-process background worker: turns queued Telegram messages into replies.

app.poller only stores messages; this worker answers them. Because the
queue lives in the database, messages survive restarts and failed sends are retried with
backoff. Messages from one customer are handled one at a time, oldest first.
Runs inside the web process, so deploy a single instance (see README).
"""
import asyncio
import logging
from datetime import timedelta

from sqlalchemy import delete, func, select, update

from app.config import get_settings
from app.db import InboundMessage, Order, OwnerAlert, PendingOrder, PhoneLink, db_session, utcnow
from app.services.agent_service import FALLBACK_REPLY, chat
from app.phone import normalize_phone
from app.services.telegram_service import REMOVE_KEYBOARD, SHARE_PHONE_KEYBOARD, send_text, send_typing
from app.tools.orders import normalize_order_id, restock

logger = logging.getLogger(__name__)

UNSUPPORTED_REPLY = 'Sorry, I can only read text messages for now. Please type your question.'
WELCOME_REPLY = 'Hello! I can show you our products, take your order, and check or cancel your orders.'
SHARE_PHONE_HINT = 'To order or see your orders, please tap the "Share my phone number" button below.'
LINKED_REPLY = 'Thank you, your phone number is verified. How can I help?'
NOT_YOUR_CONTACT_REPLY = 'That is not your own phone number. ' + SHARE_PHONE_HINT
MEDIA_KINDS = ('voice', 'audio', 'photo', 'video', 'video_note', 'animation', 'document', 'sticker', 'location', 'poll')
POLL_SECONDS = 2.0
OWNER_STATUSES = ('processing', 'shipped', 'delivered', 'cancelled')
CLEANUP_EVERY = timedelta(hours=1)


def message_kind(msg: dict) -> str:
    """'text', 'contact', a media kind, or 'other' (service messages, which get no reply)."""
    return next((k for k in ('text', 'contact', *MEDIA_KINDS) if k in msg), 'other')


async def linked_phone(telegram_id: str) -> str | None:
    async with db_session() as db:
        link = await db.get(PhoneLink, telegram_id)
        return link.phone if link else None


async def link_phone(telegram_id: str, contact: dict) -> str:
    """Link a shared contact, but only if it is the sender's own: this is what proves who they are."""
    phone = normalize_phone(contact.get('phone_number', ''))
    if str(contact.get('user_id')) != telegram_id or not phone:
        return NOT_YOUR_CONTACT_REPLY
    async with db_session() as db:
        # The number may have belonged to another Telegram account before; the newest owner wins.
        await db.execute(delete(PhoneLink).where(PhoneLink.phone == phone, PhoneLink.telegram_id != telegram_id))
        await db.merge(PhoneLink(telegram_id=telegram_id, phone=phone, linked_at=utcnow()))
        await db.commit()
    return LINKED_REPLY


async def set_status(args: list[str]) -> str:
    """The owner's "/status T1001 shipped" command."""
    if len(args) != 2 or args[1].lower() not in OWNER_STATUSES:
        return f'Usage: /status T1001 shipped\nStatuses: {", ".join(OWNER_STATUSES)}'
    order_id, status = normalize_order_id(args[0]), args[1].lower()
    async with db_session() as db:
        # One statement, so a customer cancelling at this moment is never overwritten.
        result = await db.execute(update(Order).where(Order.order_id == order_id, Order.status != 'cancelled')
                                  .values(status=status, updated_at=utcnow()))
        if result.rowcount == 0:
            exists = await db.get(Order, order_id) is not None
            return f'Order {order_id} is already cancelled.' if exists else f'Order {order_id} not found.'
        if status == 'cancelled':
            await restock(db, order_id)
        await db.commit()
    return f'Order {order_id} is now {status}.'


async def reply_for(telegram_id: str, msg: dict) -> str | None:
    """The reply for one inbound message, or None if it needs no reply."""
    kind = message_kind(msg)
    if kind == 'contact':
        return await link_phone(telegram_id, msg['contact'])
    if kind == 'text':
        text = msg['text'].strip()
        if not text:
            return None
        command, *args = text.split()
        if command == '/myid':
            return f'Your Telegram ID is {telegram_id}'
        if command == '/status' and telegram_id == get_settings().owner_telegram_id:
            return await set_status(args)
        phone = await linked_phone(telegram_id)
        if command == '/start':
            return WELCOME_REPLY if phone else f'{WELCOME_REPLY} {SHARE_PHONE_HINT}'
        try:
            return await chat(telegram_id, text, phone)
        except Exception:
            # Gemini down / bad response: tell the customer rather than stay silent.
            logger.exception('Agent failed for message %s:%s', telegram_id, msg.get('message_id'))
            return FALLBACK_REPLY
    return UNSUPPORTED_REPLY if kind in MEDIA_KINDS else None


async def keyboard_for(telegram_id: str, msg: dict) -> dict | None:
    """Offer the share-phone button until a phone is linked, then remove it."""
    if await linked_phone(telegram_id) is None:
        return SHARE_PHONE_KEYBOARD
    return REMOVE_KEYBOARD if message_kind(msg) == 'contact' else None


class MessageWorker:
    def __init__(self):
        self._wake = asyncio.Event()
        self._alert_wake = asyncio.Event()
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
        self._tasks.append(asyncio.create_task(self._alert_loop(), name='owner-alerts'))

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
                    if get_settings().owner_telegram_id:
                        n += await db.scalar(select(func.count()).select_from(OwnerAlert).where(
                            OwnerAlert.sent_at.is_(None), OwnerAlert.next_attempt_at <= utcnow()))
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
                    self._alert_wake.set()  # the message may have placed or cancelled an order
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception('Worker loop error')
                await asyncio.sleep(POLL_SECONDS)

    async def _alert_loop(self) -> None:
        while True:
            self._alert_wake.clear()
            try:
                await self._send_alerts()
            except Exception:
                logger.exception('Owner alert loop error')
            try:
                await asyncio.wait_for(self._alert_wake.wait(), POLL_SECONDS)
            except TimeoutError:
                pass

    async def _send_alerts(self) -> None:
        owner = get_settings().owner_telegram_id
        if not owner:
            return
        async with db_session() as db:
            due = (await db.scalars(select(OwnerAlert).where(
                OwnerAlert.sent_at.is_(None), OwnerAlert.next_attempt_at <= utcnow())
                .order_by(OwnerAlert.id).limit(20))).all()
            for alert in due:
                try:
                    await send_text(owner, alert.text)
                    alert.sent_at = utcnow()
                except Exception as exc:  # keep trying: a missed order is worse than a late alert
                    alert.attempts += 1
                    alert.next_attempt_at = utcnow() + timedelta(seconds=min(3600, 5 * 2 ** min(alert.attempts, 10)))
                    logger.error('Owner alert %d failed (attempt %d): %s', alert.id, alert.attempts, exc)
                await db.commit()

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
            if message_kind(job.payload) == 'text':
                await send_typing(job.customer_id)
            answer = await reply_for(job.customer_id, job.payload)
            if answer is None:
                await self._save(job.message_id, status='done')
                return
            # Persist before sending: a send retry re-sends this instead of asking the model again.
            await self._save(job.message_id, status='processing', answer=answer)
        try:
            await send_text(job.customer_id, answer, await keyboard_for(job.customer_id, job.payload))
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
            await db.execute(delete(OwnerAlert).where(OwnerAlert.sent_at < cutoff))
            await db.execute(delete(PendingOrder).where(PendingOrder.requested_at < now - timedelta(days=1)))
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
