"""Shopping tools exposed to the model: browse products and place cash-on-delivery orders.

Like cancelling, ordering has two steps. The server stores exactly what the customer was shown
and only places it after a later customer message, so the model cannot order on its own.
"""
from datetime import timedelta
from decimal import Decimal

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.alerts import queue_owner_alert
from app.config import get_settings
from app.db import BotOrder, Order, PendingOrder, Product, utcnow
from app.tools.orders import ToolContext, declare

CONFIRM_WINDOW = timedelta(minutes=30)
MAX_QUANTITY = 20
MAX_PRODUCTS = 100
UNKNOWN_PRODUCT = {'error': 'No such product. Call list_products and use a product_id from it.'}


def money(minor: int) -> str:
    return f'{Decimal(minor) / 100:,.2f} {get_settings().currency}'


def _clean(value) -> str:
    return ' '.join(str(value).split())


async def list_products(ctx: ToolContext) -> dict:
    rows = await ctx.db.scalars(
        select(Product).where(Product.active.is_(True)).order_by(Product.name).limit(MAX_PRODUCTS))
    products = [{'product_id': p.product_id, 'name': p.name, 'description': p.description,
                 'price': money(p.price_minor), 'in_stock': p.stock > 0} for p in rows]
    return {'products': products} if products else {'products': [], 'note': 'No products are available right now.'}


async def request_order(ctx: ToolContext, product_id: str, quantity: int, recipient_name: str,
                        delivery_address: str) -> dict:
    product = await ctx.db.get(Product, _clean(product_id), populate_existing=True)
    if product is None or not product.active:
        return UNKNOWN_PRODUCT
    quantity = int(quantity)
    if not 1 <= quantity <= MAX_QUANTITY:
        return {'error': f'Quantity must be between 1 and {MAX_QUANTITY}'}
    if product.stock < quantity:
        return {'error': f'Only {product.stock} in stock' if product.stock > 0 else 'Out of stock'}
    name, address = _clean(recipient_name), _clean(delivery_address)
    if not 2 <= len(name) <= 100:
        return {'error': "Ask the customer for the recipient's name"}
    if not 10 <= len(address) <= 500:
        return {'error': 'Ask the customer for the full delivery address (city, street, building)'}
    await ctx.db.merge(PendingOrder(
        customer_id=ctx.customer_id, product_id=product.product_id, quantity=quantity,
        unit_price_minor=product.price_minor, recipient_name=name, delivery_address=address,
        requested_turn=ctx.turn, requested_at=utcnow()))
    await ctx.db.commit()
    return {'product': product.name, 'quantity': quantity, 'unit_price': money(product.price_minor),
            'total': money(product.price_minor * quantity), 'payment': 'cash on delivery',
            'recipient_name': name, 'delivery_address': address,
            'next_step': 'The order is NOT placed yet. Show all these details and ask the customer to reply yes.'}


async def confirm_order(ctx: ToolContext) -> dict:
    db = ctx.db
    p = await db.get(PendingOrder, ctx.customer_id, populate_existing=True)
    if p is None:
        return {'error': 'Nothing is waiting for confirmation. It may already be placed: check list_my_orders.'}
    if ctx.turn <= p.requested_turn:
        # Enforced server-side: the confirmation must come in a later customer message.
        return {'error': 'The customer has not confirmed yet. Ask them to reply yes first.'}
    if utcnow() - p.requested_at > CONFIRM_WINDOW:
        return {'error': 'Confirmation expired. Call request_order again and show the details again.'}
    # Claim the pending order and take the stock in one transaction.
    claimed = await db.execute(delete(PendingOrder).where(
        PendingOrder.customer_id == ctx.customer_id, PendingOrder.requested_turn == p.requested_turn))
    if claimed.rowcount != 1:
        await db.commit()
        return {'error': 'This order was already confirmed: check list_my_orders.'}
    taken = await db.execute(update(Product).where(
        Product.product_id == p.product_id, Product.active.is_(True), Product.stock >= p.quantity,
        Product.price_minor == p.unit_price_minor).values(stock=Product.stock - p.quantity))
    if taken.rowcount != 1:
        # Nothing was taken; drop the outdated request. (No rollback: chat() still uses this session.)
        await db.commit()
        return {'error': 'NOT placed: the price or stock has just changed. Call list_products, then request_order again.'}
    product = await db.get(Product, p.product_id, populate_existing=True)
    record = BotOrder(customer_id=ctx.customer_id, product_id=p.product_id, product_name=product.name,
                      quantity=p.quantity, unit_price_minor=p.unit_price_minor, currency=get_settings().currency,
                      recipient_name=p.recipient_name, delivery_address=p.delivery_address)
    db.add(record)
    await db.flush()  # assigns the number
    item, total = f'{p.quantity} x {product.name}', money(p.unit_price_minor * p.quantity)
    db.add(Order(order_id=record.order_id, customer_id=ctx.customer_id, status='pending', item=item[:255]))
    queue_owner_alert(db, f'🛒 New order {record.order_id}\n{item}\nTotal: {total} (cash on delivery)\n'
                          f'Name: {p.recipient_name}\nPhone: +{ctx.customer_id}\nAddress: {p.delivery_address}\n\n'
                          f'When it ships, send: /status {record.order_id} shipped')
    await db.commit()
    ctx.receipts.append(f'✅ Order {record.order_id} is placed: {item}, {total}, cash on delivery.')
    return {'order_id': record.order_id, 'status': 'pending', 'item': item, 'total': total,
            'payment': 'cash on delivery'}


async def seed_demo_products(db: AsyncSession) -> None:
    """Sample products. Existing ones are left alone, so edits and hidden samples stay as they are."""
    for pid, name, description, price in (
            ('CASE-CLEAR', 'Clear phone case', 'Sample product. Transparent, slim', 15000),
            ('CASE-SILICONE', 'Silicone phone case', 'Sample product. Soft-touch, black', 20000),
            ('CASE-RUGGED', 'Rugged phone case', 'Sample product. Shock-resistant corners', 35000)):
        if await db.get(Product, pid) is None:
            db.add(Product(product_id=pid, name=name, description=description, price_minor=price, stock=10))
    await db.commit()


FUNCTIONS = {'list_products': list_products, 'request_order': request_order, 'confirm_order': confirm_order}
PUBLIC_FUNCTIONS = {'list_products'}  # usable before the customer has shared their phone number
DECLARATIONS = [
    declare('list_products', 'List everything the shop sells, with prices and availability.'),
    declare('request_order', 'Step 1 of ordering: check one product and prepare the order. Does not place it. '
                             'Call again if the customer changes any detail.',
            {'product_id': 'product_id from list_products', 'quantity': 'How many',
             'recipient_name': 'Name of the person receiving it, as given by the customer',
             'delivery_address': 'Full delivery address, as given by the customer'}, integers={'quantity'}),
    declare('confirm_order', 'Step 2 of ordering: place the prepared order. Only after the customer has replied yes '
                             'to the order details.'),
]
