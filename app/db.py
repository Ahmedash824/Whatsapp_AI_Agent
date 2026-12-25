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


DEFAULT_REORDER_LEVEL = 4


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


class Product(Base):
    __tablename__ = 'products'
    product_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default='')
    price_minor: Mapped[int] = mapped_column(Integer)  # hundredths of the currency unit
    stock: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(default=True)


class ProductDetail(Base):
    """What only the shop admin page uses. A product without a row here still works everywhere."""
    __tablename__ = 'product_details'
    product_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    family: Mapped[str] = mapped_column(String(100))  # "Silicone case"; with model and color it makes the name
    model: Mapped[str] = mapped_column(String(60), default='')
    color: Mapped[str] = mapped_column(String(40), default='')
    location: Mapped[str] = mapped_column(String(8), default='')  # shelf letter(s) + number
    reorder_level: Mapped[int] = mapped_column(Integer, default=DEFAULT_REORDER_LEVEL)  # low when stock is below this
    cost_minor: Mapped[int | None] = mapped_column(Integer, default=None)


class OrderPick(Base):
    """An order item collected from its shelf ('picked') or not found there ('missing')."""
    __tablename__ = 'order_picks'
    order_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    state: Mapped[str] = mapped_column(String(16))
    updated_at: Mapped[datetime] = mapped_column(default=utcnow, onupdate=utcnow)


class PendingOrder(Base):
    """What a customer was asked to confirm; at most one per customer."""
    __tablename__ = 'pending_orders'
    customer_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    product_id: Mapped[str] = mapped_column(String(64))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price_minor: Mapped[int] = mapped_column(Integer)
    recipient_name: Mapped[str] = mapped_column(String(100))
    delivery_address: Mapped[str] = mapped_column(String(500))
    requested_turn: Mapped[int] = mapped_column(Integer)
    requested_at: Mapped[datetime] = mapped_column(default=utcnow)


class BotOrder(Base):
    """Details of an order placed through the bot. Its status lives in the matching Order row."""
    __tablename__ = 'bot_orders'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    customer_id: Mapped[str] = mapped_column(String(64), index=True)
    product_id: Mapped[str] = mapped_column(String(64))
    product_name: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[int] = mapped_column(Integer)
    unit_price_minor: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8))
    recipient_name: Mapped[str] = mapped_column(String(100))
    delivery_address: Mapped[str] = mapped_column(String(500))
    restocked: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)

    @property
    def order_id(self) -> str:
        """T1001, T1002...: the prefix keeps these apart from the shop system's own numbers."""
        return f'T{1000 + self.id}'

    @staticmethod
    def id_from(order_id: str) -> int | None:
        digits = order_id[1:]
        ok = order_id.startswith('T') and digits.isascii() and digits.isdigit() and 1000 < int(digits[:10]) < 2**31
        return int(digits) - 1000 if ok and len(digits) <= 10 else None


class OwnerAlert(Base):
    __tablename__ = 'owner_alerts'
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    text: Mapped[str] = mapped_column(Text)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    next_attempt_at: Mapped[datetime] = mapped_column(default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(default=None)
    created_at: Mapped[datetime] = mapped_column(default=utcnow)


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
