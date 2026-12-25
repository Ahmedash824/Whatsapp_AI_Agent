'use strict';
// Product drawings, picked from the product's own words (Arabic or English).
const COLORS = [  // [words, fill, edge]
  [/أسود|اسود|black/i, '#2b3338', '#141b1f'], [/كحلي|navy/i, '#2e4da0', '#1f3372'],
  [/وردي|بينك|pink|rose/i, '#f5a3ba', '#d9809b'], [/شفاف|clear|transparent/i, '#e0ecea', '#8fb0ab'],
  [/خصوصية|privacy/i, '#67787f', '#45545b'], [/أبيض|ابيض|white/i, '#ffffff', '#9fadb0'],
  [/أحمر|احمر|red\b/i, '#d6453d', '#9c2a24'], [/أزرق|ازرق|لبني|blue/i, '#5b9bd8', '#3672ab'],
  [/أخضر|اخضر|green/i, '#4f9d77', '#2f7354'], [/أصفر|اصفر|ذهبي|دهبي|yellow|gold/i, '#ecc35a', '#b98f28'],
  [/بنفسجي|موف|purple|violet/i, '#9a80cf', '#6d53a4'], [/برتقالي|orange/i, '#f39a52', '#c46d25'],
  [/رمادي|فضي|رصاصي|gr[ae]y|silver/i, '#aab5b8', '#7b888c'], [/بني|بيج|brown|beige/i, '#b48e6c', '#84624a'],
];
const KINDS = [
  [/اسكرين|سكرين|لاصق|screen|glass/i, 'glass'], [/باور|power ?bank/i, 'bank'],
  [/كابل|كيبل|وصلة|cable/i, 'cable'], [/شاحن|charger|adapter/i, 'charger'], [/سماع|earbud|headphone|airpod/i, 'buds'],
  [/حامل|ستاند|holder|stand|mount/i, 'holder'], [/جراب|كفر|case|cover/i, 'case'],
];
const BOLT = ['path', {d: 'M34 25 23 41h8l-3 14 13-18h-8z', fill: '#ff7a1a'}];
const DRAW = {
  case: (f, e) => [['rect', {x: 15, y: 6, width: 34, height: 64, rx: 8, fill: f, stroke: e, 'stroke-width': 2}],
    ['rect', {x: 19, y: 11, width: 15, height: 16, rx: 5, fill: e}],
    ['circle', {cx: 24, cy: 16, r: 2.6, fill: '#f2f5f4'}], ['circle', {cx: 29.5, cy: 22, r: 2.6, fill: '#f2f5f4'}]],
  glass: (f, e) => [['rect', {x: 20, y: 11, width: 33, height: 60, rx: 6, fill: '#d2e1dd'}],
    ['rect', {x: 14, y: 7, width: 33, height: 60, rx: 6, fill: f, stroke: e, 'stroke-width': 2}],
    ['path', {d: 'M20 29 37 15M20 41 41 23', stroke: '#fff', 'stroke-width': 3, 'stroke-linecap': 'round', opacity: .85}]],
  cable: (f, e) => [['path', {d: 'M16 24v14c0 14 32 12 32 24 0 10-32 10-32 0 0-12 32-10 32-24V24', fill: 'none', stroke: e, 'stroke-width': 8}],
    ['path', {d: 'M16 24v14c0 14 32 12 32 24 0 10-32 10-32 0 0-12 32-10 32-24V24', fill: 'none', stroke: f, 'stroke-width': 5}],
    ['path', {d: 'M12 6h8v8h-8zM44 6h8v8h-8z', fill: '#96a5a8'}], ['path', {d: 'M10 13h12v14H10zM42 13h12v14H42z', fill: f, stroke: e, 'stroke-width': 1.5}]],
  charger: (f, e) => [['path', {d: 'M23 6h5v16h-5zM36 6h5v16h-5z', fill: '#96a5a8'}],
    ['rect', {x: 9, y: 18, width: 46, height: 48, rx: 11, fill: f, stroke: e, 'stroke-width': 2}], BOLT,
    ['rect', {x: 24, y: 57, width: 16, height: 5, rx: 2.5, fill: '#aab5b8'}]],
  buds: (f, e) => [['path', {d: 'M12 11a8 8 0 0 1 16 0v19h-6V20a8 8 0 0 1-10-9zM52 11a8 8 0 0 0-16 0v19h6V20a8 8 0 0 0 10-9z', fill: f, stroke: e, 'stroke-width': 2}],
    ['rect', {x: 7, y: 32, width: 50, height: 37, rx: 15, fill: f, stroke: e, 'stroke-width': 2}],
    ['path', {d: 'M7 45h50', stroke: e, 'stroke-width': 2}], ['circle', {cx: 32, cy: 54, r: 2.6, fill: '#0b7d63'}]],
  bank: (f, e) => [['rect', {x: 14, y: 6, width: 36, height: 64, rx: 7, fill: f, stroke: e, 'stroke-width': 2}], BOLT,
    ['path', {d: 'M22 62h.1M29 62h.1M36 62h.1', stroke: '#7be0c3', 'stroke-width': 4.5, 'stroke-linecap': 'round'}]],
  holder: (f, e) => [['path', {d: 'M29 44h6v18h-6z', fill: e}], ['ellipse', {cx: 32, cy: 65, rx: 21, ry: 6.5, fill: e}],
    ['rect', {x: 16, y: 8, width: 32, height: 37, rx: 5, fill: f}], ['path', {d: 'M12 14v23M52 14v23', stroke: e, 'stroke-width': 6, 'stroke-linecap': 'round'}]],
  box: (f, e) => [['path', {d: 'M8 24 32 12l24 12v30L32 66 8 54z', fill: f, stroke: e, 'stroke-width': 2, 'stroke-linejoin': 'round'}],
    ['path', {d: 'M8 24l24 12 24-12M32 36v30', fill: 'none', stroke: e, 'stroke-width': 2, 'stroke-linejoin': 'round'}]],
};
const HOLDER = ['#4a565b', '#2b3338'], BLACK = COLORS[0].slice(1);

function colorOf(text) {
  const found = COLORS.find(([words]) => words.test(text || ''));
  return found && found.slice(1);
}
function kindOf(name) {
  const found = KINDS.find(([words]) => words.test(name || ''));
  return found ? found[1] : 'box';
}
function svg(tag, attrs) {
  const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  return node;
}
function icon(name, color) {
  const kind = kindOf(name);
  const [fill, edge] = colorOf(color) || colorOf(name)
    || (kind === 'holder' ? HOLDER : kind === 'glass' ? COLORS[3].slice(1) : kind === 'box' ? ['#dfe9e6', '#8fb0ab'] : BLACK);
  const root = svg('svg', {viewBox: '0 0 64 76', class: 'icon', 'aria-hidden': 'true'});
  root.append(...DRAW[kind](fill, edge).map(([tag, attrs]) => svg(tag, attrs)));
  return root;
}
