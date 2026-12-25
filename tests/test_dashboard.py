import pytest

from app.routes import dashboard
from app.tools import shop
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


def save(client, **body):
    return client.post('/dashboard/api/products', headers=H, json=body)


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
              ('POST', 'orders/status'), ('POST', 'products')]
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
    assert ids(status='open') == {'T1001', '153'}
    assert ids(q='mona') == ids(q='nile') == ids(q='#t1001') == {'T1001'}
    assert ids(q='+2099') == ids(q='100%') == {'A/1'} and ids(q='%%') == set()
    [order] = get(client, 'orders', q='T1001')['orders']
    assert order['total'] == '301.00 EGP' and order['address'] == DETAILS['delivery_address']
    o = get(client, 'overview', day_start=DAY)
    assert (o['orders_today'], o['to_ship'], o['low_stock'], o['sales_today']) == (1, 2, 1, '301.00 EGP')
    assert get(client, 'overview', day_start='2999-01-01T00:00:00+02:00')['sales_today'] == '0.00 EGP'
    assert set_status(client, 'shipped', 'A/1') == 200


def test_status_change_and_cancel_restocks(client):
    load(client)
    place(client)
    login(client)
    assert set_status(client, 'shipped') == 200 and set_status(client, 'lost') == 422
    assert set_status(client, 'cancelled') == 200 and set_status(client, 'shipped') == 409
    assert set_status(client, 'shipped', 'T9999') == 404
    assert get(client, 'products')[0]['stock'] == 5
    assert get(client, 'overview', day_start=DAY)['sales_all'] == '0.00 EGP'


def test_pages_of_orders(client):
    client.post('/admin/orders', headers=ADMIN, json=[
        {'order_id': f'A{i}', 'customer_id': '1', 'status': 'done'} for i in range(60)])
    login(client)
    first, second = get(client, 'orders', status='done'), get(client, 'orders', status='done', offset=50)
    assert first['more'] and not second['more']
    assert len({o['order_id'] for o in first['orders'] + second['orders']}) == 60


def test_product_add_edit_and_bot_sees_it(client):
    login(client)
    pid = save(client, name=' جراب أسود ', price='99.90', stock=2).json()['product_id']
    assert tool(client, shop.list_products, 1)['products'][0]['name'] == 'جراب أسود'
    assert save(client, product_id=pid, name='Case', price='120', stock=10, stock_was=2, active=False).status_code == 200
    [p] = get(client, 'products')
    assert (p['name'], p['price'], p['stock'], p['active']) == ('Case', '120.00', 10, False)
    assert tool(client, shop.list_products, 1)['products'] == []
    assert save(client, product_id='NOPE', name='x', price='1', stock=1).status_code == 404
    for bad in ({'name': ' '}, {'price': '-1'}, {'price': '1.005'}, {'stock': -1}):
        assert save(client, **{'name': 'x', 'price': '1', 'stock': 1, **bad}).status_code == 422


def test_editing_keeps_stock_taken_by_a_new_order(client):
    load(client)  # the form opens showing 5
    login(client)
    place(client)  # an order takes 2
    assert save(client, product_id='CASE', name='Case', price='150.50', stock=15, stock_was=5).status_code == 200
    assert get(client, 'products')[0]['stock'] == 13
    assert save(client, product_id='CASE', name='Case', price='150.50', stock=0, stock_was=15).status_code == 409
    assert get(client, 'products')[0]['stock'] == 13


def test_page_has_security_headers(client):
    r = client.get('/dashboard')
    assert r.status_code == 200 and "default-src 'self'" in r.headers['content-security-policy']
    assert '<script>' not in r.text and 'style=' not in r.text
