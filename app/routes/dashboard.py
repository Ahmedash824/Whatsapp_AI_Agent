"""Shop admin page: orders, inventory and overview, behind a password login.

Disabled (404) unless DASHBOARD_PASSWORD is set.
"""
import hashlib
import hmac
import secrets
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import BigInteger, String, cast, func, or_, select, update

from app.config import get_settings
from app.db import BotOrder, Order, Product, db_session
from app.tools.orders import OWNER_STATUSES, change_status

STATIC = Path(__file__).parent.parent / 'static'
COOKIE = 'dashboard_session'
SESSION_SECONDS = 7 * 24 * 3600
MAX_FAILED_LOGINS, FAILED_LOGIN_WINDOW = 10, 300
LOW_STOCK = 3
PAGE_SIZE = 50
OPEN_STATUSES = ('pending', 'processing')
PAGE_HEADERS = {
    'Content-Security-Policy': "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer', 'Cache-Control': 'no-cache',
}
_failed_logins: deque[float] = deque()


def _password() -> str:
    password = get_settings().dashboard_password
    if password is None:
        raise HTTPException(status_code=404, detail='Not Found')
    return password.get_secret_value()


def _sign(expires: str) -> str:
    # Keyed on the password too, so changing it signs everyone out.
    key = hashlib.sha256(f'{_password()}\n{get_settings().telegram_bot_token.get_secret_value()}'.encode()).digest()
    return hmac.new(key, f'dashboard:{expires}'.encode(), hashlib.sha256).hexdigest()


def require_header(request: Request) -> None:
    """Browsers cannot add this header from another site, so other pages cannot act as the owner."""
    _password()
    if request.headers.get('x-dashboard') != '1':
        raise HTTPException(status_code=403, detail='Forbidden')


def require_login(request: Request, response: Response) -> None:
    expires, _, signature = request.cookies.get(COOKIE, '').partition('.')
    valid = hmac.compare_digest(signature.encode(), _sign(expires).encode())
    if not valid or int(expires) < time.time():
        raise HTTPException(status_code=401, detail='Please sign in')
    response.headers['Cache-Control'] = 'no-store'


router = APIRouter(prefix='/dashboard', include_in_schema=False)
api = APIRouter(prefix='/api', dependencies=[Depends(require_header), Depends(require_login)])


def _file(name: str) -> FileResponse:
    _password()
    return FileResponse(STATIC / name, headers=PAGE_HEADERS)


@router.get('')
async def page():
    return _file('dashboard.html')


@router.get('/app.js')
async def script():
    return _file('dashboard.js')


@router.get('/app.css')
async def styles():
    return _file('dashboard.css')


class Login(BaseModel):
    password: str = Field(max_length=200)


@router.post('/login', dependencies=[Depends(require_header)])
async def login(body: Login, request: Request, response: Response):
    now = time.monotonic()
    while _failed_logins and _failed_logins[0] < now - FAILED_LOGIN_WINDOW:
        _failed_logins.popleft()
    if len(_failed_logins) >= MAX_FAILED_LOGINS:
        raise HTTPException(status_code=429, detail='Too many wrong passwords. Try again in a few minutes.')
    if not hmac.compare_digest(body.password.encode(), _password().encode()):
        _failed_logins.append(now)
        raise HTTPException(status_code=401, detail='Wrong password')
    expires = str(int(time.time()) + SESSION_SECONDS)
    response.set_cookie(COOKIE, f'{expires}.{_sign(expires)}', max_age=SESSION_SECONDS, path='/dashboard',
                        httponly=True, samesite='strict', secure=request.url.scheme == 'https')
    return {'status': 'ok'}


@router.post('/logout', dependencies=[Depends(require_header)])
async def logout(response: Response):
    response.delete_cookie(COOKIE, path='/dashboard')
    return {'status': 'ok'}


def _amount(minor) -> str:
    return f'{Decimal(int(minor)) / 100:,.2f}'


@api.get('/overview')
async def overview(day_start: datetime):
    """day_start is midnight where the owner is: only their browser knows their time zone."""
    if day_start.tzinfo:
        day_start = day_start.astimezone(timezone.utc).replace(tzinfo=None)
    total = func.sum(cast(BotOrder.unit_price_minor, BigInteger) * BotOrder.quantity)
    kept = select(BotOrder.currency, total).join(Order, Order.order_id == _bot_order_id()).where(
        Order.status != 'cancelled').group_by(BotOrder.currency).order_by(BotOrder.currency)
    async with db_session() as db:
        count = lambda q: db.scalar(select(func.count()).select_from(q.subquery()))  # noqa: E731
        sales = {'today': await db.execute(kept.where(BotOrder.created_at >= day_start)), 'all': await db.execute(kept)}
        sales = {k: ' + '.join(f'{_amount(t)} {c}' for c, t in rows) or f'0.00 {get_settings().currency}'
                 for k, rows in sales.items()}
        return {
            'orders_today': await count(select(BotOrder.id).where(BotOrder.created_at >= day_start)),
            'to_ship': await count(select(Order.order_id).where(Order.status.in_(OPEN_STATUSES))),
            'low_stock': await count(select(Product.product_id).where(
                Product.active.is_(True), Product.stock <= LOW_STOCK)),
            'low_stock_limit': LOW_STOCK, 'sales_today': sales['today'], 'sales_all': sales['all'],
            'currency': get_settings().currency,
        }


def _bot_order_id():
    """SQL version of BotOrder.order_id."""
    return 'T' + cast(BotOrder.id + 1000, String)


@api.get('/orders')
async def orders(status: str = 'all', q: str = '', offset: int = 0):
    placed = func.coalesce(BotOrder.created_at, Order.updated_at)
    query = select(Order, BotOrder, placed).outerjoin(BotOrder, Order.order_id == _bot_order_id())
    if status == 'open':
        query = query.where(Order.status.in_(OPEN_STATUSES))
    elif status != 'all':
        query = query.where(Order.status == status)
    if q := q.strip():
        query = query.where(or_(*(c.icontains(q.lstrip('#+'), autoescape=True) for c in (
            Order.order_id, Order.customer_id, Order.item, BotOrder.recipient_name, BotOrder.delivery_address))))
    async with db_session() as db:
        rows = (await db.execute(query.order_by(placed.desc(), Order.order_id.desc())
                                 .offset(max(offset, 0)).limit(PAGE_SIZE + 1))).all()
    return {'more': len(rows) > PAGE_SIZE, 'orders': [{
        'order_id': o.order_id, 'status': o.status, 'item': o.item, 'phone': o.customer_id,
        'placed_at': at.isoformat() + 'Z',
        'name': b.recipient_name if b else '', 'address': b.delivery_address if b else '',
        'total': f'{_amount(b.unit_price_minor * b.quantity)} {b.currency}' if b else '',
    } for o, b, at in rows[:PAGE_SIZE]]}


class StatusIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)  # in the body: shop order numbers may contain "/"
    status: Literal[OWNER_STATUSES]


@api.post('/orders/status')
async def set_order_status(body: StatusIn):
    result = await change_status(body.order_id, body.status)
    if result == 'missing':
        raise HTTPException(status_code=404, detail='Order not found')
    if result == 'cancelled':
        raise HTTPException(status_code=409, detail=f'Order {body.order_id} is already cancelled')
    return {'status': body.status}


class ProductEdit(BaseModel):
    product_id: str | None = Field(None, max_length=64)  # None creates a product
    name: str = Field(min_length=1, max_length=200)
    description: str = Field('', max_length=1000)
    price: Decimal = Field(ge=0, le=10_000_000, decimal_places=2)
    stock: int = Field(ge=0, le=1_000_000)
    stock_was: int = 0  # what the form showed when it was opened
    active: bool = True


@api.get('/products')
async def products():
    async with db_session() as db:
        rows = (await db.scalars(select(Product).order_by(Product.active.desc(), Product.name))).all()
    return [{'product_id': p.product_id, 'name': p.name, 'description': p.description, 'stock': p.stock,
             'price': f'{Decimal(p.price_minor) / 100:.2f}', 'price_text': f'{_amount(p.price_minor)} {get_settings().currency}',
             'active': p.active, 'low': p.active and p.stock <= LOW_STOCK} for p in rows]


@api.post('/products')
async def save_product(body: ProductEdit):
    values = {'name': body.name.strip(), 'description': body.description.strip(),
              'price_minor': int(body.price * 100), 'active': body.active}
    if not values['name']:
        raise HTTPException(status_code=422, detail='Enter a product name')
    async with db_session() as db:
        if body.product_id is None:
            product_id = f'P-{secrets.token_hex(4).upper()}'
            db.add(Product(product_id=product_id, stock=body.stock, **values))
        else:
            product_id = body.product_id
            # Apply the change, not the number: an order may have taken stock while the form was open.
            change = body.stock - body.stock_was
            result = await db.execute(update(Product).where(
                Product.product_id == product_id, Product.stock + change >= 0)
                .values(stock=Product.stock + change, **values))
            if result.rowcount == 0:
                if await db.get(Product, product_id) is None:
                    raise HTTPException(status_code=404, detail='Product not found')
                raise HTTPException(status_code=409, detail='New orders just used this stock. Close and try again.')
        await db.commit()
    return {'product_id': product_id}


router.include_router(api)
