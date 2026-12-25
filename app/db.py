"""Database models and session factory (SQLite by default, Postgres via DATABASE_URL)."""
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import JSON, DateTime, Index, Integer, String, Text, event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


def utcnow() -> datetime:
    """Naive UTC: stored and compared the same way on SQLite and Postgres."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    type_annotation_map = {datetime: DateTime()}


class Conversation(Base):
    __tablename__ = 'conversations'
    customer_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    # List of turns; each turn is the list of Gemini `contents` for one user message.
    turns: Mapped[list] = mapped_column(JSON, default=list)
    turn_count: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class InboundMessage(Base):
    """Durable queue + dedup ledger for Telegram messages.

    message_id is "<chat id>:<message id>"; customer_id is the Telegram chat id.

    status: pending -> processing -> answered -> done, or failed after too many send attempts.
    """
    __tablename__ = 'inbound_messages'
    message_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    status: Mapped[str] = mapped_column(String(16), default='pending')
    answer: Mapped[str | None] = mapped_column(Text, default=None)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(Text, default=None)
    next_attempt_at: Mapped[datetime] = mapped_column(default=utcnow)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)
    __table_args__ = (
        Index('ix_inbound_status_next', 'status', 'next_attempt_at'),
        Index('ix_inbound_customer_created', 'customer_id', 'created_at'),
    )


class PhoneLink(Base):
    """The phone number a Telegram user shared; orders are matched by phone number."""
    __tablename__ = 'phone_links'
    telegram_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    phone: Mapped[str] = mapped_column(String(64), unique=True)
    linked_at: Mapped[datetime] = mapped_column(default=utcnow)


class Order(Base):
    """customer_id is the customer's phone number, digits only."""
    __tablename__ = 'orders'
    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32))
    item: Mapped[str] = mapped_column(String(255), default='')
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class PendingCancellation(Base):
    __tablename__ = 'pending_cancellations'
    customer_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    requested_turn: Mapped[int] = mapped_column(Integer)
    requested_at: Mapped[datetime] = mapped_column(default=utcnow)


class Cancellation(Base):
    """An order a customer cancelled through the bot, until the shop acknowledges it.

    While acknowledged_at is NULL, order updates from the shop cannot undo the cancellation.
    """
    __tablename__ = 'cancellations'
    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(64))
    cancelled_at: Mapped[datetime] = mapped_column(default=utcnow)
    acknowledged_at: Mapped[datetime | None] = mapped_column(default=None)


_engine: AsyncEngine | None = None
_sessionmaker: async_sessionmaker[AsyncSession] | None = None


async def init_db(database_url: str) -> None:
    global _engine, _sessionmaker
    url = make_url(database_url)
    if url.get_backend_name() == 'sqlite' and url.database not in (None, '', ':memory:'):
        Path(url.database).parent.mkdir(parents=True, exist_ok=True)
    _engine = create_async_engine(url)
    if url.get_backend_name() == 'sqlite':
        @event.listens_for(_engine.sync_engine, 'connect')
        def _sqlite_pragmas(conn, _):
            cur = conn.cursor()
            cur.execute('PRAGMA journal_mode=WAL')
            cur.execute('PRAGMA busy_timeout=5000')
            cur.close()
    _sessionmaker = async_sessionmaker(_engine, expire_on_commit=False)
    async with _engine.begin() as conn:
        # Fine while the schema is new; switch to Alembic migrations before changing tables.
        await conn.run_sync(Base.metadata.create_all)


def db_session() -> AsyncSession:
    if _sessionmaker is None:
        raise RuntimeError('Database not initialised')
    return _sessionmaker()


async def close_db() -> None:
    global _engine, _sessionmaker
    if _engine is not None:
        await _engine.dispose()
    _engine = _sessionmaker = None
