'use strict';
const $ = id => document.getElementById(id);
const VIEWS = ['orders', 'stock', 'places', 'shortages', 'worker'];
const LABELS = {pending: 'جديد', processing: 'بيتجهز', shipped: 'مع المندوب', delivered: 'اتسلّم', returned: 'مرتجع', cancelled: 'ملغي'};
const STEPS = ['pending', 'processing', 'shipped', 'delivered'];
let view = 'orders', target = '', overview = {counts: {}}, products = [];
let filter = 'all', orders = [], more = false, selected = null, showSwaps = false, request = 0;
let family = null, mode = 'add', step = 1, editing = null;
const wanted = new Map();  // product_id -> quantity to order, once the owner changes the suggestion
let queue = [], finished = null;

// ---- Small helpers. Customer text is only ever added as text, never as HTML.
function el(tag, props = {}, ...children) {
  const {data, attrs, ...rest} = props;
  const node = Object.assign(document.createElement(tag), rest);
  Object.assign(node.dataset, data);
  for (const [k, v] of Object.entries(attrs || {})) if (v !== null) node.setAttribute(k, v);
  node.append(...children.flat().filter(c => c !== null && c !== undefined));
  return node;
}
const bdi = text => el('bdi', {}, text);
const digits = text => String(text).replace(/\d/g, d => '٠١٢٣٤٥٦٧٨٩'[d]);
const num = n => new Intl.NumberFormat('ar-EG', {useGrouping: true}).format(n);
const unit = currency => currency === 'EGP' ? 'ج.م' : currency;
const money = (minor, currency = overview.currency) => new Intl.NumberFormat('ar-EG', {
  minimumFractionDigits: minor % 100 ? 2 : 0}).format(minor / 100) + ' ' + unit(currency);
const sums = list => list.map(s => money(s.amount, s.currency)).join(' + ') || money(0);
/** Arabic counting: one, two, 3-10 and 11+ each take their own form. */
const count = (n, one, two, few, many) => n === 1 ? one : n === 2 ? two : `${num(n)} ${n % 100 >= 3 && n % 100 <= 10 ? few : many}`;

function when(iso) {
  const at = new Date(iso), mins = Math.floor((Date.now() - at) / 60000);
  if (mins < 1) return 'دلوقتي';
  if (mins < 60) return 'من ' + count(mins, 'دقيقة', 'دقيقتين', 'دقايق', 'دقيقة');
  const day = new Date(), time = at.toLocaleTimeString('ar-EG', {hour: 'numeric', minute: '2-digit'});
  day.setHours(0, 0, 0, 0);
  if (at >= day) return 'النهارده ' + time;
  day.setDate(day.getDate() - 1);
  return at >= day ? 'امبارح ' + time : at.toLocaleDateString('ar-EG', {day: 'numeric', month: 'long'}) + ' ' + time;
}

async function api(path, body) {
  let res;
  try {
    res = await fetch('/dashboard/' + path, {
      method: body ? 'POST' : 'GET', headers: {'X-Dashboard': '1', 'Content-Type': 'application/json'},
      body: body && JSON.stringify(body)});
  } catch { throw new Error('مش عارف أوصل للبوت. اتأكد إنه شغال.'); }
  const data = await res.json().catch(() => ({}));
  if (res.status === 401 && path !== 'login') showLogin();
  if (!res.ok) {
    const wrongPlace = Array.isArray(data.detail) && data.detail.some(d => d.loc?.includes('location'));
    throw new Error(typeof data.detail === 'string' ? data.detail
      : wrongPlace ? 'اكتب المكان حرف ورقم، زي أ١' : 'فيه حاجة غلط في البيانات، راجعها وجرّب تاني.');
  }
  return data;
}

let toastTimer;
function toast(text) {
  $('toast').textContent = text;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { $('toast').textContent = ''; }, 5000);
}
const guard = fn => async (...args) => { try { await fn(...args); } catch (e) { toast(e.message); } };

// One order action at a time, with a short pause: a double click must not also press the next step's button.
let busy = false;
const once = fn => guard(async (...args) => {
  if (busy) return;
  busy = true;
  try { await fn(...args); } finally { setTimeout(() => { busy = false; }, 500); }
});

function showLogin() {
  document.querySelectorAll('dialog[open]').forEach(d => d.close());
  $('app').hidden = true;
  $('login').hidden = false;
  for (const id of ['order-list', 'order', 'worker']) $(id).replaceChildren();
  orders = queue = [];
  selected = finished = null;
  $('password').focus();
}

function confirmAction(title, text, yes) {
  const dialog = $('confirm-dialog');
  $('confirm-title').textContent = title;
  $('confirm-text').textContent = text;
  $('confirm-yes').textContent = yes;
  dialog.returnValue = '';
  dialog.showModal();
  return new Promise(done => dialog.addEventListener('close', () => done(dialog.returnValue === 'yes'), {once: true}));
}

// ---- Loading
async function load() {
  const day = new Date();
  day.setHours(0, 0, 0, 0);
  const mine = ++request;
  const query = new URLSearchParams({status: filter, q: $('search').value});
  const [o, p, list, picks, focus] = await Promise.all([
    api('api/overview?day_start=' + encodeURIComponent(day.toISOString())), api('api/products'),
    view === 'orders' ? api('api/orders?' + query) : null,
    view === 'worker' ? api('api/orders?status=to_pick') : null,
    view === 'places' && target ? api('api/orders?' + new URLSearchParams({q: target})) : null]);
  if (mine !== request) return;  // a newer search, filter or page has replaced this one
  overview = o;
  products = p;
  if (list) {
    // Keep older pages the owner has opened, below the refreshed first one.
    const fresh = new Set(list.orders.map(x => x.order_id));
    const older = orders.length > 50 && list.more ? orders.slice(50).filter(x => !fresh.has(x.order_id)) : [];
    if (!older.length) more = list.more;
    orders = list.orders.concat(older);
    selected = orders.find(x => x.order_id === selected?.order_id) || selected || null;
  }
  if (picks) queue = picks.orders;
  if (focus) placesOrder = focus.orders.find(x => x.order_id === target) || null;
  render();
}
let placesOrder = null;

function render() {
  // Keep the keyboard where it was when the page redraws itself.
  const key = document.activeElement?.dataset?.key;
  $('shop-name').textContent = overview.shop_name || 'المحل';
  const open = (overview.counts.pending || 0) + (overview.counts.processing || 0);
  for (const [id, n] of [['orders-badge', open], ['shortages-badge', overview.low_stock]]) {
    $(id).textContent = num(n || 0);
    $(id).hidden = !n;
  }
  ({orders: renderOrders, stock: renderStock, places: renderPlaces, shortages: renderShortages, worker: renderWorker})[view]();
  if (key) [...document.querySelectorAll('[data-key]')].find(n => n.dataset.key === key)?.focus({preventScroll: true});
}

// ---- Orders
function renderOrders() {
  const fresh = overview.counts.pending || 0;
  $('orders-title').textContent = !fresh ? 'مفيش طلبات جديدة' : count(fresh, 'طلب جديد مستني التجهيز',
    'طلبين جداد مستنيين التجهيز', 'طلبات جديدة مستنية التجهيز', 'طلب جديد مستني التجهيز');
  $('money').replaceChildren(el('span', {}, 'مبيعات النهارده: ', el('b', {}, sums(overview.sales_today))),
    el('span', {}, 'فلوس مع المناديب: ', el('b', {}, sums(overview.with_couriers))));
  $('filters').replaceChildren(...['all', ...Object.keys(LABELS)].map(s => el('button', {
    ariaPressed: String(s === filter), data: {key: 'f-' + s}, onclick: guard(async () => {
      filter = s;
      orders = [];
      selected = null;
      await load();
    })}, s === 'all' ? 'الكل' : `${LABELS[s]} ${num(overview.counts[s] || 0)}`)));
  // Wide screens always show an order; phones only after it is tapped.
  const wide = matchMedia('(min-width: 801px)').matches;
  if (!selected && wide) selected = orders[0] || null;
  document.querySelector('#orders .split').classList.toggle('open', !!selected && !wide);
  $('more').hidden = !more;
  $('order-list').replaceChildren(...orders.length ? orders.map(orderRow)
    : [el('li', {className: 'empty'}, $('search').value ? 'مفيش طلب بالكلام ده.' : 'مفيش طلبات هنا.')]);
  $('order').hidden = !selected;
  if (selected) $('order').replaceChildren(...orderPanel(selected));
}

const missing = o => o.status === 'processing' && o.items.some(i => i.pick === 'missing');
const source = o => `${o.items.length ? 'تليجرام' : 'سيستم المحل'}، ${when(o.placed_at)}`;
const tag = status => el('span', {className: `tag t-${LABELS[status] ? status : 'other'}`}, LABELS[status] || bdi(status));

function orderRow(o) {
  return el('li', {}, el('button', {className: 'order-row', data: {key: 'o-' + o.order_id}, attrs: {'aria-current': o.order_id === selected?.order_id ? 'true' : null},
    onclick: () => { selected = o; showSwaps = false; render(); }},
  el('b', {}, bdi(o.order_id)),
  el('span', {className: 'who'}, el('span', {}, bdi(o.name || o.item || o.phone), o.address ? '، ' : '', bdi(o.address)), el('small', {}, source(o))),
  missing(o) ? el('span', {className: 'tag t-missing'}, 'ناقص صنف') : el('i'),
  tag(o.status), el('span', {className: 'amount'}, o.total === null ? '' : money(o.total, o.currency))));
}

function orderPanel(o) {
  const at = STEPS.indexOf(o.status), picking = o.status === 'processing';
  const placed = o.items.some(i => i.product?.location);
  const out = [
    el('button', {className: 'outline back', onclick: () => { selected = null; render(); }}, 'رجوع للطلبات'),
    el('div', {className: 'panel-head'},
      el('div', {}, el('h2', {}, 'طلب ', bdi(o.order_id)), el('p', {}, bdi(o.name || 'من غير اسم')), el('small', {}, source(o))),
      placed ? el('a', {className: 'button outline', href: '#places/' + encodeURIComponent(o.order_id)}, 'أماكنه في المخزن') : null),
    el('p', {className: 'contact'}, el('a', {href: /^\d{6,}$/.test(o.phone) ? 'tel:+' + o.phone : null, dir: 'ltr'}, /^\d{6,}$/.test(o.phone) ? '+' + o.phone : o.phone),
      o.address ? el('span', {}, el('br'), bdi(o.address)) : null),
    at < 0 ? el('p', {className: 'steps'}, tag(o.status)) : el('ol', {className: 'steps', attrs: {role: 'list'}}, ...STEPS.map((s, i) => el('li', {
      className: (i <= at ? 'done' : '') + (i === at ? ' now' : ''), attrs: {'aria-current': i === at ? 'step' : null}}, LABELS[s]))),
    el('ul', {className: 'items'}, ...o.items.length ? o.items.map(i => itemRow(o, i, picking)) : [el('li', {}, el('span', {className: 'what'}, bdi(o.item || 'من غير تفاصيل')))]),
  ];
  if (o.total !== null) out.push(
    el('div', {className: 'sum fee'}, 'الشحن', el('span', {}, 'مش محسوب في المبلغ')),
    el('div', {className: 'sum'}, el('span', {}, 'المطلوب عند الاستلام'), el('strong', {}, money(o.total, o.currency))));
  out.push(...orderActions(o));
  return out;
}

function itemRow(o, i, picking) {
  const p = i.product, name = p?.name === i.name ? p : null;
  const note = picking && i.pick === 'missing' ? el('small', {className: 'red'}, 'مش موجود في مكانه', p?.location ? ` ${digits(p.location)}` : '')
    : el('small', {}, !p ? 'المنتج مش في المخزن' : `${p.location ? `مكانه ${digits(p.location)}` : 'مالوش مكان متسجل'}، فاضل بعده ${num(p.stock)}`);
  const picked = i.pick === 'picked';
  return el('li', {}, icon(i.name, name?.color),
    el('span', {className: 'what'}, `${num(i.quantity)} × `, bdi(i.name), note),
    picking && p ? el('button', {className: picked ? 'solid' : 'outline', ariaPressed: String(picked), data: {key: 'pick'},
      onclick: once(() => pick(o, i, picked ? null : 'picked'))}, picked ? 'اتلم' : 'لمّيته') : null);
}

function orderActions(o) {
  const main = (text, run, disabled = false) => el('button', {className: 'primary main-action', data: {key: 'main'}, disabled, onclick: run}, text);
  const go = (text, status) => main(text, once(() => setStatus(o, status)));
  const other = (text, run) => el('button', {className: 'quiet', onclick: once(run)}, text);
  const cancel = other('إلغاء الطلب', () => setStatus(o, 'cancelled')), giveBack = other('الطلب رجع', () => setStatus(o, 'returned'));
  const box = (...buttons) => el('div', {className: 'others'}, ...buttons);
  if (o.status === 'pending') return [go('ابدأ التجهيز', 'processing'), box(cancel)];
  if (o.status === 'shipped') return [go('اتسلّم والفلوس وصلت', 'delivered'), box(giveBack, other('رجّعه للتجهيز', () => setStatus(o, 'processing')))];
  if (o.status === 'delivered') return [box(giveBack, other('لسه مع المندوب', () => setStatus(o, 'shipped')))];
  if (o.status === 'processing') {
    const lost = o.items.find(i => i.pick === 'missing');
    if (lost) return [el('p', {className: 'note'}, 'كلّم العميل واعرض عليه لون تاني، أو دوس «لمّيته» لما تلاقي الصنف.'),
      showSwaps ? swaps(o, lost) : main('شوف الألوان المتاحة', () => { showSwaps = true; render(); }), box(cancel)];
    const waiting = o.items.find(i => i.pick !== 'picked');
    return [waiting ? main('لمّ كل الأصناف الأول', null, true) : go('سلّمه للمندوب', 'shipped'),
      box(waiting?.product ? other('الصنف مش موجود في مكانه', () => pick(o, waiting, 'missing')) : null, cancel)];
  }
  return [];
}

function swaps(o, item) {
  const fits = products.filter(p => p.active && p.product_id !== item.product.product_id && p.family === item.product.family && p.model === item.product.model
    && p.price === item.unit_price && p.stock >= item.quantity);
  if (!fits.length) return el('p', {className: 'hint'}, 'مفيش لون تاني من نفس الموديل بنفس السعر والكمية.');
  return el('ul', {className: 'swaps'}, ...fits.map(p => el('li', {}, icon(p.name, p.color),
    el('span', {className: 'what'}, bdi(p.name), el('br'), el('small', {}, `موجود ${num(p.stock)}`)),
    el('button', {className: 'outline', onclick: once(async () => {
      if (!await confirmAction('تبدّل الصنف؟', `الطلب هيبقى فيه ${p.name}. اتأكد إن العميل موافق.`, 'بدّله')) return;
      await change(() => api('api/orders/swap', {order_id: o.order_id, product_id: item.product.product_id, new_product_id: p.product_id}));
      showSwaps = false;
      toast('الصنف اتبدّل، لمّه من مكانه');
    })}, 'بدّله'))));
}

/** Run a change, then reload whether or not it worked, so the page shows the truth. */
async function change(run) {
  try { return await run(); } finally { await reload(); }
}
async function reload() {
  // The open order may have just left the current filter: fetch it by its number so it stays on screen.
  if (view === 'orders' && selected) {
    const id = selected.order_id;
    const {orders: found} = await api('api/orders?' + new URLSearchParams({q: id}));
    if (selected?.order_id === id) selected = found.find(x => x.order_id === id) || null;
  }
  await load();
}

async function pick(o, item, state) {
  await change(() => api('api/orders/pick', {order_id: o.order_id, product_id: item.product.product_id, state}));
}

async function setStatus(o, status) {
  const lost = missing(o) ? 'الصنف الناقص مش هيترجّع للمخزن.' : 'الأصناف هترجع لكمية المخزن.';
  const tail = ' العميل مش هيوصله إشعار، ومش هينفع ترجع في القرار ده.';
  if (status === 'cancelled' && !await confirmAction(`تلغي طلب ${o.order_id}؟`, lost + tail, 'ألغي الطلب')) return;
  if (status === 'returned' && !await confirmAction(`طلب ${o.order_id} رجع؟`, lost + tail, 'أيوه، رجع')) return;
  await change(() => api('api/orders/status', {order_id: o.order_id, status}));
  toast(`طلب ${o.order_id}: ${LABELS[status]}`);
}

// ---- Inventory
function families() {
  const groups = new Map();
  for (const p of products) groups.set(p.family, [...(groups.get(p.family) || []), p]);
  return groups;
}
const total = list => list.reduce((n, p) => n + p.stock, 0);
const range = (list, show) => {
  const values = [...new Set(list)].sort((a, b) => a - b);
  return values.length === 1 ? show(values[0]) : `من ${show(values[0])} لـ ${show(values.at(-1))}`;
};

function renderStock() {
  const groups = families(), wide = matchMedia('(min-width: 801px)').matches;
  if (!groups.has(family)) family = null;
  if (family === null && wide) family = groups.keys().next().value ?? null;
  document.querySelector('#stock .split').classList.toggle('open', family !== null && !wide);
  $('families').replaceChildren(...groups.size ? [...groups].map(([name, list]) => {
    const low = list.filter(p => p.low).length;
    const note = low ? count(low, 'نوع واحد', 'نوعين', 'أنواع', 'نوع') + ' تحت حد الطلب' : list.some(p => p.active) ? 'الكميات تمام' : 'مخفي من العملاء';
    return el('li', {}, el('button', {className: 'family-row', data: {key: 'm-' + name}, attrs: {'aria-current': name === family ? 'true' : null},
      onclick: () => { family = name; render(); }},
    icon(name, list[0].color), el('span', {className: 'who'}, el('span', {}, bdi(name)), el('small', {className: low ? 'red' : ''}, note)),
    el('span', {className: 'amount'}, num(total(list)))));
  }) : [el('li', {className: 'empty'}, 'لسه مفيش منتجات. ضيف أول منتج والبوت هيبدأ يبيعه.')]);
  $('family').hidden = family === null;
  if (family !== null) $('family').replaceChildren(...familyPanel(family, groups.get(family)));
}

function familyPanel(name, list) {
  list = [...list].sort((a, b) => a.location.localeCompare(b.location, 'ar', {numeric: true}));
  const models = [...new Set(list.map(p => p.model))], colors = [...new Set(list.map(p => p.color))];
  const modeButton = (m, text) => el('button', {className: mode === m ? 'solid' : 'outline', ariaPressed: String(mode === m), data: {key: 'mode-' + m},
    onclick: () => { mode = m; render(); }}, text);
  const steps = el('input', {type: 'number', min: 1, max: 100000, value: step, oninput: () => {
    step = Math.max(1, Math.floor(steps.valueAsNumber) || 1);
    hint.textContent = hintText();
  }});
  const hintText = () => mode === 'edit' ? 'المس أي خانة تعدّل السعر والمكان وباقي البيانات.'
    : `المس أي خانة ${mode === 'add' ? 'تزوّد' : 'تشيل'} ${count(step, 'قطعة', 'قطعتين', 'قطع', 'قطعة')} ${mode === 'add' ? 'وصلت المخزن' : 'تالفة أو ناقصة'}.`;
  const hint = el('p', {className: 'hint'}, hintText());
  return [
    el('button', {className: 'outline back', onclick: () => { family = null; render(); }}, 'رجوع للمخزن'),
    el('div', {className: 'panel-head'},
      el('div', {}, el('h2', {}, bdi(name)), el('small', {}, `السعر ${range(list.map(p => p.price), v => money(v))}، حد الطلب ${range(list.map(p => p.reorder_level), num)} من كل نوع`)),
      el('div', {className: 'modes'}, mode === 'edit' ? null : el('label', {}, 'الكمية', steps),
        modeButton('add', 'وصل المخزن +'), modeButton('remove', 'تالف أو ناقص −'), modeButton('edit', 'تعديل'))),
    el('div', {className: 'matrix'}, el('table', {},
      el('thead', {}, el('tr', {}, el('th', {scope: 'col'}, 'الموديل'), ...colors.map(c => el('th', {scope: 'col'}, c ? dot(c) : null, bdi(c || (colors.length > 1 ? 'من غير لون' : 'الكمية')))))),
      el('tbody', {}, ...models.map(m => {
        const row = list.filter(p => p.model === m), places = [...new Set(row.map(p => p.location).filter(Boolean))];
        return el('tr', {}, el('th', {scope: 'row'}, bdi(m || 'كل الموديلات'), el('small', {}, places.length ? 'مكانه ' + places.map(digits).join('، ') : 'مالوش مكان متسجل')),
          ...colors.map(c => {
            const found = row.filter(p => p.color === c);
            return el('td', {}, ...found.length ? found.map(cell) : [el('button', {className: 'cell none', title: 'ضيف النوع ده', ariaLabel: `ضيف ${name} ${m} ${c}`,
              onclick: () => openProduct(null, {family: name, model: m, color: c, price: list[0].price, reorder_level: list[0].reorder_level, location: places[0] || ''})}, '+')]);
          }));
      })))), hint];
}
function dot(color) {
  const [fill, edge] = colorOf(color) || ['#fff', '#93a8a5'];
  const root = svg('svg', {viewBox: '0 0 20 20', class: 'dot', 'aria-hidden': 'true'});
  root.append(svg('circle', {cx: 10, cy: 10, r: 9, fill, stroke: edge, 'stroke-width': 1.5}));
  return root;
}
function cell(p) {
  const [cls, note] = !p.active ? ['hidden-product', 'مخفي'] : p.stock === 0 ? ['out', 'خلص'] : p.low ? ['low', 'قرب يخلص'] : ['', ''];
  return el('button', {className: 'cell ' + cls, ariaLabel: `${p.name}: ${p.stock}`, data: {key: 'p-' + p.product_id}, onclick: guard(async () => {
    if (mode === 'edit') return openProduct(p);
    const by = mode === 'add' ? step : -step;
    await change(() => api('api/products/stock', {product_id: p.product_id, change: by}));
    const now = products.find(x => x.product_id === p.product_id);
    toast(`${p.name}: ${by > 0 ? 'زاد' : 'نقص'} ${num(step)}، بقى ${num(now ? now.stock : 0)}`);
  })}, num(p.stock), note ? el('small', {}, note) : null);
}

function openProduct(p, preset = {}) {
  editing = p;
  const f = $('product-form').elements, from = p || preset, price = v => v === null || v === undefined ? '' : v / 100;
  $('product-title').textContent = p ? 'تعديل المنتج' : 'منتج جديد';
  for (const key of ['family', 'model', 'color', 'description']) f[key].value = from[key] || '';
  f.price.value = price(from.price);
  f.cost.value = price(from.cost);
  f.stock.value = p ? p.stock : '';
  f.reorder_level.value = from.reorder_level ?? 4;
  f.location.value = digits(from.location || '');
  f.active.checked = p ? p.active : true;
  $('family-names').replaceChildren(...[...families().keys()].map(value => el('option', {value})));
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
      family: f.family.value, model: f.model.value, color: f.color.value, description: f.description.value,
      price: f.price.value, cost: f.cost.value || null, stock: Number(f.stock.value),
      reorder_level: Number(f.reorder_level.value), location: f.location.value, active: f.active.checked});
    $('product-dialog').close();
    family = f.family.value.trim().replace(/\s+/g, ' ');
    toast('المنتج اتحفظ');
    await guard(load)();
  } catch (e) {
    form.querySelector('.error').textContent = e.message;
  } finally { save.disabled = false; }
});
$('product-form').querySelector('.close').onclick = () => $('product-dialog').close();
$('add').onclick = () => openProduct(null);

// ---- Shelves
function renderPlaces() {
  const order = target ? placesOrder : null;
  const lit = order && new Set(order.items.map(i => i.product?.location).filter(Boolean));
  $('places-title').replaceChildren(...order ? ['أماكن طلب ', bdi(order.order_id)] : ['أماكن البضاعة']);
  $('all-places').hidden = !order;
  const shelves = new Map(), unplaced = [];
  for (const p of products) {
    if (!p.location) { unplaced.push(p); continue; }
    const letter = p.location.replace(/\d+$/, '');
    if (!shelves.has(letter)) shelves.set(letter, new Map());
    shelves.get(letter).set(p.location, [...(shelves.get(letter).get(p.location) || []), p]);
  }
  const variety = new Map([...families()].map(([name, list]) => [name, new Set(list.map(p => p.model)).size]));
  const number = place => Number(place.match(/\d+$/)[0]);
  $('shelves').replaceChildren(shelves.size ? el('div', {className: 'board'}, ...[...shelves].sort(([a], [b]) => a.localeCompare(b, 'ar')).map(([letter, places]) =>
    el('div', {className: 'shelf'}, el('h2', {}, letter), el('ul', {}, ...[...places].sort(([a], [b]) => number(a) - number(b)).map(([place, list]) => {
      const same = key => list.every(p => p[key] === list[0][key]);
      const label = same('family') ? same('model') && variety.get(list[0].family) > 1 && list[0].model || list[0].family : [...new Set(list.map(p => p.family))].join('، ');
      return el('li', {}, el('button', {className: lit ? lit.has(place) ? 'lit' : 'dim' : '', data: {key: 'l-' + place}, title: 'افتحه في المخزن',
        onclick: () => { family = list[0].family; location.hash = 'stock'; }},
      el('b', {}, digits(place)), el('b', {className: list.some(p => p.low) ? 'red' : ''}, num(total(list))),
      icon(list[0].name, list[0].color), el('span', {className: 'label'}, bdi(label))));
    })))))
    : el('p', {className: 'empty'}, 'لسه مفيش أماكن متسجلة. افتح أي منتج واكتب مكانه، زي أ١.'));
  $('unplaced').replaceChildren(...unplaced.length && !order ? [el('h2', {}, 'منتجات من غير مكان'),
    el('div', {className: 'chips'}, ...unplaced.map(p => el('button', {onclick: () => openProduct(p)}, bdi(p.name))))] : []);
}

// ---- Shortages
const need = p => wanted.get(p.product_id) ?? Math.max(1, p.reorder_level * 2 - p.stock);

function renderShortages() {
  const low = products.filter(p => p.low).sort((a, b) => a.stock - b.stock);
  $('shortages-title').textContent = !low.length ? 'مفيش نواقص' : count(low.length, 'نوع واحد محتاج يتطلب', 'نوعين محتاجين يتطلبوا', 'أنواع محتاجين يتطلبوا', 'نوع محتاجين يتطلبوا');
  const set = (p, n) => { wanted.set(p.product_id, Math.max(0, n)); render(); };
  $('shortage-list').replaceChildren(...low.length ? low.map(p => el('li', {}, icon(p.name, p.color),
    el('span', {className: 'what'}, bdi(p.name), el('small', {className: p.stock ? '' : 'red'}, p.stock ? `فاضل ${num(p.stock)}` : 'خلص')),
    el('div', {className: 'stepper'},
      el('button', {ariaLabel: `قلّل ${p.name}`, data: {key: 'less-' + p.product_id}, onclick: () => set(p, need(p) - 1)}, '−'), el('output', {}, num(need(p))),
      el('button', {ariaLabel: `زوّد ${p.name}`, data: {key: 'more-' + p.product_id}, onclick: () => set(p, need(p) + 1)}, '+'))))
    : [el('li', {className: 'empty'}, 'كل الكميات فوق حد الطلب.')]);
  const buy = low.filter(p => need(p) > 0), unknown = buy.filter(p => p.cost === null).length;
  $('supply').hidden = !low.length;
  $('supply-cost').textContent = unknown === buy.length && buy.length ? 'مش معروفة' : money(buy.reduce((sum, p) => sum + need(p) * (p.cost || 0), 0));
  $('supply-note').textContent = unknown ? `${count(unknown, 'نوع واحد', 'نوعين', 'أنواع', 'نوع')} من غير سعر تكلفة، مش محسوب في الإجمالي.` : '';
  const text = ['طلبية بضاعة:', ...buy.map(p => `- ${p.name}: ${need(p)}`)].join('\n');
  // Opens WhatsApp with the text ready: the owner picks the supplier and sends it.
  if (buy.length) $('send').href = 'https://wa.me/?text=' + encodeURIComponent(text);
  $('send').hidden = $('copy').hidden = !buy.length;
  $('copy').onclick = async () => {
    try { await navigator.clipboard.writeText(text); toast('الطلبية اتنسخت'); } catch { toast('المتصفح منع النسخ'); }
  };
}

// ---- Warehouse worker's phone
function renderWorker() {
  const o = finished || queue[0];
  const top = (title, side, steps) => el('header', {className: 'worker-top'}, el('div', {}, el('h1', {}, title), side), steps || null);
  const home = el('a', {href: '#orders'}, 'صفحة الإدارة');
  if (!o) {
    $('worker').replaceChildren(top('تجهيز الطلبات', home), el('div', {className: 'worker-body'},
      el('p', {className: 'empty'}, 'مفيش طلبات تتلم دلوقتي. أول ما طلب يبدأ تجهيزه هيظهر هنا.')));
    return;
  }
  const item = finished ? null : o.items.find(i => !i.pick);
  const steps = el('ul', {className: 'steps', attrs: {'aria-hidden': 'true'}}, ...o.items.map(i => el('li', {className: i.pick ? 'done' : i === item ? 'now' : ''})));
  const header = top(el('span', {}, 'طلب ', bdi(o.order_id)), el('span', {}, bdi(o.name)), steps);
  if (item) {
    const p = item.product, split = p && p.name === item.name;
    const mark = state => once(async () => {
      try { await api('api/orders/pick', {order_id: o.order_id, product_id: p.product_id, state}); } catch (e) { await load(); throw e; }
      item.pick = state;
      if (o.items.every(i => i.pick)) finished = o;
      render();
      scrollTo(0, 0);
    });
    $('worker').replaceChildren(header, el('div', {className: 'worker-body'},
      el('div', {className: 'board place'}, el('strong', {className: p?.location ? '' : 'no-place'}, p?.location ? digits(p.location) : 'مالوش مكان متسجل'), icon(item.name, split ? p.color : '')),
      el('h2', {}, bdi(split ? p.family : item.name)), split && (p.model || p.color) ? el('p', {}, bdi([p.model, p.color].filter(Boolean).join('، '))) : null,
      el('div', {className: 'qty'}, 'الكمية', el('strong', {}, num(item.quantity))),
      p ? el('button', {className: 'primary main-action', onclick: mark('picked')}, 'لمّيته') : null,
      p ? el('button', {className: 'bad', onclick: mark('missing')}, 'مش موجود في مكانه') : null,
      queue.length > 1 ? el('p', {className: 'hint'}, `وراه ${count(queue.length - 1, 'طلب كمان', 'طلبين كمان', 'طلبات كمان', 'طلب كمان')}`) : null));
    return;
  }
  const lost = o.items.some(i => i.pick === 'missing');
  $('worker').replaceChildren(header, el('div', {className: 'worker-body'},
    el('h1', {}, lost ? 'الطلب ناقص صنف' : 'الطلب اتلم كله'),
    el('p', {}, ...lost ? ['اتسجل في صفحة الطلبات عشان يتكلم العميل.'] : ['حطه في كيس واكتب عليه رقم ', bdi(o.order_id), '.']),
    el('ul', {className: 'items'}, ...o.items.map(i => el('li', {}, icon(i.name, i.product?.color), el('span', {className: 'what'}, bdi(i.name),
      el('small', {className: i.pick === 'missing' ? 'red' : ''}, i.pick === 'missing' ? 'مش موجود في مكانه' : i.product?.location ? `اتلم من ${digits(i.product.location)}` : 'اتلم'))))),
    el('button', {className: 'primary main-action', onclick: once(async () => { finished = null; await load(); scrollTo(0, 0); })}, 'الطلب اللي بعده'),
    el('button', {className: 'quiet', onclick: once(async () => {
      for (const i of o.items) await api('api/orders/pick', {order_id: o.order_id, product_id: i.product.product_id, state: null});
      finished = null;
      await load();
    })}, 'ابدأ الطلب ده من الأول')));
}

// ---- Navigation and start
const route = guard(async () => {
  const [name, ...rest] = location.hash.slice(1).split('/');
  view = VIEWS.includes(name) ? name : 'orders';
  target = decodeURIComponent(rest.join('/'));
  placesOrder = finished = null;
  if (view === 'orders' && $('app').hidden) selected = null;
  for (const v of VIEWS) $(v).hidden = v !== view;
  document.querySelector('.top').hidden = document.querySelector('main').hidden = view === 'worker';
  for (const a of document.querySelectorAll('nav a')) a.hash === '#' + view ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current');
  await load();
  scrollTo(0, 0);
});
addEventListener('hashchange', () => { if (!$('app').hidden) route(); });
matchMedia('(min-width: 801px)').addEventListener('change', () => { if (!$('app').hidden) render(); });

let searchTimer;
$('search').oninput = () => {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(guard(async () => { orders = []; selected = null; await load(); }), 250);
};
$('more').onclick = guard(async () => {
  const mine = ++request;
  const data = await api('api/orders?' + new URLSearchParams({status: filter, q: $('search').value, offset: orders.length}));
  if (mine !== request) return;
  const have = new Set(orders.map(o => o.order_id));
  orders = orders.concat(data.orders.filter(o => !have.has(o.order_id)));
  more = data.more;
  render();
});

async function start() {
  await api('api/orders?status=to_pick');  // signed in?
  $('login').hidden = true;
  await route();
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
  const inUse = document.hidden || $('app').hidden || busy || finished || document.querySelector('dialog[open]')
    || document.activeElement?.tagName === 'INPUT';
  if (!inUse) load().catch(() => {});
}, 15000);

start().catch(e => { if ($('login').hidden) { showLogin(); $('login-error').textContent = e.message; } });
