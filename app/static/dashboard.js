'use strict';
const $ = id => document.getElementById(id);
const FILTERS = [['open', 'To ship'], ['shipped', 'Shipped'], ['delivered', 'Delivered'], ['cancelled', 'Cancelled'], ['all', 'All']];
const STATUSES = ['processing', 'shipped', 'delivered', 'cancelled'];
const LABELS = {pending: 'New', processing: 'Preparing', shipped: 'Shipped', delivered: 'Delivered', cancelled: 'Cancelled'};
const NEXT = {pending: ['processing', 'Start preparing'], processing: ['shipped', 'Mark shipped'], shipped: ['delivered', 'Mark delivered']};
let tab = 'orders', filter = 'open', orders = [], editing = null, request = 0;

// Customer text is only ever added as text, never as HTML.
function el(tag, props = {}, ...children) {
  const {data, ...rest} = props;
  const node = Object.assign(document.createElement(tag), rest);
  Object.assign(node.dataset, data);
  node.append(...children.filter(c => c !== null));
  return node;
}

async function api(path, body) {
  let res;
  try {
    res = await fetch('/dashboard/' + path, {
      method: body ? 'POST' : 'GET', headers: {'X-Dashboard': '1', 'Content-Type': 'application/json'},
      body: body && JSON.stringify(body)});
  } catch { throw new Error("Can't reach the bot. Check that it is running."); }
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && path !== 'login') showLogin();
  if (!res.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Check the values and try again.');
  return data;
}

let toastTimer;
function toast(text) {
  $('toast').textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').textContent = ''; }, 5000);
}
const guard = fn => async (...args) => { try { await fn(...args); } catch (e) { toast(e.message); } };

function showLogin() {
  document.querySelectorAll('dialog[open]').forEach(d => d.close());
  $('app').hidden = true;
  $('login').hidden = false;
  $('order-list').replaceChildren();
  $('password').focus();
}

async function loadOverview() {
  const day = new Date();
  day.setHours(0, 0, 0, 0);
  const o = await api('api/overview?day_start=' + encodeURIComponent(day.toISOString()));
  $('currency').textContent = o.currency;
  const tile = (label, value, note) => el('div', {className: 'tile'}, el('span', {}, label), el('strong', {}, String(value)), el('small', {}, note));
  $('tiles').replaceChildren(
    tile('Waiting to ship', o.to_ship, 'New and preparing'),
    tile('Orders today', o.orders_today, 'Placed through the bot'),
    tile('Sales today', o.sales_today, `All time: ${o.sales_all}`),
    tile('Low stock', o.low_stock, `Products with ${o.low_stock_limit} or fewer left`));
}

async function loadOrders(append = false) {
  const mine = ++request;
  const query = new URLSearchParams({status: filter, q: $('search').value, offset: append ? orders.length : 0});
  const data = await api('api/orders?' + query);
  if (mine !== request) return;  // a newer search or filter has replaced this one
  orders = append ? orders.concat(data.orders) : data.orders;
  $('more').hidden = !data.more;
  renderOrders();
}

function renderOrders() {
  if (!orders.length) {
    const text = $('search').value ? 'No orders match your search.'
      : filter === 'open' ? 'Nothing is waiting to ship.' : 'No orders here yet.';
    $('order-list').replaceChildren(el('div', {className: 'empty'}, text));
    return;
  }
  $('order-list').replaceChildren(table(['Order', 'Customer', 'Item', 'Total', 'Status', ''], orders.map(o => {
    const placed = new Date(o.placed_at).toLocaleString([], {dateStyle: 'medium', timeStyle: 'short'});
    return el('tr', {},
      el('td', {className: 'nowrap'}, el('b', {}, o.order_id), el('small', {}, placed)),
      el('td', {}, el('span', {dir: 'auto'}, o.name || 'No name'), el('small', {dir: 'ltr'}, /^\d+$/.test(o.phone) ? '+' + o.phone : o.phone),
        o.address ? el('small', {dir: 'auto'}, o.address) : null),
      el('td', {dir: 'auto'}, o.item),
      el('td', {className: 'num'}, o.total),
      el('td', {}, el('span', {className: `status s-${LABELS[o.status] ? o.status : 'other'}`}, LABELS[o.status] || o.status)),
      el('td', {}, o.status === 'cancelled' ? '' : orderActions(o)));
  })));
}

function orderActions(o) {
  const box = el('div', {className: 'row-actions'});
  const next = NEXT[o.status];
  if (next) box.append(el('button', {onclick: () => setStatus(o, next[0])}, next[1]));
  const select = el('select', {onchange: () => { const s = select.value; select.value = ''; setStatus(o, s); }},
    el('option', {value: ''}, 'Change…'),
    ...STATUSES.filter(s => s !== o.status).map(s => el('option', {value: s}, LABELS[s])));
  select.setAttribute('aria-label', `Change status of order ${o.order_id}`);
  box.append(select);
  return box;
}

const setStatus = guard(async (o, status) => {
  if (status === 'cancelled' && !await confirmCancel(o)) return;
  try {
    await api('api/orders/status', {order_id: o.order_id, status});
    toast(`Order ${o.order_id}: ${LABELS[status]}`);
  } finally { await refresh(); }
});

function confirmCancel(o) {
  const dialog = $('cancel-dialog');
  $('cancel-title').textContent = `Cancel order ${o.order_id}?`;
  dialog.returnValue = '';
  dialog.showModal();
  return new Promise(done => dialog.addEventListener('close', () => done(dialog.returnValue === 'yes'), {once: true}));
}

async function loadProducts() {
  const products = await api('api/products');
  if (!products.length) {
    $('product-list').replaceChildren(el('div', {className: 'empty'}, 'No products yet. Add your first one and the bot can start selling it.'));
    return;
  }
  $('product-list').replaceChildren(table(['Product', 'Price', 'In stock', 'Status', ''], products.map(p => {
    const [cls, label] = !p.active ? ['', 'Hidden'] : p.stock === 0 ? ['s-cancelled', 'Sold out'] : p.low ? ['low', 'Low stock'] : ['on', 'On sale'];
    return el('tr', {className: p.active ? '' : 'muted'},
      el('td', {}, el('b', {dir: 'auto'}, p.name), el('small', {dir: 'auto'}, p.description)),
      el('td', {className: 'num'}, p.price_text),
      el('td', {className: 'num'}, String(p.stock)),
      el('td', {}, el('span', {className: `status ${cls}`}, label)),
      el('td', {}, el('div', {className: 'row-actions'}, el('button', {onclick: () => openProduct(p), ariaLabel: `Edit ${p.name}`}, 'Edit'))));
  }), [1, 2]));
}

function table(heads, rows, numeric = [3]) {
  return el('table', {}, el('thead', {}, el('tr', {}, ...heads.map((h, i) => el('th', {className: numeric.includes(i) ? 'num' : '', scope: 'col'}, h)))),
    el('tbody', {}, ...rows));
}

function openProduct(p) {
  editing = p;
  const f = $('product-form').elements;
  $('product-title').textContent = p ? 'Edit product' : 'Add product';
  f.name.value = p ? p.name : '';
  f.description.value = p ? p.description : '';
  f.price.value = p ? p.price : '';
  f.stock.value = p ? p.stock : '';
  f.active.checked = p ? p.active : true;
  $('product-form').querySelector('.error').textContent = '';
  $('product-dialog').showModal();
}

$('product-form').addEventListener('submit', async event => {
  event.preventDefault();
  const form = event.target, f = form.elements, save = form.querySelector('.primary');
  save.disabled = true;
  try {
    await api('api/products', {
      product_id: editing ? editing.product_id : null, stock_was: editing ? editing.stock : 0,
      name: f.name.value, description: f.description.value, price: f.price.value,
      stock: Number(f.stock.value), active: f.active.checked});
    $('product-dialog').close();
    toast('Product saved');
    await guard(refresh)();
  } catch (e) {
    form.querySelector('.error').textContent = e.message;
  } finally { save.disabled = false; }
});
$('product-form').querySelector('.close').onclick = () => $('product-dialog').close();
$('add').onclick = () => openProduct(null);

async function refresh() {
  await Promise.all([loadOverview(), tab === 'orders' ? loadOrders() : loadProducts()]);
}

function showTab(name) {
  tab = name;
  for (const b of document.querySelectorAll('[data-tab]')) b.toggleAttribute('aria-current', b.dataset.tab === name);
  $('orders').hidden = name !== 'orders';
  $('products').hidden = name !== 'products';
}
for (const b of document.querySelectorAll('[data-tab]')) b.onclick = guard(async () => { showTab(b.dataset.tab); await refresh(); });

for (const [value, label] of FILTERS) {
  const button = el('button', {ariaPressed: String(value === filter), onclick: guard(async () => {
    filter = value;
    for (const b of $('filters').children) b.ariaPressed = String(b === button);
    await loadOrders();
  })}, label);
  $('filters').append(button);
}
let searchTimer;
$('search').oninput = () => { clearTimeout(searchTimer); searchTimer = setTimeout(guard(loadOrders.bind(null, false)), 250); };
$('more').onclick = guard(() => loadOrders(true));

async function start() {
  await refresh();
  $('login').hidden = true;
  $('app').hidden = false;
}
$('login').addEventListener('submit', async event => {
  event.preventDefault();
  $('login-error').textContent = '';
  try {
    await api('login', {password: $('password').value});
    $('password').value = '';
    await start();
  } catch (e) { $('login-error').textContent = e.message; }
});
$('logout').onclick = guard(async () => { await api('logout', {}); showLogin(); });

// Pick up new orders, unless that would disturb what the owner is doing.
setInterval(() => {
  const busy = document.hidden || $('app').hidden || document.querySelector('dialog[open]')
    || document.activeElement?.tagName === 'SELECT' || orders.length > 50;
  if (!busy) refresh().catch(() => {});
}, 15000);

showTab('orders');
start().catch(e => { if ($('login').hidden) { showLogin(); $('login-error').textContent = e.message; } });
