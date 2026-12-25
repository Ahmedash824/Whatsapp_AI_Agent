import pytest

from app.routes import dashboard
from app.tools import orders, shop
from tests.test_shop import ADMIN, DETAILS, load, place, tool

PASSWORD = 'correct-horse-9'
H = {'X-Dashboard': '1'}
DAY = '2020-01-01T00:00:00Z'


@pytest.fixture(autouse=True)
def password(env, monkeypatch):
    monkeypatch.setenv('DASHBOARD_PASSWORD', PASSWORD)
    dashboard._failed_logins.clear()


def login(client):
    assert client.post('/dashboard/login', headers=H, json={'password': PASSWORD}).status_code == 200


def get(client, path, **params):
    r = client.get(f'/dashboard/api/{path}', headers=H, params=params)
    assert r.status_code == 200, r.text
    return r.json()


def post(client, path, **body):
    return client.post(f'/dashboard/api/{path}', headers=H, json=body)


def save(client, **body):
    return post(client, 'products', **{'family': 'x', 'price': '1', 'stock': 1, **body})


def pick(client, state, product_id='CASE'):
    return post(client, 'orders/pick', order_id='T1001', product_id=product_id, state=state).status_code


def start_order(client):
    load(client)
    place(client)  # T1001: 2 of the 5 cases
    login(client)
    assert set_status(client, 'processing') == 200


def product(client, product_id='CASE'):
    return next(p for p in get(client, 'products') if p['product_id'] == product_id)


def set_status(client, status, order_id='T1001'):
    return client.post('/dashboard/api/orders/status', headers=H, json={'order_id': order_id, 'status': status}).status_code


def test_disabled_without_password(client, monkeypatch):
    from app.config import get_settings
    monkeypatch.setenv('DASHBOARD_PASSWORD', '')
    get_settings.cache_clear()
    for path in ('', '/app.js', '/api/orders'):
        assert client.get(f'/dashboard{path}', headers=H).status_code == 404


def test_every_api_route_needs_login_and_header(client):
    routes = [('GET', 'overview?day_start=' + DAY), ('GET', 'orders'), ('GET', 'products'),
              ('POST', 'orders/status'), ('POST', 'orders/pick'), ('POST', 'orders/swap'),
              ('POST', 'products'), ('POST', 'products/stock')]
    assert len(routes) == len(dashboard.api.routes)
    for method, path in routes:
        assert client.request(method, f'/dashboard/api/{path}', headers=H, json={}).status_code == 401
    login(client)
    for method, path in routes:
        assert client.request(method, f'/dashboard/api/{path}', json={}).status_code == 403


@pytest.mark.parametrize('cookie', ['', 'x', '9999999999.', '9999999999.bad', '.', 'é.é'.encode().decode('latin-1')])
def test_forged_cookies_refused(client, cookie):
    r = client.get('/dashboard/api/orders', headers={**H, 'Cookie': f'dashboard_session={cookie}'.encode('latin-1')})
    assert r.status_code == 401


def test_expired_session_and_password_change(client, monkeypatch):
    from app.config import get_settings
    call_sign = dashboard._sign('1000')
    r = client.get('/dashboard/api/orders', headers={**H, 'Cookie': f'dashboard_session=1000.{call_sign}'})
    assert r.status_code == 401
    login(client)
    assert client.get('/dashboard/api/orders', headers=H).status_code == 200
    monkeypatch.setenv('DASHBOARD_PASSWORD', 'another-password')
    get_settings.cache_clear()
    assert client.get('/dashboard/api/orders', headers=H).status_code == 401


def test_login_cookie_flags_and_lockout(client):
    r = client.post('/dashboard/login', headers=H, json={'password': PASSWORD})
    flags = r.headers['set-cookie'].lower()
    assert 'httponly' in flags and 'samesite=strict' in flags and 'path=/dashboard' in flags
    client.post('/dashboard/logout', headers=H)
    assert client.get('/dashboard/api/orders', headers=H).status_code == 401
    codes = [client.post('/dashboard/login', headers=H, json={'password': 'nope'}).status_code for _ in range(11)]
    assert codes == [401] * 10 + [429]


def test_orders_list_filter_search_and_overview(client):
    load(client)
    place(client)
    client.post('/admin/orders', headers=ADMIN, json=[
        {'order_id': 'A/1', 'customer_id': '2099', 'status': 'On hold', 'item': 'Lamp 100%'}])
    login(client)
    ids = lambda **p: {o['order_id'] for o in get(client, 'orders', **p)['orders']}  # noqa: E731
    assert ids() == {'T1001', 'A/1', '152', '153', '154'}
    assert ids(status='processing') == {'153'} and ids(status='to_pick') == set()
    assert ids(q='mona') == ids(q='nile') == ids(q='#t1001') == {'T1001'}
    assert ids(q='+2099') == ids(q='100%') == {'A/1'} and ids(q='%%') == set()
    [order] = get(client, 'orders', q='T1001')['orders']
    assert (order['total'], order['currency'], order['address']) == (30100, 'EGP', DETAILS['delivery_address'])
    [item] = order['items']
    assert (item['quantity'], item['name'], item['pick'], item['product']['stock']) == (2, 'Clear case', None, 3)
    assert get(client, 'orders', q='A/1')['orders'][0]['items'] == []
    o = get(client, 'overview', day_start=DAY)
    assert o['counts'] == {'pending': 1, 'processing': 1, 'shipped': 1, 'delivered': 1, 'on hold': 1}
    assert o['low_stock'] == 1 and o['with_couriers'] == [] and o['sales_today'] == [{'amount': 30100, 'currency': 'EGP'}]
    assert get(client, 'overview', day_start='2999-01-01T00:00:00+02:00')['sales_today'] == []
    assert set_status(client, 'shipped', 'A/1') == 200


def test_order_is_picked_shipped_and_paid(client):
    load(client)
    place(client)
    login(client)
    assert pick(client, 'picked') == 409  # preparing has not started
    assert set_status(client, 'shipped') == 409 and set_status(client, 'processing') == 200
    assert [o['order_id'] for o in get(client, 'orders', status='to_pick')['orders']] == ['T1001']
    assert set_status(client, 'shipped') == 409 and pick(client, 'picked', 'OTHER') == 409
    assert pick(client, 'picked') == 200 and get(client, 'orders', status='to_pick')['orders'] == []
    assert pick(client, None) == 200 and set_status(client, 'shipped') == 409
    assert pick(client, 'picked') == 200 and set_status(client, 'shipped') == 200
    assert get(client, 'overview', day_start=DAY)['with_couriers'] == [{'amount': 30100, 'currency': 'EGP'}]
    assert pick(client, 'missing') == 409
    assert set_status(client, 'delivered') == 200
    o = get(client, 'overview', day_start=DAY)
    assert o['with_couriers'] == [] and o['sales_today'][0]['amount'] == 30100


def test_cancel_and_return_restock_once(client):
    start_order(client)
    assert set_status(client, 'lost') == 422 and set_status(client, 'returned') == 409
    pick(client, 'picked')
    assert set_status(client, 'shipped') == 200 and set_status(client, 'returned') == 200
    assert set_status(client, 'cancelled') == 409 and set_status(client, 'returned') == 409
    assert set_status(client, 'shipped', 'T9999') == 404
    assert product(client)['stock'] == 5
    assert get(client, 'overview', day_start=DAY)['sales_today'] == []
    tool(client, shop.request_order, 3, **DETAILS)
    tool(client, shop.confirm_order, 4)
    assert product(client)['stock'] == 3
    assert set_status(client, 'cancelled', 'T1002') == 200 and product(client)['stock'] == 5
    r = tool(client, orders.request_order_cancellation, 5, order_id='T1001')
    assert 'returned' in r['error']


def test_missing_item_is_not_put_back_in_stock(client):
    start_order(client)
    assert pick(client, 'missing') == 200 and set_status(client, 'shipped') == 409
    assert set_status(client, 'cancelled') == 200 and product(client)['stock'] == 3


def test_swap_missing_item(client):
    start_order(client)
    same = save(client, family='Case', color='pink', price='150.50', stock=4).json()['product_id']
    dearer = save(client, family='Case', color='blue', price='151', stock=4).json()['product_id']
    scarce = save(client, family='Case', color='red', price='150.50', stock=1).json()['product_id']
    swap = lambda new: post(client, 'orders/swap', order_id='T1001', product_id='CASE', new_product_id=new).status_code  # noqa: E731
    assert swap(same) == 409  # not missing
    pick(client, 'missing')
    assert swap(dearer) == swap(scarce) == swap('CASE') == swap('NOPE') == 409
    assert swap(same) == 200 and swap(same) == 409
    [o] = get(client, 'orders', q='T1001')['orders']
    assert o['item'] == '2 x Case, pink' and o['total'] == 30100
    assert (o['items'][0]['product']['product_id'], o['items'][0]['pick']) == (same, None)
    assert product(client, same)['stock'] == 2 and product(client)['stock'] == 3
    assert pick(client, 'picked', same) == 200 and set_status(client, 'shipped') == 200
    assert set_status(client, 'returned') == 200 and product(client, same)['stock'] == 4


def test_pages_of_orders(client):
    client.post('/admin/orders', headers=ADMIN, json=[
        {'order_id': f'A{i}', 'customer_id': '1', 'status': 'done'} for i in range(60)])
    login(client)
    first, second = get(client, 'orders', status='done'), get(client, 'orders', status='done', offset=50)
    assert first['more'] and not second['more']
    assert len({o['order_id'] for o in first['orders'] + second['orders']}) == 60


def test_product_add_edit_and_bot_sees_it(client):
    login(client)
    form = dict(family=' جراب  سيليكون ', model='آيفون ١٥', color='وردي', price='99.90', cost='60', location='ا ٢', reorder_level=6)
    pid = save(client, **form, stock=2).json()['product_id']
    p = product(client, pid)
    assert p['name'] == 'جراب سيليكون آيفون ١٥، وردي' == tool(client, shop.list_products, 1)['products'][0]['name']
    assert (p['family'], p['model'], p['color'], p['location'], p['cost'], p['low']) == (
        'جراب سيليكون', 'آيفون ١٥', 'وردي', 'أ2', 6000, True)
    assert save(client, **form, stock=2).status_code == 409  # same name twice
    assert save(client, product_id=pid, family='Case', price='120', stock=10, stock_was=2, active=False).status_code == 200
    p = product(client, pid)
    assert (p['name'], p['price'], p['stock'], p['active'], p['low'], p['cost']) == ('Case', 12000, 10, False, False, None)
    assert tool(client, shop.list_products, 1)['products'] == []
    assert save(client, product_id='NOPE').status_code == 404
    for bad in ({'family': ' '}, {'price': '-1'}, {'price': '1.005'}, {'stock': -1}, {'location': 'هنا'}, {'location': '<b>1'}):
        assert save(client, **bad).status_code == 422


def test_product_renamed_through_admin_api_shows_new_name(client):
    load(client)
    login(client)
    assert product(client)['family'] == 'Clear case'  # no details yet
    assert save(client, product_id='CASE', family='Case', color='clear', price='1', stock=5, stock_was=5, location='B3').status_code == 200
    load(client)
    p = product(client)
    assert (p['name'], p['family'], p['color'], p['location']) == ('Clear case', 'Clear case', '', 'B3')


def test_stock_arrives_and_gets_damaged(client):
    load(client)
    login(client)
    change = lambda n, pid='CASE': post(client, 'products/stock', product_id=pid, change=n)  # noqa: E731
    assert change(7).json() == {'stock': 12} and change(-12).json() == {'stock': 0}
    assert change(-1).status_code == 409 and change(1, 'NOPE').status_code == 404
    assert product(client)['stock'] == 0


def test_editing_keeps_stock_taken_by_a_new_order(client):
    load(client)  # the form opens showing 5
    login(client)
    place(client)  # an order takes 2
    assert save(client, product_id='CASE', family='Case', price='150.50', stock=15, stock_was=5).status_code == 200
    assert get(client, 'products')[0]['stock'] == 13
    assert save(client, product_id='CASE', family='Case', price='150.50', stock=0, stock_was=15).status_code == 409
    assert get(client, 'products')[0]['stock'] == 13


def test_page_has_security_headers(client):
    r = client.get('/dashboard')
    assert r.status_code == 200 and "default-src 'self'" in r.headers['content-security-policy']
    assert '<script>' not in r.text and 'style=' not in r.text


def test_page_files_are_served(client):
    for path in ('app.js', 'icons.js', 'app.css', 'font.woff2'):
        assert client.get(f'/dashboard/{path}').status_code == 200
