"""Shop admin page (in Arabic): orders, picking, inventory, shelves and shortages, behind a password login.

Disabled (404) unless DASHBOARD_PASSWORD is set.
"""
import hashlib
import hmac
import re
import secrets
import time
from collections import deque
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import BigInteger, String, cast, exists, func, or_, select, update

from app.config import get_settings
from app.db import (
    DEFAULT_REORDER_LEVEL, BotOrder, Order, OrderPick, Product, ProductDetail, db_session, utcnow,
)
from app.tools.orders import FINAL_STATUSES, OWNER_STATUSES, change_status

STATIC = Path(__file__).parent.parent / 'static'
COOKIE = 'dashboard_session'
SESSION_SECONDS = 7 * 24 * 3600
MAX_FAILED_LOGINS, FAILED_LOGIN_WINDOW = 10, 300
PAGE_SIZE = 50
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
        raise HTTPException(status_code=401, detail='سجّل دخولك الأول')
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


@router.get('/icons.js')
async def icons():
    return _file('icons.js')


@router.get('/app.css')
async def styles():
    return _file('dashboard.css')


@router.get('/font.woff2')
async def font():
    return _file('noto-sans-arabic.woff2')


class Login(BaseModel):
    password: str = Field(max_length=200)


@router.post('/login', dependencies=[Depends(require_header)])
async def login(body: Login, request: Request, response: Response):
    now = time.monotonic()
    while _failed_logins and _failed_logins[0] < now - FAILED_LOGIN_WINDOW:
        _failed_logins.popleft()
    if len(_failed_logins) >= MAX_FAILED_LOGINS:
        raise HTTPException(status_code=429, detail='كلمة السر اتكتبت غلط كتير. جرّب تاني بعد كام دقيقة.')
    if not hmac.compare_digest(body.password.encode(), _password().encode()):
        _failed_logins.append(now)
        raise HTTPException(status_code=401, detail='كلمة السر غلط')
    expires = str(int(time.time()) + SESSION_SECONDS)
    response.set_cookie(COOKIE, f'{expires}.{_sign(expires)}', max_age=SESSION_SECONDS, path='/dashboard',
                        httponly=True, samesite='strict', secure=request.url.scheme == 'https')
    return {'status': 'ok'}


@router.post('/logout', dependencies=[Depends(require_header)])
async def logout(response: Response):
    response.delete_cookie(COOKIE, path='/dashboard')
    return {'status': 'ok'}


def _bot_order_id():
    """SQL version of BotOrder.order_id."""
    return 'T' + cast(BotOrder.id + 1000, String)


_reorder_level = func.coalesce(ProductDetail.reorder_level, DEFAULT_REORDER_LEVEL)


def _name(family: str, model: str, color: str) -> str:
    """The name customers see: "Silicone case iPhone 15, pink"."""
    name = ' '.join(filter(None, (family, model)))
    comma = '،' if re.search('[\u0600-\u06ff]', name) else ','
    return f'{name}{comma} {color}' if color else name


def _product(p: Product, d: ProductDetail | None) -> dict:
    # A product renamed through /admin/products no longer matches its parts: show the new name whole.
    split = d is not None and _name(d.family, d.model, d.color) == p.name
    level = d.reorder_level if d else DEFAULT_REORDER_LEVEL
    return {
        'product_id': p.product_id, 'name': p.name, 'description': p.description, 'stock': p.stock,
        'price': p.price_minor, 'active': p.active, 'low': p.active and p.stock < level, 'reorder_level': level,
        'family': d.family if split else p.name, 'model': d.model if split else '', 'color': d.color if split else '',
        'location': d.location if d else '', 'cost': d.cost_minor if d else None,
    }


@api.get('/overview')
async def overview(day_start: datetime):
    """day_start is midnight where the owner is: only their browser knows their time zone."""
    if day_start.tzinfo:
        day_start = day_start.astimezone(timezone.utc).replace(tzinfo=None)
    total = func.sum(cast(BotOrder.unit_price_minor, BigInteger) * BotOrder.quantity)
    sales = select(BotOrder.currency, total).join(Order, Order.order_id == _bot_order_id()).group_by(
        BotOrder.currency).order_by(BotOrder.currency)
    low = select(func.count()).select_from(Product).outerjoin(
        ProductDetail, ProductDetail.product_id == Product.product_id).where(
        Product.active.is_(True), Product.stock < _reorder_level)
    async with db_session() as db:
        amounts = lambda rows: [{'amount': int(t), 'currency': c} for c, t in rows]  # noqa: E731
        return {
            'shop_name': get_settings().shop_name, 'currency': get_settings().currency,
            'counts': dict((await db.execute(select(Order.status, func.count()).group_by(Order.status))).all()),
            'low_stock': await db.scalar(low),
            'with_couriers': amounts((await db.execute(sales.where(Order.status == 'shipped'))).all()),
            'sales_today': amounts((await db.execute(sales.where(
                Order.status.not_in(FINAL_STATUSES), BotOrder.created_at >= day_start))).all()),
        }


@api.get('/orders')
async def orders(status: str = 'all', q: str = '', offset: int = 0):
    """status 'to_pick' is the warehouse worker's list: being prepared, nothing marked yet, oldest first."""
    placed = func.coalesce(BotOrder.created_at, Order.updated_at)
    query = select(Order, BotOrder, Product, ProductDetail, OrderPick.state, placed).outerjoin(
        BotOrder, Order.order_id == _bot_order_id()).outerjoin(
        Product, Product.product_id == BotOrder.product_id).outerjoin(
        ProductDetail, ProductDetail.product_id == Product.product_id).outerjoin(
        OrderPick, (OrderPick.order_id == Order.order_id) & (OrderPick.product_id == BotOrder.product_id))
    order_by = placed.desc(), Order.order_id.desc()
    if status == 'to_pick':
        query = query.where(Order.status == 'processing', BotOrder.id.is_not(None), OrderPick.state.is_(None))
        order_by = placed, Order.order_id
    elif status != 'all':
        query = query.where(Order.status == status)
    if q := q.strip():
        query = query.where(or_(*(c.icontains(q.lstrip('#+'), autoescape=True) for c in (
            Order.order_id, Order.customer_id, Order.item, BotOrder.recipient_name, BotOrder.delivery_address))))
    async with db_session() as db:
        rows = (await db.execute(query.order_by(*order_by).offset(max(offset, 0)).limit(PAGE_SIZE + 1))).all()
    return {'more': len(rows) > PAGE_SIZE, 'orders': [{
        'order_id': o.order_id, 'status': o.status, 'item': o.item, 'phone': o.customer_id,
        'placed_at': at.isoformat() + 'Z',
        'name': b.recipient_name if b else '', 'address': b.delivery_address if b else '',
        'total': b.unit_price_minor * b.quantity if b else None, 'currency': b.currency if b else None,
        # A list because the page can show several; the bot sells one product per order for now.
        'items': [{'quantity': b.quantity, 'name': b.product_name, 'unit_price': b.unit_price_minor, 'pick': pick,
                   'product': _product(p, d) if p else None}] if b else [],
    } for o, b, p, d, pick, at in rows[:PAGE_SIZE]]}


class OrderRef(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)  # in the body: shop order numbers may contain "/"


class StatusIn(OrderRef):
    status: Literal[OWNER_STATUSES]


@api.post('/orders/status')
async def set_order_status(body: StatusIn):
    bot_order_id = BotOrder.id_from(body.order_id)
    if body.status == 'shipped' and bot_order_id:
        async with db_session() as db:
            b, order = await db.get(BotOrder, bot_order_id), await db.get(Order, body.order_id)
            pick = await db.get(OrderPick, (body.order_id, b.product_id)) if b else None
        # A delivered order going back to the courier was picked long ago (or updated from Telegram).
        if b and order and order.status in ('pending', 'processing') and (pick is None or pick.state != 'picked'):
            raise HTTPException(status_code=409, detail='لمّ كل الأصناف الأول')
    result = await change_status(body.order_id, body.status)
    if result == 'missing':
        raise HTTPException(status_code=404, detail='الطلب مش موجود')
    if result != 'ok':
        raise HTTPException(status_code=409, detail={
            'cancelled': 'الطلب ده اتلغى خلاص', 'returned': 'الطلب ده رجع خلاص',
            'not_shipped': 'الطلب لسه ما خرجش مع المندوب، ألغيه بدل ما ترجّعه'}[result])
    return {'status': body.status}


class PickIn(OrderRef):
    product_id: str = Field(max_length=64)
    state: Literal['picked', 'missing'] | None  # None: not collected yet


async def _lock_order(db, order_id: str, statuses: tuple[str, ...]) -> BotOrder:
    """Hold the order in one of these statuses until the caller commits."""
    held = await db.execute(update(Order).where(Order.order_id == order_id, Order.status.in_(statuses))
                            .values(updated_at=utcnow()))
    b = await db.get(BotOrder, BotOrder.id_from(order_id) or 0)
    if held.rowcount == 0 or b is None:
        raise HTTPException(status_code=409, detail='حالة الطلب اتغيّرت، بص عليه تاني')
    return b


@api.post('/orders/pick')
async def pick_item(body: PickIn):
    async with db_session() as db:
        b = await _lock_order(db, body.order_id, ('processing',))
        if b.product_id != body.product_id:
            raise HTTPException(status_code=409, detail='الصنف في الطلب ده اتبدّل، بص عليه تاني')
        pick = await db.get(OrderPick, (body.order_id, body.product_id))
        if body.state:
            await db.merge(OrderPick(order_id=body.order_id, product_id=body.product_id, state=body.state))
        elif pick:
            await db.delete(pick)
        await db.commit()
    return {'state': body.state}


class SwapIn(OrderRef):
    product_id: str = Field(max_length=64)  # the missing item
    new_product_id: str = Field(max_length=64)


@api.post('/orders/swap')
async def swap_item(body: SwapIn):
    """Replace an item that was not on its shelf, once the customer agreed. Same price only: they confirmed the total."""
    async with db_session() as db:
        b = await _lock_order(db, body.order_id, ('processing',))
        pick = await db.get(OrderPick, (body.order_id, body.product_id))
        if b.product_id != body.product_id or pick is None or pick.state != 'missing':
            raise HTTPException(status_code=409, detail='الصنف ده مش متسجل إنه ناقص')
        taken = await db.execute(update(Product).where(
            Product.product_id == body.new_product_id, Product.product_id != body.product_id, Product.active.is_(True),
            Product.stock >= b.quantity, Product.price_minor == b.unit_price_minor)
            .values(stock=Product.stock - b.quantity))
        if taken.rowcount != 1:
            raise HTTPException(status_code=409, detail='الصنف البديل مش متاح بنفس السعر والكمية')
        # The missing item is not returned to stock: it was not there.
        new = await db.get(Product, body.new_product_id, populate_existing=True)
        b.product_id, b.product_name = new.product_id, new.name
        (await db.get(Order, body.order_id)).item = f'{b.quantity} x {new.name}'[:255]
        await db.delete(pick)
        await db.commit()
    return {'product_id': body.new_product_id}


ARABIC_DIGITS = str.maketrans('٠١٢٣٤٥٦٧٨٩', '0123456789')


class ProductEdit(BaseModel):
    product_id: str | None = Field(None, max_length=64)  # None creates a product
    family: str = Field(min_length=1, max_length=100)
    model: str = Field('', max_length=55)
    color: str = Field('', max_length=40)
    description: str = Field('', max_length=1000)
    price: Decimal = Field(ge=0, le=10_000_000, decimal_places=2)
    cost: Decimal | None = Field(None, ge=0, le=10_000_000, decimal_places=2)
    stock: int = Field(ge=0, le=1_000_000)
    stock_was: int = 0  # what the form showed when it was opened
    reorder_level: int = Field(DEFAULT_REORDER_LEVEL, ge=0, le=100_000)
    location: str = Field('', max_length=20)
    active: bool = True

    @field_validator('family', 'model', 'color', 'description')
    @classmethod
    def _trim(cls, v):
        return ' '.join(v.split())

    @field_validator('location')
    @classmethod
    def _location(cls, v):
        """"أ ١" and "ا1" are the same shelf."""
        v = re.sub(r'\s+', '', v).translate(ARABIC_DIGITS).upper().replace('ا', 'أ')
        if v and not re.fullmatch(r'[^\W\d_]{1,3}\d{1,3}', v):
            raise ValueError('location')
        return v


@api.get('/products')
async def products():
    async with db_session() as db:
        rows = (await db.execute(select(Product, ProductDetail).outerjoin(
            ProductDetail, ProductDetail.product_id == Product.product_id).order_by(Product.name))).all()
    return [_product(p, d) for p, d in rows]


@api.post('/products')
async def save_product(body: ProductEdit):
    if not body.family:
        raise HTTPException(status_code=422, detail='اكتب نوع المنتج')
    values = {'name': _name(body.family, body.model, body.color), 'description': body.description,
              'price_minor': int(body.price * 100), 'active': body.active}
    async with db_session() as db:
        if body.product_id is None:
            if await db.scalar(select(exists().where(Product.name == values['name']))):
                raise HTTPException(status_code=409, detail='فيه منتج بنفس النوع والموديل واللون')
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
                    raise HTTPException(status_code=404, detail='المنتج مش موجود')
                raise HTTPException(status_code=409, detail='فيه طلب جديد سحب من الكمية دي. اقفل وافتح المنتج تاني.')
        await db.merge(ProductDetail(
            product_id=product_id, family=body.family, model=body.model, color=body.color, location=body.location,
            reorder_level=body.reorder_level, cost_minor=None if body.cost is None else int(body.cost * 100)))
        await db.commit()
    return {'product_id': product_id}


class StockChange(BaseModel):
    product_id: str = Field(max_length=64)
    change: int = Field(ge=-100_000, le=100_000)


@api.post('/products/stock')
async def change_stock(body: StockChange):
    """Goods arrived (+) or were damaged or lost (-)."""
    async with db_session() as db:
        result = await db.execute(update(Product).where(
            Product.product_id == body.product_id, Product.stock + body.change >= 0,
            Product.stock + body.change <= 1_000_000).values(stock=Product.stock + body.change))
        product = await db.get(Product, body.product_id, populate_existing=True)
        if product is None:
            raise HTTPException(status_code=404, detail='المنتج مش موجود')
        if result.rowcount == 0:
            raise HTTPException(status_code=409, detail=f'مش هينفع، الموجود {product.stock} بس')
        await db.commit()
    return {'stock': product.stock}


router.include_router(api)
