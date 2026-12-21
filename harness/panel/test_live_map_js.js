#!/usr/bin/env node
'use strict';
// Проба рисунка живой карты: harness/panel/live_map.js под node, без браузера.
//
// Спека: спека живой карты (.tasks/<задача>/спека.md) §3.1 (что на экране),
// §5.6 (состояния), §6 (опрос, анимация, безопасность рисунка), §9 (эскиз),
// К-8. План — Task 6. jsdom на машине нет, поэтому проба несёт СВОЙ подставной
// DOM: он считает созданные элементы и ловит innerHTML, insertAdjacentHTML и
// document.write как нарушение К-8.
//
// Контракт модуля (его судит проба):
//   под node — module.exports = {render, stateText, nextDelay, newEvents}, и
//   при require ничего не запускается; в браузере (нет module) — стартует сам:
//   корень — document.getElementById("karta"), опрос GET /puls/snimok.
//   render(doc, root, snapshot, now) — рисует в root (now — мс эпохи, как
//     Date.now()); повторный вызов
//     перерисовывает, а не дописывает. Ширина — root.clientWidth (стенд ставит
//     ту же ширину и окну). Рисунок — девять объектов и пять связей (контракт
//     узлов — раздел 7); частей кода, рёбер и внешних у снимка нет, и узлов
//     data-part, data-edge, data-external рисунок не строит.
//   stateText({status, body}) -> строка | null; nextDelay(prev, status) -> мс;
//   newEvents(snapshot, lastTs) -> события с ts позже lastTs (по времени).
//
// Двери пробы: PANEL_SERVER_DIR — каталог, где лежит live_map.js (по
// умолчанию — каталог пробы; мутации судятся на копии); LIVE_MAP_SNAPSHOT —
// путь образца снимка (по умолчанию scripts/fixtures/live-map/snapshot-v1.json
// проекта или пакета).
//
// Прогон:
//     node harness/panel/test_live_map_js.js

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const childProcess = require('child_process');

const SERVER_DIR = process.env.PANEL_SERVER_DIR || __dirname;
const SCRIPT = path.join(SERVER_DIR, 'live_map.js');
const SNAPSHOT_CANDIDATES = [
  process.env.LIVE_MAP_SNAPSHOT,
  path.join(__dirname, '..', '..', 'scripts', 'fixtures', 'live-map', 'snapshot-v1.json'),
  path.join(__dirname, '..', 'scripts', 'fixtures', 'live-map', 'snapshot-v1.json'),
].filter(Boolean);
const LOGIN_TEXT = 'Войдите: нажмите «Карта» в чате ещё раз';
const NOT_BUILT_TEXT = 'Карта ещё не собрана: сборщик не запускался';
const NO_REGISTRY_TEXT = 'Реестра частей нет: деление на части ещё не влито';
// Поля старой карты частей: снимок круга 5 их не несёт (план, срез 7).
const OLD_KEYS = ['части', 'рёбра', 'внешние', 'без_места'];
const XSS = '<script>alert(1)</script>';

let paths = 0;
let failures = 0;
function pathOk(text) { paths += 1; console.log('ок  · ' + text); }
function pathBad(text) { paths += 1; failures += 1; console.log('ПЛОХО · ' + text); }
function judge(condition, name, otherwise) {
  if (condition) pathOk(name); else pathBad(`${name}: ${otherwise}`);
}
function finish() {
  console.log(`ЖИВАЯ-КАРТА-РИСУНОК: путей ${paths}, неудач ${failures}`);
  process.exit(failures ? 1 : 0);
}

// ── подставной DOM ─────────────────────────────────────────────────────────
// Ровно то, что нужно рисунку из спеки, плюс ловушки К-8. Не хватает API для
// честной реализации — дописать его СЮДА, а не обходить пробу.

class FakeNode {
  constructor(doc, nodeType, name, namespaceURI) {
    this.ownerDocument = doc;
    this.nodeType = nodeType;            // 1 — элемент, 3 — текст, 11 — фрагмент
    this.localName = name;
    this.namespaceURI = namespaceURI || null;
    this.childNodes = [];
    this.parentNode = null;
    this.data = '';
    this.attrs = new Map();
    this.listeners = {};
    this.style = { setProperty(k, v) { this[k] = v; }, removeProperty(k) { delete this[k]; } };
    const self = this;
    this.classList = {
      _list() { return (self.getAttribute('class') || '').split(/\s+/).filter(Boolean); },
      add(...names) { self.setAttribute('class', [...new Set([...this._list(), ...names])].join(' ')); },
      remove(...names) { self.setAttribute('class', this._list().filter((n) => !names.includes(n)).join(' ')); },
      toggle(n, force) {
        const on = force === undefined ? !this.contains(n) : force;
        if (on) this.add(n); else this.remove(n);
        return on;
      },
      contains(n) { return this._list().includes(n); },
    };
    this.dataset = new Proxy({}, {
      get: (_, key) => self.getAttribute('data-' + String(key).replace(/[A-Z]/g, (c) => '-' + c.toLowerCase())) ?? undefined,
      set: (_, key, value) => { self.setAttribute('data-' + String(key).replace(/[A-Z]/g, (c) => '-' + c.toLowerCase()), value); return true; },
    });
  }
  get tagName() { return this.namespaceURI === HTML_NS ? this.localName.toUpperCase() : this.localName; }
  get nodeName() { return this.nodeType === 3 ? '#text' : this.tagName; }
  get children() { return this.childNodes.filter((n) => n.nodeType === 1); }
  get firstChild() { return this.childNodes[0] || null; }
  get lastChild() { return this.childNodes[this.childNodes.length - 1] || null; }
  get firstElementChild() { return this.children[0] || null; }
  get parentElement() { return this.parentNode && this.parentNode.nodeType === 1 ? this.parentNode : null; }
  get nextSibling() {
    if (!this.parentNode) return null;
    const list = this.parentNode.childNodes;
    return list[list.indexOf(this) + 1] || null;
  }
  get isConnected() { let n = this; while (n.parentNode) n = n.parentNode; return n === this.ownerDocument.documentElement; }
  get nodeValue() { return this.nodeType === 3 ? this.data : null; }
  set nodeValue(v) { if (this.nodeType === 3) this.data = String(v); }
  get textContent() {
    return this.nodeType === 3 ? this.data : this.childNodes.map((n) => n.textContent).join('');
  }
  set textContent(v) {
    if (this.nodeType === 3) { this.data = String(v); return; }
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
    const text = v === null || v === undefined ? '' : String(v);
    if (text !== '') this.appendChild(this.ownerDocument.createTextNode(text));
  }
  get innerText() { return this.textContent; }
  set innerText(v) { this.textContent = v; }
  get innerHTML() { this.ownerDocument.violation('чтение innerHTML'); return ''; }
  set innerHTML(v) { this.ownerDocument.violation('innerHTML = …'); throw new Error('innerHTML запрещён (К-8)'); }
  get outerHTML() { this.ownerDocument.violation('чтение outerHTML'); return ''; }
  set outerHTML(v) { this.ownerDocument.violation('outerHTML = …'); throw new Error('outerHTML запрещён (К-8)'); }
  insertAdjacentHTML() { this.ownerDocument.violation('insertAdjacentHTML'); throw new Error('insertAdjacentHTML запрещён (К-8)'); }
  insertAdjacentText(_, text) { this.appendChild(this.ownerDocument.createTextNode(text)); }
  _adopt(node) {
    if (typeof node === 'string') return [this.ownerDocument.createTextNode(node)];
    if (node.nodeType === 11) { const moved = node.childNodes.slice(); node.childNodes = []; return moved; }
    if (node.parentNode) node.parentNode.removeChild(node);
    return [node];
  }
  appendChild(node) { for (const n of this._adopt(node)) { n.parentNode = this; this.childNodes.push(n); } return node; }
  append(...nodes) { for (const n of nodes) this.appendChild(n); }
  prepend(...nodes) { for (const n of nodes.reverse()) this.insertBefore(n, this.firstChild); }
  insertBefore(node, ref) {
    if (!ref) return this.appendChild(node);
    for (const n of this._adopt(node)) {
      n.parentNode = this;
      this.childNodes.splice(this.childNodes.indexOf(ref), 0, n);
    }
    return node;
  }
  removeChild(node) {
    const i = this.childNodes.indexOf(node);
    if (i >= 0) { this.childNodes.splice(i, 1); node.parentNode = null; }
    return node;
  }
  replaceChild(node, old) { this.insertBefore(node, old); return this.removeChild(old); }
  replaceChildren(...nodes) {
    for (const child of this.childNodes) child.parentNode = null;
    this.childNodes = [];
    this.append(...nodes);
  }
  replaceWith(...nodes) {
    const parent = this.parentNode;
    if (!parent) return;
    for (const n of nodes) parent.insertBefore(n, this);
    parent.removeChild(this);
  }
  remove() { if (this.parentNode) this.parentNode.removeChild(this); }
  contains(node) { for (let n = node; n; n = n.parentNode) if (n === this) return true; return false; }
  cloneNode(deep) {
    const copy = new FakeNode(this.ownerDocument, this.nodeType, this.localName, this.namespaceURI);
    copy.data = this.data;
    for (const [k, v] of this.attrs) copy.attrs.set(k, v);
    if (deep) for (const c of this.childNodes) copy.appendChild(c.cloneNode(true));
    this.ownerDocument.created.push(copy);
    return copy;
  }
  setAttribute(k, v) { this.attrs.set(String(k), String(v)); }
  setAttributeNS(_, k, v) { this.setAttribute(k, v); }
  getAttribute(k) { return this.attrs.has(k) ? this.attrs.get(k) : null; }
  getAttributeNS(_, k) { return this.getAttribute(k); }
  hasAttribute(k) { return this.attrs.has(k); }
  removeAttribute(k) { this.attrs.delete(k); }
  toggleAttribute(k, force) {
    const on = force === undefined ? !this.attrs.has(k) : force;
    if (on) this.attrs.set(k, ''); else this.attrs.delete(k);
    return on;
  }
  get id() { return this.getAttribute('id') || ''; }
  set id(v) { this.setAttribute('id', v); }
  get className() { return this.getAttribute('class') || ''; }
  set className(v) { this.setAttribute('class', v); }
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); }
  removeEventListener(type, fn) { this.listeners[type] = (this.listeners[type] || []).filter((f) => f !== fn); }
  dispatchEvent(event) { for (const fn of (this.listeners[event.type] || []).slice()) fn.call(this, event); return true; }
  // Чтение ширины пустого корня в браузере — раскладка без карты: страница
  // сжимается, и прокрутка владельца уходит в начало. Проба такие чтения считает.
  get clientWidth() {
    if (this.id === 'karta' && !this.childNodes.length) this.ownerDocument.emptyReads += 1;
    return this.ownerDocument.width;
  }
  get clientHeight() { return 800; }
  get offsetWidth() { return this.ownerDocument.width; }
  getBoundingClientRect() { const w = this.ownerDocument.width; return { x: 0, y: 0, left: 0, top: 0, width: w, height: 800, right: w, bottom: 800 }; }
  getBBox() { return { x: 0, y: 0, width: 100, height: 20 }; }
  getTotalLength() { return 100; }
  getPointAtLength(l) { return { x: l, y: 0 }; }
  focus() {}
  blur() {}
  getElementsByTagName(tag) { return walk(this).filter((n) => n !== this && n.nodeType === 1 && (tag === '*' || n.localName.toLowerCase() === tag.toLowerCase())); }
  getElementsByClassName(name) { return walk(this).filter((n) => n !== this && n.nodeType === 1 && n.classList.contains(name)); }
  querySelectorAll(selector) { return walk(this).filter((n) => n !== this && n.nodeType === 1 && matches(n, selector)); }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
  matches(selector) { return matches(this, selector); }
  closest(selector) { for (let n = this; n && n.nodeType === 1; n = n.parentNode) if (matches(n, selector)) return n; return null; }
}

const HTML_NS = 'http://www.w3.org/1999/xhtml';

function walk(node, out = []) {
  out.push(node);
  for (const child of node.childNodes) walk(child, out);
  return out;
}

// Простые селекторы через запятую: tag, #id, .class, [attr], [attr="v"].
function matches(node, selector) {
  return selector.split(',').some((part) => {
    const s = part.trim();
    const re = /^([a-zA-Z][\w-]*)?((?:#[\w-]+|\.[\w-]+|\[[\w-]+(?:="?[^\]"]*"?)?\])*)$/;
    const m = s.match(re);
    if (!m) throw new Error(`подставной DOM не знает селектора «${s}» — дописать в matches()`);
    if (m[1] && node.localName.toLowerCase() !== m[1].toLowerCase()) return false;
    for (const piece of (m[2] || '').match(/#[\w-]+|\.[\w-]+|\[[^\]]+\]/g) || []) {
      if (piece[0] === '#' && node.id !== piece.slice(1)) return false;
      if (piece[0] === '.' && !node.classList.contains(piece.slice(1))) return false;
      if (piece[0] === '[') {
        const [k, v] = piece.slice(1, -1).split('=');
        if (!node.hasAttribute(k)) return false;
        if (v !== undefined && node.getAttribute(k) !== v.replace(/"/g, '')) return false;
      }
    }
    return true;
  });
}

function makeDocument(width) {
  const doc = {
    width,
    created: [],
    violations: [],
    emptyReads: 0,
    listeners: {},
    hidden: false,
    visibilityState: 'visible',
    readyState: 'complete',
    violation(what) { this.violations.push(what); },
    createElement(tag) { return this._make(String(tag).toLowerCase(), HTML_NS); },
    createElementNS(ns, tag) { return this._make(String(tag), ns); },
    _make(tag, ns) { const n = new FakeNode(doc, 1, tag, ns); doc.created.push(n); return n; },
    createTextNode(text) { const n = new FakeNode(doc, 3, '#text'); n.data = String(text); return n; },
    createDocumentFragment() { return new FakeNode(doc, 11, '#document-fragment'); },
    createComment() { return new FakeNode(doc, 8, '#comment'); },
    getElementById(id) { return walk(doc.documentElement).find((n) => n.nodeType === 1 && n.id === id) || null; },
    querySelector(s) { return doc.documentElement.querySelector(s); },
    querySelectorAll(s) { return doc.documentElement.querySelectorAll(s); },
    getElementsByTagName(t) { return doc.documentElement.getElementsByTagName(t); },
    write() { doc.violation('document.write'); throw new Error('document.write запрещён (К-8)'); },
    writeln() { doc.violation('document.writeln'); throw new Error('document.writeln запрещён (К-8)'); },
    addEventListener(type, fn) { (doc.listeners[type] = doc.listeners[type] || []).push(fn); },
    removeEventListener(type, fn) { doc.listeners[type] = (doc.listeners[type] || []).filter((f) => f !== fn); },
    dispatchEvent(event) { for (const fn of (doc.listeners[event.type] || []).slice()) fn.call(doc, event); return true; },
  };
  doc.documentElement = doc._make('html', HTML_NS);
  doc.head = doc._make('head', HTML_NS);
  doc.body = doc._make('body', HTML_NS);
  doc.documentElement.append(doc.head, doc.body);
  doc.defaultView = { innerWidth: width, innerHeight: 800 };
  doc.created = [];
  return doc;
}

function makeRoot(doc, loginText) {
  const root = doc.createElement('div');
  root.id = 'karta';
  if (loginText) {
    const p = doc.createElement('p');
    p.textContent = loginText;
    root.appendChild(p);
  }
  doc.body.appendChild(root);
  doc.created = [];
  return root;
}

const texts = (node) => walk(node).filter((n) => n.nodeType === 3).map((n) => n.data);
const allText = (node) => texts(node).join('\n');
const withAttr = (node, attr) => walk(node).filter((n) => n.nodeType === 1 && n.hasAttribute(attr));
const scriptsCreated = (doc) => doc.created.filter((n) => n.nodeType === 1 && n.localName.toLowerCase() === 'script').length;

// ── 0. Файл, синтаксис, запреты в тексте ───────────────────────────────────
if (!fs.existsSync(SCRIPT)) {
  pathBad(`live_map.js нет: ${SCRIPT}`);
  finish();
}
const source = fs.readFileSync(SCRIPT, 'utf-8');
const check = childProcess.spawnSync(process.execPath, ['--check', SCRIPT], { encoding: 'utf-8' });
judge(check.status === 0, 'node --check: синтаксис live_map.js цел', (check.stderr || '').slice(0, 200));
for (const [name, re] of [['innerHTML', /innerHTML/g], ['outerHTML', /outerHTML/g],
  ['insertAdjacentHTML', /insertAdjacentHTML/g], ['document.write', /document\s*\.\s*write/g]]) {
  const found = (source.match(re) || []).length;
  judge(found === 0, `в live_map.js нет ${name} (К-8, §6)`, `встречается ${found} раз`);
}
const urls = (source.match(/(?:https?:)?\/\/[a-z0-9.-]+\.[a-z]{2,}[^\s'"`)]*/gi) || [])
  .filter((u) => !/^https?:\/\/www\.w3\.org\//.test(u));
judge(urls.length === 0 && !/telegram-web-app\.js/.test(source),
  'live_map.js ничего не грузит извне (нет CDN и telegram-web-app.js)', `адреса: ${urls.slice(0, 3).join(', ')}`);
judge(/requestAnimationFrame/.test(source), 'анимация — requestAnimationFrame (§6)', 'requestAnimationFrame не встречается');

// ── 1. Под node: экспорт и тишина при require ──────────────────────────────
const realFetch = globalThis.fetch;
let nodeFetches = 0;
globalThis.fetch = () => { nodeFetches += 1; return new Promise(() => {}); };
let lib = null;
try {
  lib = require(SCRIPT);
} catch (error) {
  pathBad(`require(live_map.js) бросил: ${error.message}`);
  finish();
}

async function main() {
  await new Promise((r) => setImmediate(r));
  globalThis.fetch = realFetch;
  judge(nodeFetches === 0, 'под node require ничего не запускает (нет опроса)', `fetch звали ${nodeFetches} раз`);
  const missing = ['render', 'stateText', 'nextDelay', 'newEvents'].filter((f) => typeof lib[f] !== 'function');
  judge(missing.length === 0, 'module.exports несёт render, stateText, nextDelay, newEvents', `нет: ${missing.join(', ')}`);
  if (missing.length) finish();

  checkStateText();
  checkNextDelay();
  checkNewEvents();
  const fixture = loadFixture();
  await checkBrowserStart(fixture);
  if (fixture) checkNoParts(fixture);
  if (fixture) checkObjects(fixture);
  if (fixture) checkLinks(fixture);
  if (fixture) await checkPulse(fixture);
  if (fixture) checkScreenCleanup(fixture);
  if (fixture) checkHostileText(fixture);
  if (fixture) checkRedraw(fixture);
  if (fixture) checkHeader(fixture);
  if (fixture) checkAgentRows(fixture);
  if (fixture) checkLongRows(fixture);
  if (fixture) checkLinkRoutes(fixture);
  if (fixture) checkR8LinkColours(fixture);
  if (fixture) await checkR8DotColour(fixture);
  if (fixture) checkR8Straight(fixture);
  if (fixture) checkR8Figures(fixture);
  if (fixture) checkR8TaskColumns(fixture);
  if (fixture) checkR8HelperTree(fixture);
  if (fixture) checkR8MachineFuel(fixture);
  if (fixture) checkR10Redraw(fixture);
  if (fixture) checkR10PhoneFit(fixture);
  if (fixture) checkR10PhoneView(fixture);
  if (fixture) checkR10Arrows(fixture);
  if (fixture) checkR10FuelAccounts(fixture);
  if (fixture) checkR11PhoneCaption(fixture);
  if (fixture) checkR11HintAndScroll(fixture);
  if (fixture) checkR11SelectedFrame(fixture);
  finish();
}

// ── 2. stateText: что сказать вместо карты (§5.6) ──────────────────────────
function isoAgo(seconds) { return new Date(Date.now() - seconds * 1000).toISOString(); }
function safe(fn, ...args) {
  try { return fn(...args); } catch (error) { return `исключение: ${error.message}`; }
}

function checkStateText() {
  const fresh = { v: 1, снято: isoAgo(3), период_с: 5, объекты: [{ id: 'owner' }], устарел: false };
  const said = (response) => safe(lib.stateText, response);
  let got = said({ status: 401, body: { беда: 'нужен пропуск' } });
  judge(got === LOGIN_TEXT, `401 — «${LOGIN_TEXT}»`, `вышло ${JSON.stringify(got)}`);
  got = said({ status: 401, body: { беда: 'нужен пропуск', причина: 'панель не знает номер бота (TG_BOT_ID пуст)' } });
  judge(String(got).startsWith(LOGIN_TEXT) && String(got).includes('TG_BOT_ID пуст'),
    '401 с причиной — «Войдите» и причина службы на экране (копия видит, чего не хватило)',
    `вышло ${JSON.stringify(got)}`);
  got = said({ status: 401, body: { устарел: true, снято: isoAgo(900) } });
  judge(got === LOGIN_TEXT && !String(got).includes('устарел'),
    'БОЛЬНОЙ: 401 даже при «устарел» в теле — «Войдите», не «устарели» (К-8)', `вышло ${JSON.stringify(got)}`);
  got = said({ status: 503, body: { 'нет данных': NOT_BUILT_TEXT } });
  judge(got === NOT_BUILT_TEXT, `503 — «${NOT_BUILT_TEXT}»`, `вышло ${JSON.stringify(got)}`);
  got = said({ status: 200, body: fresh });
  judge(got === null, 'свежий снимок 200 — текста нет (null)', `вышло ${JSON.stringify(got)}`);
  got = said({ status: 200, body: Object.assign({}, fresh, { снято: isoAgo(200), устарел: true }) });
  const m = /данные устарели: (\d+) с/.exec(String(got));
  judge(m && Number(m[1]) >= 195 && Number(m[1]) <= 400,
    '«устарел» — «данные устарели: N с», N — возраст снимка', `вышло ${JSON.stringify(got)}`);
  // Реестр частей карте не нужен: «беда» старого сборщика — не особый текст вместо карты.
  got = said({ status: 200, body: Object.assign({}, fresh, { беда: 'нет architecture.yaml' }) });
  judge(got === null, 'снимок с «беда: нет architecture.yaml» — текста нет (null), о реестре частей ни слова',
    `вышло ${JSON.stringify(got)}`);
}

// ── 3. nextDelay: пауза опроса (§6, ревью М-14) ────────────────────────────
function checkNextDelay() {
  const seq = [];
  let delay = 5000;
  for (let i = 0; i < 5; i += 1) { delay = safe(lib.nextDelay, delay, 429); seq.push(delay); }
  judge(JSON.stringify(seq) === JSON.stringify([10000, 20000, 40000, 60000, 60000]),
    '429 подряд — 10 000 → 20 000 → 40 000 → 60 000 → 60 000 (вдвое, потолок 60 с)', `вышло ${JSON.stringify(seq)}`);
  let got = safe(lib.nextDelay, 45000, 429);
  judge(got === 60000, '429 после 45 000 — 60 000, а не 90 000', `вышло ${got}`);
  got = safe(lib.nextDelay, 60000, 200);
  judge(got === 5000, 'первый 200 после паузы 60 000 — снова 5 000', `вышло ${got}`);
  got = safe(lib.nextDelay, 5000, 200);
  judge(got === 5000, '200 при 5 000 — 5 000', `вышло ${got}`);
}

// ── 4. newEvents: повтор ts не мигает дважды (§6) ──────────────────────────
function checkNewEvents() {
  const ev = (ts, src) => ({ ts, часть: 'quality', src, событие: 'gate.verdict', исход: 'ok', ребро: null });
  const snap = {
    события: [ev('2026-11-22T00:05:08+05:00', 'a'), ev('2026-11-22T00:05:09+05:00', 'b'),
      ev('2026-11-22T00:05:10+05:00', 'c')],
  };
  const tsOf = (list) => (Array.isArray(list) ? list.map((e) => e.src).join('') : String(list));
  let got = safe(lib.newEvents, snap, '2026-11-22T00:05:09+05:00');
  judge(tsOf(got) === 'c', 'новые — только позже последнего виденного', `вышло ${tsOf(got)}`);
  got = safe(lib.newEvents, snap, '2026-11-22T00:05:10+05:00');
  judge(Array.isArray(got) && got.length === 0, 'тот же снимок второй раз — новых 0 (не мигает дважды)', `вышло ${tsOf(got)}`);
  // Время RFC 3339 со смещением: сравнивается момент, а не строка.
  const mixed = { события: [ev('2026-11-21T19:05:09+00:00', 'x'), ev('2026-11-21T19:05:11+00:00', 'y')] };
  got = safe(lib.newEvents, mixed, '2026-11-22T00:05:10+05:00');
  judge(tsOf(got) === 'y', 'ts с другим смещением сравнивается как момент времени', `вышло ${tsOf(got)}`);
}

// ── 5. render по образцу снимка ────────────────────────────────────────────
function loadFixture() {
  const file = SNAPSHOT_CANDIDATES.find((p) => fs.existsSync(p));
  if (!file) {
    pathBad(`образца снимка нет (Task 0): ${SNAPSHOT_CANDIDATES.join(' | ')}`);
    return null;
  }
  let data;
  try {
    data = JSON.parse(fs.readFileSync(file, 'utf-8'));
  } catch (error) {
    pathBad(`образец снимка не JSON: ${file}: ${error.message}`);
    return null;
  }
  const objects = data['объекты'] || [];
  const links = data['связи'] || [];
  const old = OLD_KEYS.filter((k) => k in data);
  judge(objects.length === 9 && links.length === 5 && old.length === 0,
    'образец: объектов 9, связей 5, ключей части/рёбра/внешние/без_места нет (срез 7)',
    `объектов ${objects.length}, связей ${links.length}, старые ключи ${JSON.stringify(old)}`);
  judge((data['события'] || []).some((e) => JSON.stringify(e).includes(XSS)),
    'в образце есть событие с задачей <script>alert(1)</script> (К-8)', 'такого события нет');
  return objects.length ? data : null;
}

function drawn(snapshot, width) {
  const doc = makeDocument(width);
  const root = makeRoot(doc, '');
  let error = null;
  try {
    lib.render(doc, root, snapshot, Date.parse(snapshot['снято']) || Date.now());
  } catch (e) {
    error = e;
  }
  return { doc, root, error };
}

function rectOf(node) {
  const r = node && walk(node).find((n) => n.nodeType === 1 && n.localName === 'rect');
  return r && { x: +r.getAttribute('x'), y: +r.getAttribute('y'), w: +r.getAttribute('width'), h: +r.getAttribute('height') };
}
function pathEnds(d) {
  const nums = String(d).match(/-?\d+(?:\.\d+)?/g).map(Number);
  return { a: { x: nums[0], y: nums[1] }, b: { x: nums[nums.length - 2], y: nums[nums.length - 1] } };
}

const CHAR_PX = 6.5;      // оценка ширины знака: та же мера, что режет строки рисунка

const squash = (s) => String(s).replace(/\s+/g, ' ').trim();
const blockText = (node) => squash(texts(node).join(' '));

const END_SLACK_PX = 6;

function textBoxes(node) {
  return walk(node).filter((n) => n.nodeType === 1 && n.localName === 'text' && n.textContent.trim()).map((t) => {
    const x = Number(t.getAttribute('x'));
    const y = Number(t.getAttribute('y'));
    const w = t.textContent.length * CHAR_PX;
    const anchor = t.getAttribute('text-anchor') || 'start';
    const left = anchor === 'end' ? x - w : anchor === 'middle' ? x - w / 2 : x;
    return { text: t.textContent, x: left, y: y - 11, w, h: 14 };
  });
}
function boxDistance(p, b) {
  const dx = Math.max(b.x - p.x, 0, p.x - (b.x + b.w));
  const dy = Math.max(b.y - p.y, 0, p.y - (b.y + b.h));
  return Math.hypot(dx, dy);
}

// ── 7. Круг 5, срез 6: девять объектов и пять связей (план, Task 6.1–6.4) ──
// Контракт рисунка круга 5 (данные, по которым судит проба):
//   блок объекта   g[data-object=<id>] data-state=<состояние> data-row, data-col —
//                  с единицы: на широком — `место`, на узком (≤ 600) — 2 столбца по порядку;
//                  внутри: имя, крупное число (текст = String(число)), подпись,
//                  первые 3 из `строки`; плашка — узел data-badge, только при `плашка`;
//   связь          path[data-link=<id>] data-kind="live|idle" data-from, data-to — путь на каждый отрезок;
//   легенда        g[data-legend="links"] — по строке на связь, текст = имя связи;
//   движение       rect[data-flash=<объект>] поверх блока, circle[data-dot=<связь>] в начале пути;
//   помощники      g[data-agent] data-parent data-depth; первая строка — data-agent="shift", «Смена».
const R5_LINES = {
  owner: ['последнее письмо 4 мин назад', 'последний ответ 6 мин назад'],
  shift: ['смена add93d7b с 05:12', 'режим: medium, задач 3', 'последний толчок 2 мин назад'],
  tasks: ['в работе 4 · ждут проверки 7 · план 12', 'беклог 30', 'переходов сегодня 9', 'четвёртая строка лишняя'],
  helpers: ['Живая карта — пробы, sonnet ×2'],
  checks: ['за час 7 зелёных, 2 красных', 'сторож отказал 3 раза'],
  merge: ['в очереди 5, держится 1', 'последний отказ: пакет разошёлся, 10 мин назад'],
  release: ['выпуск v0.15.1 — 15 ч назад', 'копии: sample-34 — письмо 26.11, sample-28 — 20.11'],
  machine: ['места 4/4', 'сторожа: 36 живы, 1 молчит (sentinel)', 'runner: отказ — ssh: connect to host 192.0.2.10 port 22: Connection timed out'],
  fuel: ['сброс 02.12 18:00 · окно 7 дн', 'аккаунт sample-34', 'токенов 3,3 млн за час'],
};
const R5_STATES = { checks: 'error', release: 'release', machine: 'error', fuel: 'fuel' };
const R5_NUMBERS = { machine: '13,8 из 8', fuel: '39 %' };
const RELEASE_COLOR = '#ff5a1f';

function r5Snapshot(fixture) {
  const snap = JSON.parse(JSON.stringify(fixture));
  for (const obj of snap['объекты'] || []) {
    obj['строки'] = R5_LINES[obj.id] || [];
    if (R5_STATES[obj.id]) obj['состояние'] = R5_STATES[obj.id];
    if (R5_NUMBERS[obj.id]) obj['число'] = R5_NUMBERS[obj.id];
  }
  return snap;
}
const objectBlocks = (root) => withAttr(root, 'data-object').filter((n) => n.localName === 'g');
const objectBlock = (root, id) => objectBlocks(root).find((n) => n.getAttribute('data-object') === id) || null;
const linkPaths = (root) => withAttr(root, 'data-link').filter((n) => n.localName === 'path');
function insideOf(node, ancestor) {
  for (let n = node; n; n = n.parentNode) if (n === ancestor) return true;
  return false;
}
function boxInside(b, r) { return b.x >= r.x - 1 && b.x + b.w <= r.x + r.w + 1 && b.y >= r.y - 1 && b.y + b.h <= r.y + r.h + 1; }
function viewWidth(root) {
  const svg = root.getElementsByTagName('svg')[0];
  const box = svg && String(svg.getAttribute('viewBox') || '').split(/\s+/).map(Number);
  return box && box.length === 4 ? box[2] : NaN;
}

// Срез 7: ветви старого рисунка частей нет. Снимок с частями и без объектов не
// рисует ни блока части, ни ребра; у помощника нет подписи «без места» — места-части
// у исполнителя больше нет.
function checkNoParts(fixture) {
  const old = Object.assign(JSON.parse(JSON.stringify(fixture)), {
    объекты: [], связи: [],
    части: [{ id: 'channel', имя: 'Канал', механизмов: 1, событий: 1, исходы: { ok: 1 }, доля_ядра: null, последнее: null, сводка: ['проба'] }],
    рёбра: [{ от: 'channel', к: 'map', что: 'разбор', источник: true, событий: 1, последнее: null }],
    внешние: [{ id: 'внешний:владелец', имя: 'Владелец' }],
  });
  const legacy = drawn(old, 1280);
  const partNodes = withAttr(legacy.root, 'data-part').length + withAttr(legacy.root, 'data-edge').length
    + withAttr(legacy.root, 'data-external').length;
  judge(!legacy.error && partNodes === 0, 'снимок с «части» без объектов — ни блока части, ни ребра, ни внешнего',
    legacy.error ? `render бросил: ${legacy.error.message}` : `узлов старого рисунка ${partNodes}`);
  const snap = r5Snapshot(fixture);
  const agents = snap['исполнители'] || [];
  const { root, error } = drawn(snap, 1280);
  const text = allText(root);
  judge(!error && agents.length && !text.includes('без места'),
    `помощники (${agents.length}) без подписи «без места»: места-части у исполнителя нет`,
    error ? `render бросил: ${error.message}` : `исполнителей ${agents.length}, «без места» на странице`);
}

function checkObjects(fixture) {
  const snap = r5Snapshot(fixture);
  const objects = snap['объекты'] || [];
  judge(objects.length === 9 && !('части' in snap),
    'образец круга 5: 9 объектов, ключа «части» нет',
    `объектов ${objects.length}, части ${JSON.stringify(snap['части'])}`);
  // 560 — между телефоном (≤ 480) и узкой сеткой (≤ 600): только здесь судится порог узкой сетки.
  for (const width of [1280, 560, 390]) {
    const { root, error } = drawn(snap, width);
    const blocks = objectBlocks(root);
    judge(!error && blocks.length === 9, `объекты, ширина ${width}: 9 блоков g[data-object] вместо 8 частей`,
      error ? `render бросил: ${error.message}` : `блоков объектов ${blocks.length}, частей ${withAttr(root, 'data-part').length}`);
    const wrongPlace = [];
    const wrongState = [];
    const missing = [];
    const outside = [];
    objects.forEach((obj, i) => {
      const block = objectBlock(root, obj.id);
      if (!block) { missing.push(`${obj.id}: блока нет`); return; }
      const want = width > 600 ? obj['место'] : [Math.floor(i / 2) + 1, (i % 2) + 1];
      const got = [Number(block.getAttribute('data-row')), Number(block.getAttribute('data-col'))];
      if (got[0] !== want[0] || got[1] !== want[1]) wrongPlace.push(`${obj.id} ${got.join(',')} вместо ${want.join(',')}`);
      if (block.getAttribute('data-state') !== obj['состояние']) wrongState.push(`${obj.id} ${block.getAttribute('data-state')}`);
      const view = shownBlock(root, obj.id, width);
      const nodes = view ? texts(view) : [];
      const text = view ? blockText(view) : '';
      const lacks = [obj['имя'], obj['подпись'], ...(obj['строки'] || []).slice(0, 3)].filter((s) => !text.includes(squash(s)));
      if (!nodes.includes(String(obj['число']))) lacks.push(`число ${obj['число']}`);
      if (lacks.length) missing.push(`${obj.id}: нет ${lacks.join(' | ')}`);
      for (const node of [block, view]) {
        const rect = rectOf(node);
        for (const b of node ? textBoxes(node) : []) if (!rect || !boxInside(b, rect)) outside.push(`${obj.id}: «${b.text}»`);
      }
    });
    judge(blocks.length === 9 && wrongPlace.length === 0,
      width > 600 ? 'ширина 1280: место блока — `место` объекта (merge во 2-м ряду, 1-м столбце)'
        : `ширина ${width}: два столбца по порядку круга`,
      wrongPlace.slice(0, 4).join('; ') || 'блоков нет');
    judge(blocks.length === 9 && wrongState.length === 0, `ширина ${width}: data-state блока = состояние объекта`,
      wrongState.slice(0, 4).join('; ') || 'блоков нет');
    judge(blocks.length === 9 && missing.length === 0, `ширина ${width}: в блоке${width <= PHONE_MAX_PX ? ' (телефон — в подробностях по нажатию)' : ''} имя, крупное число, подпись и первые 3 строки`,
      missing.slice(0, 3).join('; ') || 'блоков нет');
    judge(blocks.length === 9 && outside.length === 0, `ширина ${width}: каждый текст блока внутри его рамки`,
      outside.slice(0, 3).join('; ') || 'блоков нет');
    const tasks = shownBlock(root, 'tasks', width);
    judge(tasks && !blockText(tasks).includes('четвёртая строка лишняя'), `ширина ${width}: строк в блоке не больше трёх`,
      tasks ? 'четвёртая строка Задач нарисована' : 'блока tasks нет');
    const badges = withAttr(root, 'data-badge').filter((n) => !withAttr(root, 'data-detail').some((d) => insideOf(n, d)));
    judge(badges.length === 1 && insideOf(badges[0], objectBlock(root, 'owner')) && /ждёт твоей кнопки: 1/.test(blockText(badges[0])),
      `ширина ${width}: плашка data-badge одна — у Владельца, с текстом плашки`,
      `плашек ${badges.length}${badges[0] ? `, текст «${blockText(badges[0])}»` : ''}`);
    const vw = viewWidth(root);
    const wide = blocks.map((b) => [b.getAttribute('data-object'), rectOf(b)]).filter(([, r]) => !r || r.x < 0 || r.x + r.w > vw);
    judge(blocks.length === 9 && vw <= width && wide.length === 0,
      `ширина ${width}: без горизонтальной прокрутки — viewBox ≤ ширины, блоки внутри`,
      `viewBox ширина ${vw}, за краем ${wide.map(([id]) => id).join(', ') || 'нет блоков'}`);
  }
  const { root } = drawn(snap, 1280);
  const release = objectBlock(root, 'release');
  const frame = release && walk(release).find((n) => n.nodeType === 1 && n.localName === 'rect');
  judge(frame && String(frame.getAttribute('stroke')).toLowerCase() === RELEASE_COLOR,
    `состояние release — рамка оранжевая ${RELEASE_COLOR} (спека 1.2)`, frame ? `stroke ${frame.getAttribute('stroke')}` : 'блока release нет');
}

function checkLinks(fixture) {
  const snap = r5Snapshot(fixture);
  const links = snap['связи'] || [];
  const segments = links.reduce((n, l) => n + (l['отрезки'] || []).length, 0);
  // Отрезков 10, а не 9 спеки 1.3: у Тревоги два (machine → shift, fuel → shift) — счёт берётся из образца.
  judge(links.length === 5 && segments === 10, 'образец: 5 связей, 10 отрезков', `связей ${links.length}, отрезков ${segments}`);
  for (const width of [1280, 390]) {
    const { root } = drawn(snap, width);
    const paths = linkPaths(root);
    const ids = new Set(paths.map((p) => p.getAttribute('data-link')));
    judge(paths.length === segments && ids.size === 5, `связи, ширина ${width}: ${segments} путей path[data-link], 5 разных связей`,
      `путей ${paths.length}, связей ${ids.size}`);
    const wrongKind = paths.filter((p) => {
      const link = links.find((l) => l.id === p.getAttribute('data-link'));
      return !link || p.getAttribute('data-kind') !== (link['за_час'] > 0 ? 'live' : 'idle');
    }).map((p) => `${p.getAttribute('data-link')}=${p.getAttribute('data-kind')}`);
    judge(paths.length === segments && wrongKind.length === 0, `ширина ${width}: связь с за_час 0 — idle, иначе live`,
      wrongKind.slice(0, 4).join('; ') || 'путей нет');
    const offEnds = [];
    for (const p of paths) {
      const from = rectOf(objectBlock(root, p.getAttribute('data-from')));
      const to = rectOf(objectBlock(root, p.getAttribute('data-to')));
      const { a, b } = pathEnds(p.getAttribute('d'));
      if (!from || !to || boxDistance(a, from) > END_SLACK_PX || boxDistance(b, to) > END_SLACK_PX + 4) {
        offEnds.push(`${p.getAttribute('data-from')}→${p.getAttribute('data-to')}`);
      }
    }
    judge(paths.length === segments && offEnds.length === 0, `ширина ${width}: концы путей — у блоков своих объектов`,
      offEnds.slice(0, 4).join('; ') || 'путей нет');
    const pairs = new Set(paths.map((p) => `${p.getAttribute('data-link')}:${p.getAttribute('data-from')}>${p.getAttribute('data-to')}`));
    const wantPairs = links.flatMap((l) => (l['отрезки'] || []).map(([f, t]) => `${l.id}:${f}>${t}`));
    const lost = wantPairs.filter((k) => !pairs.has(k));
    judge(paths.length === segments && lost.length === 0, `ширина ${width}: каждый отрезок связи нарисован своим путём`,
      lost.slice(0, 4).join('; ') || 'путей нет');
  }
  const { root } = drawn(snap, 1280);
  // Подпись связи на карте — «имя · за час», одна на живую связь; у тихой подписи нет.
  const labels = withAttr(root, 'data-edge-label').map((g) => squash(blockText(g))).sort();
  const wantLabels = links.filter((l) => l['за_час'] > 0).map((l) => `${l['имя']} · ${l['за_час']}`).sort();
  judge(wantLabels.length > 0 && JSON.stringify(labels) === JSON.stringify(wantLabels),
    'подписи связей: по одной «имя · за час» на живую связь, у тихой нет',
    `подписи ${JSON.stringify(labels)}, ждали ${JSON.stringify(wantLabels)}`);
  judge(!walk(root).some((n) => n.nodeType === 1 && n.hasAttribute('data-toggle')),
    'переключателя «все связи» нет (спека 4)', 'узел data-toggle нарисован');
  const legend = walk(root).find((n) => n.nodeType === 1 && n.getAttribute('data-legend') === 'links');
  const legendTexts = legend ? texts(legend).map(squash).filter(Boolean) : [];
  judge(legend && links.every((l) => legendTexts.includes(l['имя'])) && legendTexts.length === links.length,
    'легенда g[data-legend=links] — пять строк, по имени каждой связи', `легенда ${JSON.stringify(legendTexts)}`);
}

async function checkPulse(fixture) {
  const base = Object.assign(r5Snapshot(fixture), { снято: new Date().toISOString(), устарел: false });
  const at = (s) => new Date(Date.now() + s * 1000).toISOString();
  const event = (s, obj, link) => ({ ts: at(s), src: 'scripts/pre-commit-gate.sh', событие: 'gate.verdict', исход: 'ok',
    журнал: 'gates', task: 'hr.probe', фраза: 'ворота вынесли вердикт', объект: obj, связь: link });
  const next = Object.assign({}, base, { события: (base['события'] || []).concat([event(60, 'checks', 'change'), event(61, null, null)]) });
  const b = browser({ hash: '', loginText: '', reply: (n) => jsonResponse(200, n === 1 ? base : next) });
  await flush();
  await b.runTimers();
  const flashes = withAttr(b.root, 'data-flash');
  const dots = withAttr(b.root, 'data-dot');
  judge(flashes.length === 1 && flashes[0].getAttribute('data-flash') === 'checks',
    'новое событие {объект checks, связь change}: одна вспышка над блоком checks; событие без обоих — без вспышки',
    `вспышек ${flashes.length}: ${flashes.map((f) => f.getAttribute('data-flash')).join(', ')}`);
  const block = rectOf(objectBlock(b.root, 'checks'));
  const glow = flashes[0] && { x: +flashes[0].getAttribute('x'), y: +flashes[0].getAttribute('y'), w: +flashes[0].getAttribute('width'), h: +flashes[0].getAttribute('height') };
  judge(block && glow && Math.abs(glow.x - block.x) < 1 && Math.abs(glow.y - block.y) < 1 && Math.abs(glow.w - block.w) < 1,
    'вспышка — поверх рамки блока checks', `вспышка ${JSON.stringify(glow)}, блок ${JSON.stringify(block)}`);
  const starts = linkPaths(b.root).filter((p) => p.getAttribute('data-link') === 'change').map((p) => pathEnds(p.getAttribute('d')).a);
  const dot = dots[0] && { x: +dots[0].getAttribute('cx'), y: +dots[0].getAttribute('cy') };
  judge(dots.length === 1 && dots[0].getAttribute('data-dot') === 'change' && starts.some((s) => Math.hypot(s.x - dot.x, s.y - dot.y) < 1),
    'одна точка data-dot=change в начале одного из путей связи change (ребро у события null)',
    `точек ${dots.length}, точка ${JSON.stringify(dot)}, начала change ${JSON.stringify(starts)}`);
  await b.runTimers();
  judge(withAttr(b.root, 'data-flash').length === 0 && withAttr(b.root, 'data-dot').length === 0,
    'повтор того же снимка: ts не новее — не мигает', `вспышек ${withAttr(b.root, 'data-flash').length}, точек ${withAttr(b.root, 'data-dot').length}`);
  judge(b.errors.length === 0, 'движение круга 5 — без исключений', b.errors.map((e) => e.message).join('; '));
}

function checkScreenCleanup(fixture) {
  const snap = Object.assign(r5Snapshot(fixture), { события: [] });
  for (const width of [1280, 390]) {
    const { root } = drawn(snap, width);
    const machine = objectBlock(root, 'machine');
    const fuel = objectBlock(root, 'fuel');
    const stray = [...withAttr(root, 'data-load'), ...withAttr(root, 'data-placeless')].filter((n) => !insideOf(n, machine));
    judge(machine && stray.length === 0, `ширина ${width}: нет data-load и data-placeless вне блока Машины (полоса снята)`,
      machine ? `вне Машины: ${stray.map((n) => n.localName).join(', ')}` : 'блока machine нет');
    const strip = walk(root).filter((n) => n.nodeType === 3 && /^(Нагрузка|Места|Токены)\b/.test(n.data))
      .filter((n) => !insideOf(n, machine) && !insideOf(n, fuel)).map((n) => n.data);
    judge(machine && fuel && strip.length === 0, `ширина ${width}: «Нагрузка / Места / Токены» — только внутри Машины и Топлива`,
      strip.slice(0, 3).join(' | ') || 'блоков machine/fuel нет');
    judge(!allText(root).includes('за минуту событий не было'), `ширина ${width}: строки «за минуту событий не было» нет`,
      'строка тишины нарисована');
    const heads = walk(root).filter((n) => n.nodeType === 3 && squash(n.data) === 'Помощники')
      .filter((n) => !objectBlocks(root).some((b) => insideOf(n, b)));
    judge(heads.length === 1 && !texts(root).some((t) => squash(t) === 'Исполнители'),
      `ширина ${width}: под картой заголовок «Помощники», «Исполнители» нет`, `заголовков «Помощники» вне блоков ${heads.length}`);
    const rows = withAttr(root, 'data-agent').filter((n) => n.localName === 'g');
    const first = rows[0];
    judge(first && first.getAttribute('data-agent') === 'shift' && first.getAttribute('data-depth') === '0' && blockText(first).includes('Смена'),
      `ширина ${width}: первая строка дерева — «Смена» (data-agent=shift, глубина 0)`,
      first ? `первая ${first.getAttribute('data-agent')}, глубина ${first.getAttribute('data-depth')}, текст «${blockText(first)}»` : 'строк нет');
    const agents = snap['исполнители'] || [];
    const known = new Set(agents.map((a) => a['вызов']));
    const depthOf = (a) => (known.has(a['родитель']) ? depthOf(agents.find((x) => x['вызов'] === a['родитель'])) + 1 : 1);
    const wrong = agents.filter((a) => {
      const row = rows.find((r) => r.getAttribute('data-agent') === a['вызов']);
      const parent = known.has(a['родитель']) ? a['родитель'] : 'shift';
      return !row || row.getAttribute('data-parent') !== parent || row.getAttribute('data-depth') !== String(depthOf(a));
    }).map((a) => a['вызов']);
    judge(agents.length > 0 && rows.length === agents.length + 1 && wrong.length === 0,
      `ширина ${width}: исполнители без родителя — под Сменой (data-parent=shift, глубина 1), дети — глубже`,
      `строк ${rows.length} при ${agents.length} исполнителях, не так: ${wrong.join(', ')}`);
  }
}

// ── 8. К-8 на рисунке круга 5: вредный текст в каждом поле разметки ────────
// Каждое поле снимка, которое рисунок выводит словами (объект, связь, помощник,
// беда источника), несёт свой <script>. Рисунок обязан донести его текстовым
// узлом: ни одного элемента script, ни innerHTML/insertAdjacentHTML/document.write.
// Проверка «текст дошёл» ловит и «очистку», которая молча выбрасывает строку.
const hostile = (where) => `<script>alert("${where}")</script>`;

function hostileSnapshot(fixture) {
  const snap = r5Snapshot(fixture);
  const shown = [];
  const put = (obj, key, where) => { obj[key] = hostile(where); shown.push(where); };
  for (const obj of snap['объекты'] || []) {
    put(obj, 'имя', `${obj.id}.имя`);
    put(obj, 'подпись', `${obj.id}.подпись`);
    obj['строки'] = [hostile(`${obj.id}.строка`)];
    shown.push(`${obj.id}.строка`);
  }
  const owner = (snap['объекты'] || []).find((o) => o.id === 'owner');
  if (owner) put(owner, 'плашка', 'owner.плашка');
  const machine = (snap['объекты'] || []).find((o) => o.id === 'machine');
  if (machine) put(machine, 'число', 'machine.число');
  for (const link of snap['связи'] || []) put(link, 'имя', `${link.id}.имя`);
  const agents = snap['исполнители'] || [];
  if (agents[0]) { agents[0]['задача'] = XSS; shown.push('исполнитель.задача'); }
  if (agents[1]) { put(agents[1], 'тип', 'исполнитель.тип'); put(agents[1], 'модель', 'исполнитель.модель'); }
  // Название и этап помощника рисунок пока не выводит: судится только «не исполнилось».
  for (const a of agents) { a['название'] = hostile('исполнитель.название'); a['этап'] = hostile('исполнитель.этап'); }
  snap['источники'] = [{ имя: hostile('источник.имя'), возраст_с: null, беда: hostile('источник.беда') }];
  shown.push('источник.имя', 'источник.беда');
  return { snap, shown };
}

function checkHostileText(fixture) {
  const { snap, shown } = hostileSnapshot(fixture);
  judge(shown.length >= 9 * 3 + 5 + 3, `К-8: вредный текст разложен по ${shown.length} полям снимка`,
    `полей ${shown.length} — образец без объектов, связей или помощников`);
  for (const width of [1280, 390]) {
    const r = drawn(snap, width);
    judge(!r.error, `К-8, ширина ${width}: render с <script> во всех полях не бросает`, r.error && r.error.message);
    judge(r.doc.violations.length === 0, `К-8, ширина ${width}: render не трогает innerHTML/insertAdjacentHTML/document.write`,
      r.doc.violations.join(', '));
    judge(scriptsCreated(r.doc) === 0 && r.root.getElementsByTagName('script').length === 0,
      `БОЛЬНОЙ К-8, ширина ${width}: <script> в полях объектов, связей и помощников — элементов script 0`,
      `создано script: ${scriptsCreated(r.doc)}`);
  }
  // На 1280 строки не переносятся: каждая метка обязана прийти текстом целиком.
  const wide = drawn(snap, 1280);
  const all = texts(wide.root).join('\n');
  const lost = shown.filter((where) => !(where === 'исполнитель.задача' ? all.includes(XSS) : all.includes(hostile(where))));
  judge(!wide.error && lost.length === 0,
    `К-8: <script> каждого из ${shown.length} полей (объекты, плашка, число, связи, помощник, беда) — в DOM текстовым узлом`,
    `не дошли текстом: ${lost.slice(0, 6).join(', ')}${lost.length > 6 ? ` и ещё ${lost.length - 6}` : ''}`);
  judge(texts(wide.root).some((t) => t.includes(XSS)),
    'задача помощника <script>alert(1)</script> пришла в DOM текстовым узлом (К-8)', 'текстового узла с этой строкой нет');
}

// ── 8а. Перерисовка, помощники, длинные строки, связи на объектах круга 5 ──
function checkRedraw(fixture) {
  const snap = r5Snapshot(fixture);
  const r = drawn(snap, 1280);
  let again = null;
  try { lib.render(r.doc, r.root, snap, Date.parse(snap['снято'])); } catch (e) { again = e; }
  const agents = (snap['исполнители'] || []).length + 1;
  // Холст — svg без data-figure: вложенные фигуры объектов холстом не считаются.
  const canvases = [...r.root.getElementsByTagName('svg')].filter((n) => !n.hasAttribute('data-figure')).length;
  judge(!again && objectBlocks(r.root).length === 9 && withAttr(r.root, 'data-agent').length === agents && canvases === 1,
    `повторный render на том же корне не плодит блоки: 9 объектов, ${agents} строк помощников, один холст svg`,
    again ? again.message : `объектов ${objectBlocks(r.root).length}, строк ${withAttr(r.root, 'data-agent').length}, холстов ${canvases}`);
}

// Время — местное время зрителя: снимок несёт смещение сборщика, и срез строки
// показал бы чужие часы.
function pad2(n) { return String(n).padStart(2, '0'); }
function localTime(iso) {
  const d = new Date(Date.parse(iso));
  return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
}
function isoBefore(iso, seconds) { return new Date(Date.parse(iso) - seconds * 1000).toISOString(); }

function checkHeader(fixture) {
  const snap = r5Snapshot(fixture);
  // Снимок в UTC: на машине не в UTC срез строки даст чужие часы и покраснеет.
  const shot = new Date(Date.parse(snap['снято'])).toISOString();
  snap['снято'] = shot;
  const clean = drawn(Object.assign({}, snap, { источники: [] }), 1280);
  judge(allText(clean.root).includes(`снимок ${localTime(shot)}`), `время снимка «снимок ${localTime(shot)}» — местным временем зрителя`,
    'времени снимка нет');
  judge(withAttr(clean.root, 'data-trouble').length === 0, 'источники без беды — значка data-trouble нет', 'значок есть');
  const sick = Object.assign({}, snap, { источники: [{ имя: 'tokens-2026-11', возраст_с: null, беда: 'нет файла' }] });
  const icon = withAttr(drawn(sick, 1280).root, 'data-trouble')[0];
  const tip = icon && walk(icon).find((n) => n.nodeType === 1 && n.localName === 'title');
  judge(icon && tip && tip.textContent.includes('tokens-2026-11: нет файла'),
    'беда источника — значок data-trouble, в подсказке «tokens-2026-11: нет файла»', icon ? `подсказка ${tip && tip.textContent}` : 'значка нет');
}

function checkAgentRows(fixture) {
  const snap = r5Snapshot(fixture);
  const shot = snap['снято'];
  const agents = snap['исполнители'] || [];
  if (agents.length < 2) { pathBad('в образце меньше двух помощников — возраст не судится'); return; }
  agents.forEach((a) => { a['с'] = isoBefore(shot, 12 * 60); });
  agents[0]['с'] = isoBefore(shot, 95 * 60);
  const rows = withAttr(drawn(snap, 1280).root, 'data-agent');
  const byId = (id) => rows.find((n) => n.getAttribute('data-agent') === id);
  const first = byId(agents[0]['вызов']);
  const second = byId(agents[1]['вызов']);
  judge(first && second && allText(first).includes('1 ч 35 мин') && allText(second).includes('12 мин'),
    'у помощника возраст: «1 ч 35 мин», «12 мин»', `строки ${JSON.stringify([first, second].map((n) => n && allText(n)))}`);
  // Телефон: по имени задачи владелец узнаёт помощника — оно целиком, без «…».
  const phone = r5Snapshot(fixture);
  const lead = (phone['исполнители'] || [])[0];
  lead['родитель'] = null;
  lead['задача'] = 'x.long-task-name-that-must-fit-a-phone-row-1';
  const node = withAttr(drawn(phone, 390).root, 'data-agent').find((n) => n.getAttribute('data-agent') === lead['вызов']);
  judge(node && allText(node).includes(lead['задача']), 'ширина 390: имя задачи помощника (44 знака) целиком, без «…»',
    `строка ${JSON.stringify(node && allText(node))}`);
}

const PHONE_PX = 390;
// Телефон: корень не шире этого — блок несёт главное, остальное — в подробностях по нажатию.
const PHONE_MAX_PX = 480;
function tap(node) { node.dispatchEvent({ type: 'click', preventDefault() {}, stopPropagation() {} }); }
const detailNode = (root, id) => withAttr(root, 'data-detail').find((n) => n.localName === 'g' && n.getAttribute('data-detail') === id) || null;
// Подробности блока: нажатие по блоку; уже открытые не нажимаются второй раз (второе нажатие их закрывает).
function detailOf(root, id) {
  if (!detailNode(root, id) && objectBlock(root, id)) tap(objectBlock(root, id));
  return detailNode(root, id);
}
const shownBlock = (root, id, width) => (width <= PHONE_MAX_PX ? detailOf(root, id) : objectBlock(root, id));
function lineBoxes(block) {
  return walk(block).filter((n) => n.nodeType === 3 && n.data.trim()).map((n) => {
    const host = n.parentNode;
    return { text: n.data, x: Number(host.getAttribute('x')), y: Number(host.getAttribute('y')), anchor: host.getAttribute('text-anchor') };
  });
}
function boxesOutside(block) {
  const r = rectOf(block);
  return lineBoxes(block).filter((b) => {
    const left = b.anchor === 'end' ? b.x - b.text.length * CHAR_PX : b.anchor === 'middle' ? b.x - b.text.length * CHAR_PX / 2 : b.x;
    return !(Number.isFinite(b.x) && Number.isFinite(b.y) && r && left >= r.x && left + b.text.length * CHAR_PX <= r.x + r.w + 0.5
      && b.y > r.y && b.y <= r.y + r.h);
  });
}

function checkLongRows(fixture) {
  const snap = r5Snapshot(fixture);
  const longLine = 'Живая карта человеческими словами для владельца харнеса — пробы, opus';
  const longWord = 'hr.limit-switch-without-model-every-copy-and-each-project-too';
  const helpers = snap['объекты'].find((o) => o.id === 'helpers');
  helpers['строки'] = [longLine, `${longWord} — код, haiku`];
  const ph = drawn(snap, PHONE_PX);
  judge(!ph.error, `длинные строки: render на ${PHONE_PX} px не бросает`, ph.error && ph.error.message);
  const block = shownBlock(ph.root, 'helpers', PHONE_PX);
  const text = block ? blockText(block) : '';
  judge(block && text.includes(squash(longLine)) && !text.includes('…'),
    `ширина ${PHONE_PX}: длинная строка объекта целиком, без «…»`, `текст ${JSON.stringify(text.slice(0, 160))}`);
  const boxes = block ? lineBoxes(block) : [];
  const words = longLine.split(' ');
  const carriers = boxes.filter((b) => words.some((w) => w.length > 3 && b.text.includes(w)));
  judge(carriers.length >= 2, `ширина ${PHONE_PX}: строка ${longLine.length} знаков разбита на ≥ 2 строки`, `строк с её словами ${carriers.length}`);
  const joined = boxes.map((b) => b.text.trim()).join('');
  judge(block && joined.includes(longWord), `ширина ${PHONE_PX}: слово ${longWord.length} знаков целиком, кусками по знакам`,
    `строки ${JSON.stringify(boxes.map((b) => b.text))}`);
  const outside = block ? boxesOutside(block) : [];
  judge(block && boxes.length && outside.length === 0, `ширина ${PHONE_PX}: каждая строка выросшего блока внутри его рамки`,
    `за рамкой ${JSON.stringify(outside.slice(0, 3).map((b) => [b.text, b.x, b.y]))}, рамка ${JSON.stringify(rectOf(block))}`);
  const rects = objectBlocks(ph.root).map(rectOf);
  const overlap = rects.some((a, i) => rects.some((b, j) => j > i && a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h));
  judge(rects.length === 9 && !overlap, `ширина ${PHONE_PX}: выросший блок не наезжает на соседей`, 'рамки объектов пересекаются');
}

// Путь d → ломаная: L/H/V как есть, кривые Q/C/A — выборкой по 16 точек.
function polyline(d) {
  const tokens = String(d).match(/[MLHVQCAZmlhvqcaz]|-?\d*\.?\d+(?:e-?\d+)?/g) || [];
  const segs = [];
  let i = 0;
  let cmd = '';
  let cur = { x: 0, y: 0 };
  let start = cur;
  const num = () => Number(tokens[i++]);
  const push = (p, kind) => { segs.push({ kind, a: cur, b: p }); cur = p; };
  while (i < tokens.length) {
    if (/[A-Za-z]/.test(tokens[i])) cmd = tokens[i++];
    const rel = cmd === cmd.toLowerCase();
    const off = (p) => (rel ? { x: cur.x + p.x, y: cur.y + p.y } : p);
    const C = cmd.toUpperCase();
    if (C === 'M') { const p = off({ x: num(), y: num() }); cur = p; start = p; cmd = rel ? 'l' : 'L'; }
    else if (C === 'L') push(off({ x: num(), y: num() }), 'line');
    else if (C === 'H') { const x = num(); push({ x: rel ? cur.x + x : x, y: cur.y }, 'line'); }
    else if (C === 'V') { const y = num(); push({ x: cur.x, y: rel ? cur.y + y : y }, 'line'); }
    else if (C === 'Q' || C === 'C') {
      const n = C === 'Q' ? 2 : 3;
      const ctrl = [];
      for (let k = 0; k < n; k += 1) ctrl.push(off({ x: num(), y: num() }));
      const p0 = cur;
      const chord = Math.hypot(ctrl[n - 1].x - p0.x, ctrl[n - 1].y - p0.y);
      for (let t = 1; t <= 16; t += 1) {
        const u = t / 16;
        const at = (a, b) => ({ x: a.x + (b.x - a.x) * u, y: a.y + (b.y - a.y) * u });
        let layer = [p0, ...ctrl];
        while (layer.length > 1) layer = layer.slice(1).map((p, k) => at(layer[k], p));
        segs.push({ kind: 'curve', a: cur, b: layer[0], chord });
        cur = layer[0];
      }
    } else if (C === 'A') {
      i += 5;
      const p0 = cur;
      const p = off({ x: num(), y: num() });
      segs.push({ kind: 'curve', a: p0, b: p, chord: Math.hypot(p.x - p0.x, p.y - p0.y) });
      cur = p;
    } else if (C === 'Z') push(start, 'line');
    else break;
  }
  return segs;
}
function pointAt(segs, dist) {
  let left = dist;
  for (const g of segs) {
    const len = Math.hypot(g.b.x - g.a.x, g.b.y - g.a.y);
    if (left <= len && len > 0) return { x: g.a.x + (g.b.x - g.a.x) * left / len, y: g.a.y + (g.b.y - g.a.y) * left / len };
    left -= len;
  }
  return segs.length ? segs[segs.length - 1].b : null;
}
// Не меньше 50 точек по длине пути, без поля у концов.
function samples(segs) {
  const total = segs.reduce((s, g) => s + Math.hypot(g.b.x - g.a.x, g.b.y - g.a.y), 0);
  const n = Math.max(50, Math.ceil(total / 4));
  const out = [];
  for (let k = 0; k <= n; k += 1) {
    const dist = total * k / n;
    if (dist >= END_SLACK_PX && dist <= total - END_SLACK_PX) out.push(pointAt(segs, dist));
  }
  return out;
}
function strictlyInside(p, r) { return p.x > r.x + 1 && p.x < r.x + r.w - 1 && p.y > r.y + 1 && p.y < r.y + r.h - 1; }
const overlaps = (a, r) => a.x < r.x + r.w && a.x + a.w > r.x && a.y < r.y + r.h && a.y + a.h > r.y;

function routeFaults(p, rects) {
  const own = [p.getAttribute('data-from'), p.getAttribute('data-to')];
  const name = own.join('→');
  const segs = polyline(p.getAttribute('d'));
  const hit = samples(segs).map((pt) => [...rects].find(([id, r]) => !own.includes(id) && r && strictlyInside(pt, r))).find(Boolean);
  const { a, b } = pathEnds(p.getAttribute('d'));
  const from = rects.get(own[0]);
  const to = rects.get(own[1]);
  return {
    through: hit ? `${name} сквозь ${hit[0]}` : null,
    buried: (from && strictlyInside(a, from)) || (to && strictlyInside(b, to)) ? name : null,
  };
}

function checkLinkRoutes(fixture) {
  const snap = r5Snapshot(fixture);
  for (const width of [1280, PHONE_PX]) {
    const { root } = drawn(snap, width);
    const rects = new Map(objectBlocks(root).map((b) => [b.getAttribute('data-object'), rectOf(b)]));
    const paths = linkPaths(root);
    const svg = root.getElementsByTagName('svg')[0];
    const markers = new Set(svg ? walk(svg).filter((n) => n.nodeType === 1 && n.localName === 'marker').map((n) => n.getAttribute('id')) : []);
    const noArrow = paths.filter((p) => { const m = /^url\(#(.+)\)$/.exec(p.getAttribute('marker-end') || ''); return !m || !markers.has(m[1]); });
    judge(paths.length >= 10 && noArrow.length === 0, `связи, ширина ${width}: у каждого пути стрелка — marker-end на свой <marker>`,
      `путей ${paths.length}, без стрелки ${noArrow.length}`);
    const faults = paths.map((p) => routeFaults(p, rects));
    const list = (key) => faults.map((f) => f[key]).filter(Boolean);
    const few = `путей ${paths.length}, ждали ≥ 10`;
    judge(paths.length >= 10 && list('through').length === 0, `связи, ширина ${width}: ни один путь не идёт сквозь чужой блок`,
      paths.length < 10 ? few : list('through').slice(0, 4).join('; '));
    judge(paths.length >= 10 && list('buried').length === 0, `связи, ширина ${width}: концы путей на краю блоков, не под ними`,
      paths.length < 10 ? few : `под блоком: ${list('buried').slice(0, 4).join('; ')}`);
    const blocks = [...rects.values()].filter(Boolean);
    const labels = withAttr(root, 'data-edge-label');
    const onBlock = labels.flatMap(textBoxes).filter((b) => blocks.some((r) => overlaps(b, r)));
    judge(labels.length > 0 && onBlock.length === 0, `связи, ширина ${width}: подпись связи не ложится на блок объекта`,
      onBlock.map((b) => b.text).slice(0, 3).join('; ') || 'подписей нет');
    const legend = walk(root).find((n) => n.nodeType === 1 && n.getAttribute('data-legend') === 'links');
    judge(legend && textBoxes(legend).every((b) => !blocks.some((r) => overlaps(b, r))), `связи, ширина ${width}: легенда не ложится на блоки`,
      legend ? 'строка легенды на блоке' : 'легенды нет');
  }
}

// ── 9. Срез 8: карта по образцу (словарь-объектов.png, спека-круг5 §1.2–1.3) ──
// Контракт рисунка среза 8 (данные, по которым судит проба):
//   связь          цвет, знак, пунктир — из снимка (`связи[].цвет|знак|пунктир`, таблица
//                  live-map.yaml); живой путь — stroke = цвет, стрелка marker-end — того же
//                  цвета; путь с пунктир — stroke-dasharray, без — нет;
//   знак связи     g[data-link-sign=<id>] на карте у каждой живой связи (вне блоков) и в
//                  каждой строке легенды; в нём узел с fill или stroke = цвет; точка
//                  circle[data-dot] — цвета своей связи; в легенде линия stroke = цвет;
//   путь           соседи по сетке (общий край) — один прямой отрезок «M … L …»; прочие —
//                  не больше двух команд рисования (один излом), сквозь чужой блок нельзя;
//   фигура         svg[data-figure=<знак>] внутри блока, x/y/width/height в рамке, в ней
//                  фигура (path|circle|rect|polygon|ellipse|line); на 1280 — не меньше 40×40;
//   задачи         g[data-column=plan|wip|test|done] в блоке tasks, текст несёт число
//                  колонки из внутри.статусы, первая rect — рамка колонки; на 1280 — в ряд
//                  слева направо в этом порядке;
//   помощники      g[data-helper=<вызов>] data-parent=<родитель> в блоке helpers — по узлу
//                  на каждый внутри.дерево; ребёнок ниже родителя; в узле этап и модель;
//   машина         rect[data-load-track] и rect[data-load-fill] (доля = нагрузка/ядер, ≤ 1);
//                  [data-seat] на каждое место, data-busy="1" у занятых; [data-watch] на
//                  каждого сторожа, data-silent="1" у молчащих;
//   топливо        [data-gauge] data-value = внутри.доля, в нём path[data-gauge-fill].
const R8_LINKS = {
  word: { цвет: '#3b82f6', знак: 'конверт', пунктир: false },
  order: { цвет: '#7c5cff', знак: 'карточка', пунктир: false },
  change: { цвет: '#22c55e', знак: 'квадрат', пунктир: false },
  version: { цвет: '#ff5a1f', знак: 'коробка', пунктир: false },
  alarm: { цвет: '#ef4444', знак: 'молния', пунктир: true },
};
const R8_STATUSES = { plan: 12, wip: 4, test: 7, done: 1, беклог: 30, прочее: 0 };
const R8_TREE = [
  { вызов: 'toolu_r8a', родитель: 'shift', этап: 'пробы', модель: 'opus' },
  { вызов: 'toolu_r8b', родитель: 'toolu_r8a', этап: 'код', модель: 'sonnet' },
  { вызов: 'toolu_r8c', родитель: 'toolu_r8a', этап: 'ревью', модель: 'opus' },
];
const R8_MACHINE = { нагрузка: 6.8, ядер: 8, места: { занято: 4, всего: 6 },
  сторожа: { живы: 36, молчат: ['sentinel'] }, runner: { идёт: 0, состояние: 'выключен', причина: null } };
const R8_FUEL = { доля: 39, окно: '7 дн', сброс: '2026-12-02T18:00:00+05:00', аккаунт: 'sample-34' };
const FIGURE_MIN_PX = 40;
const SHAPES = new Set(['path', 'circle', 'rect', 'polygon', 'ellipse', 'line', 'polyline']);

function r8Snapshot(fixture) {
  const snap = r5Snapshot(fixture);
  for (const link of snap['связи'] || []) Object.assign(link, R8_LINKS[link.id] || {});
  const inside = { tasks: { статусы: R8_STATUSES }, helpers: { дерево: R8_TREE }, machine: R8_MACHINE, fuel: R8_FUEL };
  for (const obj of snap['объекты'] || []) {
    if (inside[obj.id]) obj['внутри'] = JSON.parse(JSON.stringify(inside[obj.id]));
  }
  snap['объекты'].find((o) => o.id === 'machine')['число'] = '6,8 из 8';
  return snap;
}
const lower = (v) => String(v || '').toLowerCase();
const paints = (node, colour) => walk(node).some((n) => n.nodeType === 1
  && (lower(n.getAttribute('fill')) === colour || lower(n.getAttribute('stroke')) === colour));
const svgOf = (root) => root.getElementsByTagName('svg')[0];
const legendOf = (root) => walk(root).find((n) => n.nodeType === 1 && n.getAttribute('data-legend') === 'links');

function checkR8LinkColours(fixture) {
  const snap = r8Snapshot(fixture);
  const links = snap['связи'] || [];
  const { root, error } = drawn(snap, 1280);
  const paths = linkPaths(root);
  const live = links.filter((l) => l['за_час'] > 0);
  const wrong = paths.filter((p) => p.getAttribute('data-kind') === 'live')
    .filter((p) => lower(p.getAttribute('stroke')) !== R8_LINKS[p.getAttribute('data-link')].цвет)
    .map((p) => `${p.getAttribute('data-link')}=${p.getAttribute('stroke')}`);
  const liveStrokes = new Set(paths.filter((p) => p.getAttribute('data-kind') === 'live').map((p) => lower(p.getAttribute('stroke'))));
  judge(!error && live.length >= 3 && wrong.length === 0 && liveStrokes.size === live.length,
    `срез 8, связи: у живой связи свой цвет из данных — ${live.length} живых, ${live.length} разных stroke (спека 1.3)`,
    error ? `render бросил: ${error.message}` : `не свой цвет: ${wrong.slice(0, 4).join('; ')}; разных ${liveStrokes.size}`);
  const markers = new Map(walk(svgOf(root) || root).filter((n) => n.nodeType === 1 && n.localName === 'marker').map((m) => [m.getAttribute('id'), m]));
  const badArrow = paths.filter((p) => p.getAttribute('data-kind') === 'live').filter((p) => {
    const m = /^url\(#(.+)\)$/.exec(p.getAttribute('marker-end') || '');
    return !m || !markers.has(m[1]) || !paints(markers.get(m[1]), R8_LINKS[p.getAttribute('data-link')].цвет);
  }).map((p) => p.getAttribute('data-link'));
  judge(paths.length && badArrow.length === 0, 'срез 8, связи: наконечник живой стрелки — цвета своей связи',
    `чужой наконечник: ${[...new Set(badArrow)].join(', ') || 'путей нет'}`);
  const dashWrong = paths.filter((p) => Boolean(p.getAttribute('stroke-dasharray')) !== R8_LINKS[p.getAttribute('data-link')].пунктир)
    .map((p) => `${p.getAttribute('data-link')}:${p.getAttribute('stroke-dasharray') || 'сплошная'}`);
  judge(paths.length && dashWrong.length === 0, 'срез 8, связи: пунктир только у Тревоги (stroke-dasharray по полю «пунктир»)',
    dashWrong.slice(0, 4).join('; ') || 'путей нет');
  const legend = legendOf(root);
  const blocks = objectBlocks(root);
  const signs = withAttr(root, 'data-link-sign').filter((n) => !(legend && insideOf(n, legend)) && !blocks.some((b) => insideOf(n, b)));
  const noSign = live.filter((l) => !signs.some((n) => n.getAttribute('data-link-sign') === l.id && paints(n, R8_LINKS[l.id].цвет)))
    .map((l) => l.id);
  judge(live.length && noSign.length === 0, 'срез 8, знаки: на карте у каждой живой связи g[data-link-sign] её цвета (конверт, карточка, квадрат)',
    `без знака: ${noSign.join(', ')}`);
  const legendLack = links.filter((l) => !legend
    || !walk(legend).some((n) => n.nodeType === 1 && n.localName === 'line' && lower(n.getAttribute('stroke')) === R8_LINKS[l.id].цвет)
    || !withAttr(legend, 'data-link-sign').some((n) => n.getAttribute('data-link-sign') === l.id && paints(n, R8_LINKS[l.id].цвет)))
    .map((l) => l.id);
  judge(legend && legendLack.length === 0, 'срез 8, легенда: у каждой из 5 связей линия её цвета и её знак data-link-sign',
    legend ? `без цвета или знака: ${legendLack.join(', ')}` : 'легенды нет');
}

async function checkR8DotColour(fixture) {
  const base = Object.assign(r8Snapshot(fixture), { снято: new Date().toISOString(), устарел: false });
  const event = { ts: new Date(Date.now() + 60000).toISOString(), src: 'scripts/tg_send.sh', событие: 'tg.sent', исход: 'ok',
    журнал: 'tg_out', task: 'hr.probe', фраза: 'отправлено владельцу', объект: 'owner', связь: 'word' };
  const next = Object.assign({}, base, { события: (base['события'] || []).concat([event]) });
  const b = browser({ hash: '', loginText: '', reply: (n) => jsonResponse(200, n === 1 ? base : next) });
  await flush();
  await b.runTimers();
  const dot = withAttr(b.root, 'data-dot').find((n) => n.getAttribute('data-dot') === 'word');
  judge(dot && paints(dot, R8_LINKS.word.цвет), `срез 8: точка по Слову — цвета Слова ${R8_LINKS.word.цвет}, не общая зелёная`,
    dot ? `fill ${dot.getAttribute('fill')}` : 'точки data-dot=word нет');
}

// Соседи — блоки с общим краем: тот же ряд и соседний столбец или наоборот.
function neighbours(root, from, to) {
  const at = (id) => { const b = objectBlock(root, id); return b && [Number(b.getAttribute('data-row')), Number(b.getAttribute('data-col'))]; };
  const a = at(from);
  const b = at(to);
  return Boolean(a && b && Math.abs(a[0] - b[0]) + Math.abs(a[1] - b[1]) === 1);
}

function checkR8Straight(fixture) {
  const snap = r8Snapshot(fixture);
  for (const width of [1280, PHONE_PX]) {
    const { root } = drawn(snap, width);
    const paths = linkPaths(root);
    const bent = [];
    const crooked = [];
    for (const p of paths) {
      const d = String(p.getAttribute('d'));
      const cmds = d.match(/[LHVQCASTlhvqcast]/g) || [];
      const name = `${p.getAttribute('data-from')}→${p.getAttribute('data-to')}`;
      if (neighbours(root, p.getAttribute('data-from'), p.getAttribute('data-to'))) {
        if (cmds.length !== 1 || cmds[0] !== 'L') bent.push(`${name} (${cmds.join('')})`);
        continue;
      }
      // Косой отрезок не соседей режет карту через середину: путь идёт по проходам сетки.
      const pts = (d.match(/-?[\d.]+ -?[\d.]+/g) || []).map((s) => s.split(' ').map(Number));
      const slant = pts.slice(1).filter((q, i) => Math.abs(q[0] - pts[i][0]) > 0.5 && Math.abs(q[1] - pts[i][1]) > 0.5);
      if (slant.length || cmds.length > 4) crooked.push(`${p.getAttribute('data-link')} ${name} (${cmds.length} команд, косых ${slant.length})`);
    }
    judge(paths.length >= 10 && bent.length === 0, `срез 8, ширина ${width}: связь соседей — один прямой отрезок от блока к блоку`,
      paths.length < 10 ? `путей ${paths.length}` : `ломаные у соседей: ${bent.slice(0, 4).join('; ')}`);
    judge(paths.length >= 10 && crooked.length === 0,
      `срез 9, ширина ${width}: связь не соседей (Тревога, Версия) — ломаная по проходам сетки: отрезки только по осям, изломов не больше трёх`,
      paths.length < 10 ? `путей ${paths.length}` : `косые: ${crooked.slice(0, 4).join('; ')}`);
  }
}

function checkR8Figures(fixture) {
  const snap = r8Snapshot(fixture);
  for (const width of [1280, PHONE_PX]) {
    const { root } = drawn(snap, width);
    const bad = [];
    for (const obj of snap['объекты'] || []) {
      const block = objectBlock(root, obj.id);
      const figures = block ? withAttr(block, 'data-figure').filter((n) => n.localName === 'svg') : [];
      const fig = figures[0];
      const r = rectOf(block);
      const box = fig && { x: +fig.getAttribute('x'), y: +fig.getAttribute('y'), w: +fig.getAttribute('width'), h: +fig.getAttribute('height') };
      const drawnShape = fig && walk(fig).some((n) => n.nodeType === 1 && n !== fig && SHAPES.has(n.localName));
      if (figures.length !== 1) bad.push(`${obj.id}: фигур ${figures.length}`);
      else if (fig.getAttribute('data-figure') !== obj['знак']) bad.push(`${obj.id}: фигура ${fig.getAttribute('data-figure')}, знак ${obj['знак']}`);
      else if (!drawnShape) bad.push(`${obj.id}: в фигуре нет path/circle/rect`);
      else if (!r || !boxInside(box, r)) bad.push(`${obj.id}: фигура вне рамки`);
      else if (width > 600 && (box.w < FIGURE_MIN_PX || box.h < FIGURE_MIN_PX)) bad.push(`${obj.id}: ${box.w}×${box.h}`);
    }
    judge(bad.length === 0, `срез 8, ширина ${width}: у каждого объекта крупная фигура svg[data-figure=знак] в рамке${width > 600 ? ` (≥ ${FIGURE_MIN_PX}×${FIGURE_MIN_PX})` : ''}`,
      bad.slice(0, 4).join('; '));
  }
}

const R8_COLUMNS = ['plan', 'wip', 'test', 'done'];
function checkR8TaskColumns(fixture) {
  const snap = r8Snapshot(fixture);
  for (const width of [1280, PHONE_PX]) {
    const { root } = drawn(snap, width);
    const block = shownBlock(root, 'tasks', width);
    const cols = block ? withAttr(block, 'data-column') : [];
    const got = cols.map((c) => c.getAttribute('data-column'));
    const lacks = R8_COLUMNS.filter((k) => {
      const c = cols.find((n) => n.getAttribute('data-column') === k);
      return !c || !texts(c).map(squash).includes(String(R8_STATUSES[k]));
    });
    judge(block && cols.length === 4 && lacks.length === 0,
      `срез 8, ширина ${width}: в Задачах колонки plan, wip, test, done с числом из внутри.статусы`,
      `колонки ${JSON.stringify(got)}, без своего числа: ${lacks.join(', ')}`);
    if (width <= 600) continue;
    const xs = R8_COLUMNS.map((k) => rectOf(cols.find((n) => n.getAttribute('data-column') === k)));
    const inRow = xs.every(Boolean) && xs.every((r, i) => i === 0 || (r.x > xs[i - 1].x && Math.abs(r.y - xs[0].y) < 1));
    judge(inRow, 'срез 8, ширина 1280: колонки Задач в ряд слева направо — план, в работе, ждут, готово',
      `рамки колонок ${JSON.stringify(xs)}`);
  }
}

function checkR8HelperTree(fixture) {
  const snap = r8Snapshot(fixture);
  for (const width of [1280, PHONE_PX]) {
    const { root } = drawn(snap, width);
    const block = shownBlock(root, 'helpers', width);
    const nodes = block ? withAttr(block, 'data-helper') : [];
    const byId = new Map(nodes.map((n) => [n.getAttribute('data-helper'), n]));
    const topOf = (n) => Math.min(...walk(n).filter((x) => x.nodeType === 1 && x.hasAttribute('y')).map((x) => +x.getAttribute('y')));
    const wrong = R8_TREE.filter((t) => {
      const n = byId.get(t['вызов']);
      if (!n || n.getAttribute('data-parent') !== t['родитель']) return true;
      const text = blockText(n);
      if (!text.includes(t['этап']) || !text.includes(t['модель'])) return true;
      const parent = byId.get(t['родитель']);
      return parent && !(topOf(n) > topOf(parent));
    }).map((t) => t['вызов']);
    judge(block && nodes.length === R8_TREE.length && wrong.length === 0,
      `срез 8, ширина ${width}: в блоке Помощников дерево — ${R8_TREE.length} узла g[data-helper], ребёнок ниже родителя, этап и модель`,
      `узлов ${nodes.length}, не так: ${wrong.join(', ')}`);
  }
}

function checkR8MachineFuel(fixture) {
  const snap = r8Snapshot(fixture);
  for (const width of [1280, PHONE_PX]) {
    const { root } = drawn(snap, width);
    const machine = shownBlock(root, 'machine', width);
    const one = (attr) => (machine ? withAttr(machine, attr)[0] : null);
    const track = rectOf(one('data-load-track'));
    const fill = rectOf(one('data-load-fill'));
    const want = Math.min(R8_MACHINE.нагрузка / R8_MACHINE.ядер, 1);
    judge(track && fill && track.w > 0 && Math.abs(fill.w / track.w - want) <= 0.02,
      `срез 8, ширина ${width}: в Машине полоса нагрузки — заливка ${want.toFixed(2)} дорожки (6,8 из 8)`,
      track && fill ? `доля ${(fill.w / track.w).toFixed(2)}` : 'полосы data-load-track/data-load-fill нет');
    const seats = machine ? withAttr(machine, 'data-seat') : [];
    const busy = seats.filter((n) => n.getAttribute('data-busy') === '1');
    judge(seats.length === R8_MACHINE.места.всего && busy.length === R8_MACHINE.места.занято,
      `срез 8, ширина ${width}: в Машине места — ${R8_MACHINE.места.всего} клеток data-seat, занятых ${R8_MACHINE.места.занято}`,
      `клеток ${seats.length}, занятых ${busy.length}`);
    const watch = machine ? withAttr(machine, 'data-watch') : [];
    const silent = watch.filter((n) => n.getAttribute('data-silent') === '1');
    const all = R8_MACHINE.сторожа.живы + R8_MACHINE.сторожа.молчат.length;
    judge(watch.length === all && silent.length === 1 && silent[0].getAttribute('data-watch') === 'sentinel',
      `срез 8, ширина ${width}: в Машине точки сторожей — ${all} data-watch, молчит одна (sentinel)`,
      `точек ${watch.length}, молчащих ${silent.map((n) => n.getAttribute('data-watch')).join(', ') || 0}`);
    const fuel = shownBlock(root, 'fuel', width);
    const gauge = fuel ? withAttr(fuel, 'data-gauge')[0] : null;
    const arc = gauge && withAttr(gauge, 'data-gauge-fill').find((n) => n.localName === 'path');
    judge(gauge && Number(gauge.getAttribute('data-value')) === R8_FUEL.доля && arc,
      `срез 8, ширина ${width}: в Топливе шкала data-gauge = ${R8_FUEL.доля} с дугой path[data-gauge-fill]`,
      gauge ? `data-value ${gauge.getAttribute('data-value')}, дуга ${Boolean(arc)}` : 'шкалы нет');
  }
}

// ── 10. Срез 10: телефон, положение экрана, стрелки, аккаунты Топлива ────
// Контракт среза 10 (данные, по которым судит проба):
//   перерисовка    не читает ширину пустого корня (страница не сжимается, прокрутка цела);
//   телефон        корень ≤ 480: карта — первый svg, всё в g[data-viewport] с transform
//                  «translate(X Y) scale(K)»; первый рисунок вписывает карту в экран
//                  (K ≤ 1, низ блоков ≤ высоты viewBox ≤ innerHeight); блок — фигура, имя,
//                  число, подпись, плашка; строк и внутренностей нет — они в g[data-detail=<id>]
//                  после нажатия (click) по блоку; повторное нажатие закрывает;
//   жесты          wheel по svg масштабирует, pointerdown/move/up двигает; перерисовка
//                  сохраняет transform и выбранный блок; во время жеста перерисовка ждёт
//                  его конца; click после сдвига блок не выбирает;
//   стрелки        путь связи — vector-effect non-scaling-stroke; наконечник на экране
//                  не меньше 9 px при любом K (markerWidth·K ≥ 9);
//   выбор          у путей выбранного блока data-lit="1", прочие data-lit="0" и тусклее 0,25;
//   топливо        g[data-account=<имя>] data-account-state=now|limit|free на каждый
//                  внутри.аккаунты; g[data-switch] — «переход → <куда> (план|идёт)» или
//                  «переход не планируется»; аккаунтов нет — «аккаунты: нет данных».
const ARROW_MIN_PX = 9;
const wheel = (svg, deltaY, x, y) => svg.dispatchEvent({ type: 'wheel', deltaY, clientX: x, clientY: y, preventDefault() {} });
const pointer = (svg, type, x, y) => svg.dispatchEvent({ type, pointerId: 1, clientX: x, clientY: y, preventDefault() {} });
const viewportOf = (root) => walk(svgOf(root) || root).find((n) => n.nodeType === 1 && n.hasAttribute('data-viewport')) || null;
function viewOf(root) {
  const g = viewportOf(root);
  const m = g && /translate\((-?[\d.]+)[ ,]+(-?[\d.]+)\)\s*scale\((-?[\d.]+)\)/.exec(g.getAttribute('transform') || '');
  return m ? { x: +m[1], y: +m[2], k: +m[3], text: g.getAttribute('transform') } : null;
}
function viewHeight(root) {
  const box = String((svgOf(root) && svgOf(root).getAttribute('viewBox')) || '').split(/\s+/).map(Number);
  return box.length === 4 ? box[3] : NaN;
}

function checkR10Redraw(fixture) {
  const snap = r8Snapshot(fixture);
  for (const width of [1280, PHONE_PX]) {
    const r = drawn(snap, width);
    r.doc.emptyReads = 0;
    let error = null;
    try { lib.render(r.doc, r.root, snap, Date.parse(snap['снято'])); } catch (e) { error = e; }
    judge(!error && r.doc.emptyReads === 0 && objectBlocks(r.root).length === 9,
      `срез 10, ширина ${width}: перерисовка не читает ширину пустого корня — страница не сжимается, положение экрана цело`,
      error ? error.message : `чтений ширины пустого корня ${r.doc.emptyReads}`);
  }
}

function checkR10PhoneFit(fixture) {
  const snap = r8Snapshot(fixture);
  const { root, doc, error } = drawn(snap, PHONE_PX);
  const view = viewOf(root);
  const vh = viewHeight(root);
  const bottoms = objectBlocks(root).map((b) => rectOf(b)).filter(Boolean).map((r) => (r.y + r.h) * (view ? view.k : 1) + (view ? view.y : 0));
  judge(!error && view && view.k > 0 && view.k <= 1 && vh <= doc.defaultView.innerHeight && bottoms.length === 9 && Math.max(...bottoms) <= vh + 1,
    `срез 10, ширина ${PHONE_PX}: первый рисунок вписывает карту в экран — g[data-viewport] scale ≤ 1, низ блоков в viewBox ≤ высоты окна`,
    error ? error.message : `transform ${view && view.text}, viewBox высота ${vh}, низ ${Math.max(...bottoms)}`);
  const machine = objectBlock(root, 'machine');
  const inner = machine ? ['data-seat', 'data-load-track', 'data-watch'].filter((a) => withAttr(machine, a).length) : ['нет блока'];
  const rowsShown = machine ? R5_LINES.machine.filter((line) => blockText(machine).includes(squash(line).slice(0, 12))) : [];
  judge(machine && inner.length === 0 && rowsShown.length === 0 && blockText(machine).includes('Машина') && blockText(machine).includes('6,8 из 8'),
    `срез 10, ширина ${PHONE_PX}: в блоке главное — имя и число; строк и внутренности нет`,
    `в блоке Машины: ${inner.join(', ')} ${rowsShown.join(' | ')} — «${machine ? blockText(machine).slice(0, 80) : ''}»`);
  const wide = drawn(snap, 1280);
  judge(viewportOf(wide.root) === null && withAttr(objectBlock(wide.root, 'machine'), 'data-seat').length > 0,
    'срез 10, ширина 1280: широкий экран как был — без g[data-viewport], внутренность в блоке', 'на 1280 есть viewport или нет мест Машины');
  const detail = detailOf(root, 'machine');
  judge(detail && withAttr(detail, 'data-seat').length === R8_MACHINE.места.всего && blockText(detail).includes(squash(R5_LINES.machine[0])),
    `срез 10, ширина ${PHONE_PX}: нажатие по Машине — g[data-detail=machine] с местами и строками`,
    detail ? `в подробностях мест ${withAttr(detail, 'data-seat').length}` : 'подробностей нет');
  const selected = objectBlock(root, 'machine');
  judge(selected && selected.getAttribute('data-selected') === '1', `срез 10, ширина ${PHONE_PX}: нажатый блок отмечен data-selected="1"`,
    selected ? `data-selected ${selected.getAttribute('data-selected')}` : 'блока нет');
  tap(objectBlock(root, 'machine'));
  judge(!detailNode(root, 'machine'), `срез 10, ширина ${PHONE_PX}: второе нажатие закрывает подробности`, 'подробности остались');
}

function checkR10PhoneView(fixture) {
  const snap = r8Snapshot(fixture);
  const { root, doc } = drawn(snap, PHONE_PX);
  const first = viewOf(root);
  wheel(svgOf(root), -120, 195, 300);
  const zoomed = viewOf(root);
  judge(first && zoomed && zoomed.k > first.k, `срез 10, ширина ${PHONE_PX}: колесо (wheel) по карте увеличивает масштаб`,
    `было ${first && first.text}, стало ${zoomed && zoomed.text}`);
  pointer(svgOf(root), 'pointerdown', 100, 100);
  pointer(svgOf(root), 'pointermove', 140, 130);
  pointer(svgOf(root), 'pointerup', 140, 130);
  const moved = viewOf(root);
  judge(zoomed && moved && Math.abs(moved.x - zoomed.x - 40) < 0.6 && Math.abs(moved.y - zoomed.y - 30) < 0.6 && moved.k === zoomed.k,
    `срез 10, ширина ${PHONE_PX}: перетаскивание сдвигает карту на (40, 30)`, `было ${zoomed && zoomed.text}, стало ${moved && moved.text}`);
  tap(objectBlock(root, 'checks'));
  judge(!detailNode(root, 'checks'), `срез 10, ширина ${PHONE_PX}: click сразу после сдвига блок не выбирает`, 'подробности открылись от сдвига');
  tap(objectBlock(root, 'fuel'));
  lib.render(doc, root, snap, Date.parse(snap['снято']));
  const kept = viewOf(root);
  judge(moved && kept && kept.text === moved.text, `срез 10, ширина ${PHONE_PX}: обновление данных не сбрасывает положение и масштаб`,
    `до ${moved && moved.text}, после ${kept && kept.text}`);
  judge(detailNode(root, 'fuel'), `срез 10, ширина ${PHONE_PX}: обновление данных не закрывает подробности выбранного блока`, 'подробностей Топлива нет');
  const before = svgOf(root);
  pointer(before, 'pointerdown', 50, 50);
  lib.render(doc, root, snap, Date.parse(snap['снято']));
  const during = svgOf(root);
  pointer(before, 'pointerup', 50, 50);
  const after = viewOf(root);
  judge(during === before && svgOf(root) !== before && after && kept && after.text === kept.text,
    `срез 10, ширина ${PHONE_PX}: во время жеста перерисовка ждёт его конца, после — рисует с тем же положением`,
    `во время ${during === before ? 'тот же холст' : 'холст заменён'}, после ${svgOf(root) !== before ? 'заменён' : 'тот же'}`);
}

function checkR10Arrows(fixture) {
  const snap = r8Snapshot(fixture);
  const { root } = drawn(snap, PHONE_PX);
  for (let i = 0; i < 4; i += 1) wheel(svgOf(root), 120, 195, 300);
  const view = viewOf(root);
  const markers = walk(svgOf(root)).filter((n) => n.nodeType === 1 && n.localName === 'marker');
  const small = markers.filter((m) => Number(m.getAttribute('markerWidth')) * (view ? view.k : 0) < ARROW_MIN_PX - 0.01);
  judge(view && view.k < 1 && markers.length > 0 && small.length === 0,
    `срез 10, ширина ${PHONE_PX}: при мелком масштабе наконечник стрелки на экране ≥ ${ARROW_MIN_PX} px`,
    `scale ${view && view.k}, мелких наконечников ${small.length} из ${markers.length}`);
  const paths = linkPaths(root);
  const scaled = paths.filter((p) => p.getAttribute('vector-effect') !== 'non-scaling-stroke');
  judge(paths.length >= 10 && scaled.length === 0, `срез 10, ширина ${PHONE_PX}: толщина связи не мельчает с масштабом (non-scaling-stroke)`,
    `путей ${paths.length}, без non-scaling-stroke ${scaled.length}`);
  for (const width of [1280, PHONE_PX]) {
    const r = drawn(snap, width);
    tap(objectBlock(r.root, 'checks'));
    const all = linkPaths(r.root);
    const own = all.filter((p) => p.getAttribute('data-from') === 'checks' || p.getAttribute('data-to') === 'checks');
    const wrong = all.filter((p) => (own.includes(p) ? p.getAttribute('data-lit') !== '1' || Number(p.getAttribute('opacity')) < 1
      : p.getAttribute('data-lit') !== '0' || Number(p.getAttribute('opacity')) > 0.25));
    judge(own.length >= 2 && wrong.length === 0, `срез 10, ширина ${width}: нажатие по Проверкам подсвечивает их связи, прочие тускнеют`,
      `своих ${own.length}, не так ${wrong.length}: ${wrong.slice(0, 3).map((p) => `${p.getAttribute('data-from')}→${p.getAttribute('data-to')} lit=${p.getAttribute('data-lit')} op=${p.getAttribute('opacity')}`).join('; ')}`);
  }
}

const R10_SHOT = '2026-11-29T21:00:00+05:00';
const R10_ACCOUNTS = [
  { имя: 'alpha.mail', сейчас: false, в_лимите: true, сброс: '2026-11-30T02:30:00+05:00', окно: '5 ч', доля: null },
  { имя: 'beta.mail', сейчас: true, в_лимите: false, сброс: '2026-12-02T18:00:00+05:00', окно: '7 дн', доля: 39 },
  { имя: 'gamma', сейчас: false, в_лимите: false, сброс: null, окно: null, доля: null },
];
function dayTime(iso) {
  const d = new Date(Date.parse(iso));
  return `${pad2(d.getDate())}.${pad2(d.getMonth() + 1)} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}
function fuelWith(fixture, inside) {
  const snap = r8Snapshot(fixture);
  snap['снято'] = R10_SHOT;
  const fuel = snap['объекты'].find((o) => o.id === 'fuel');
  fuel['внутри'] = Object.assign({}, R8_FUEL, inside);
  return snap;
}

function checkR10FuelAccounts(fixture) {
  const planned = fuelWith(fixture, { аккаунты: R10_ACCOUNTS, переход: { куда: 'gamma', идёт: false, когда: R10_SHOT } });
  for (const width of [1280, PHONE_PX]) {
    const { root, error } = drawn(planned, width);
    const fuel = error ? null : shownBlock(root, 'fuel', width);
    const rows = fuel ? withAttr(fuel, 'data-account').filter((n) => n.localName === 'g') : [];
    const by = new Map(rows.map((n) => [n.getAttribute('data-account'), n]));
    const want = {
      'alpha.mail': ['limit', `в лимите до ${dayTime(R10_ACCOUNTS[0].сброс)}`],
      'beta.mail': ['now', `сейчас · 39 % · сброс ${dayTime(R10_ACCOUNTS[1].сброс)}`],
      gamma: ['free', 'свободен'],
    };
    const wrong = Object.entries(want).filter(([name, [state, words]]) => {
      const n = by.get(name);
      return !n || n.getAttribute('data-account-state') !== state || !blockText(n).includes(name) || !blockText(n).includes(words);
    }).map(([name]) => `${name}: «${by.get(name) ? blockText(by.get(name)) : 'нет'}»`);
    judge(rows.length === 3 && wrong.length === 0,
      `срез 10, ширина ${width}: в Топливе все аккаунты — сейчас с долей и сбросом, в лимите — до когда, свободный`,
      error ? error.message : `строк ${rows.length}; ${wrong.join('; ')}`);
    const sw = fuel ? withAttr(fuel, 'data-switch')[0] : null;
    judge(sw && blockText(sw).includes('переход → gamma (план)'), `срез 10, ширина ${width}: «переход → gamma (план)» из внутри.переход`,
      sw ? `«${blockText(sw)}»` : 'узла data-switch нет');
    const rect = rectOf(fuel);
    const outside = fuel ? textBoxes(fuel).filter((b) => !rect || !boxInside(b, rect)) : [];
    judge(fuel && outside.length === 0, `срез 10, ширина ${width}: строки аккаунтов внутри рамки Топлива`,
      outside.slice(0, 3).map((b) => b.text).join(' | ') || 'блока нет');
  }
  const going = drawn(fuelWith(fixture, { аккаунты: R10_ACCOUNTS, переход: { куда: 'alpha.mail', идёт: true, когда: R10_SHOT } }), 1280);
  const goingSw = withAttr(objectBlock(going.root, 'fuel'), 'data-switch')[0];
  judge(goingSw && blockText(goingSw).includes('переход → alpha.mail идёт'), 'срез 10: идущий переход — «переход → alpha.mail идёт»',
    goingSw ? `«${blockText(goingSw)}»` : 'узла data-switch нет');
  const none = drawn(fuelWith(fixture, { аккаунты: R10_ACCOUNTS, переход: null }), 1280);
  const noneSw = withAttr(objectBlock(none.root, 'fuel'), 'data-switch')[0];
  judge(noneSw && blockText(noneSw).includes('переход не планируется'), 'срез 10: перехода нет — «переход не планируется»',
    noneSw ? `«${blockText(noneSw)}»` : 'узла data-switch нет');
  const empty = drawn(fuelWith(fixture, { аккаунты: [], переход: null }), 1280);
  const emptyFuel = objectBlock(empty.root, 'fuel');
  judge(emptyFuel && blockText(emptyFuel).includes('аккаунты: нет данных') && withAttr(emptyFuel, 'data-account').length === 0,
    'срез 10: аккаунтов в данных нет — «аккаунты: нет данных», не выдуманный список',
    emptyFuel ? `«${blockText(emptyFuel).slice(0, 120)}»` : 'блока нет');
}

// ── 11. Срез 11: телефон — главное сразу, остальное по нажатию ───────────
// Контракт среза 11:
//   подпись     на телефоне в блоке карты — одна строка text.тихо, длинная обрезана «…»
//               и не шире рамки; в g[data-detail] — целиком;
//   подсказка   телефон, ничего не выбрано: во втором svg text[data-hint="1"]
//               «Нажмите на блок — подробности» выше «Помощников»; выбран блок — её нет;
//   прокрутка   нажатие по блоку зовёт у g[data-detail] scrollIntoView({block:'nearest'}),
//               если метод есть; перерисовка по опросу не прокручивает;
//   рамка       выбранный блок карты (1280 и телефон): rect stroke-width ≥ 4; прочие — 2.
const R11_CAPTION = 'расход за неделю считается по журналу токенов всех помощников и сессий, сброс окна по расписанию аккаунта';
const R11_HINT = 'Нажмите на блок — подробности';
const SELECTED_STROKE_MIN = 4;
const quietTexts = (node) => walk(node).filter((n) => n.nodeType === 3 && n.parentNode.getAttribute('class') === 'тихо').map((n) => n.data);
const frameWidth = (block) => Number((walk(block).find((n) => n.nodeType === 1 && n.localName === 'rect') || { getAttribute: () => NaN }).getAttribute('stroke-width'));

function captionSnapshot(fixture) {
  const snap = r8Snapshot(fixture);
  snap['объекты'].find((o) => o.id === 'fuel')['подпись'] = R11_CAPTION;
  return snap;
}

function checkR11PhoneCaption(fixture) {
  const { root, error } = drawn(captionSnapshot(fixture), PHONE_PX);
  const fuel = error ? null : objectBlock(root, 'fuel');
  const lines = fuel ? quietTexts(fuel) : [];
  const r = rectOf(fuel);
  judge(lines.length === 1 && lines[0].endsWith('…') && R11_CAPTION.startsWith(lines[0].slice(0, -1)) && r && lines[0].length * CHAR_PX <= r.w - 12,
    `срез 11, ширина ${PHONE_PX}: подпись в блоке карты — одна строка с «…», не шире рамки`,
    error ? error.message : `строк ${lines.length}: ${JSON.stringify(lines)}`);
  const detail = fuel ? detailOf(root, 'fuel') : null;
  judge(detail && blockText(detail).includes(squash(R11_CAPTION)), `срез 11, ширина ${PHONE_PX}: в подробностях подпись целиком`,
    detail ? `«${blockText(detail).slice(0, 160)}»` : 'подробностей нет');
}

function checkR11HintAndScroll(fixture) {
  const snap = captionSnapshot(fixture);
  const calls = [];
  FakeNode.prototype.scrollIntoView = function spy(options) { calls.push({ node: this, options }); };
  try {
    const { root, doc, error } = drawn(snap, PHONE_PX);
    const below = error ? null : root.children.filter((n) => n.localName === 'svg')[1];
    const hint = below ? withAttr(below, 'data-hint') : [];
    const agentsTitle = below ? walk(below).find((n) => n.nodeType === 1 && n.localName === 'text' && n.textContent === 'Помощники') : null;
    judge(hint.length === 1 && hint[0].getAttribute('data-hint') === '1' && hint[0].textContent === R11_HINT
      && agentsTitle && +hint[0].getAttribute('y') < +agentsTitle.getAttribute('y'),
      `срез 11, ширина ${PHONE_PX}: ничего не выбрано — под картой «${R11_HINT}» (data-hint="1") выше «Помощников»`,
      error ? error.message : `подсказок ${hint.length}: ${hint.map((n) => n.textContent).join(' | ')}`);
    tap(objectBlock(root, 'fuel'));
    judge(withAttr(root, 'data-hint').length === 0, `срез 11, ширина ${PHONE_PX}: выбран блок — подсказки нет`,
      `подсказок ${withAttr(root, 'data-hint').length}`);
    const scrolled = calls.filter((c) => c.node.getAttribute('data-detail') === 'fuel' && c.options && c.options.block === 'nearest');
    judge(calls.length === 1 && scrolled.length === 1, `срез 11, ширина ${PHONE_PX}: нажатие прокручивает подробности в вид — scrollIntoView({block:'nearest'})`,
      `вызовов ${calls.length}: ${calls.map((c) => `${c.node.localName}[data-detail=${c.node.getAttribute('data-detail')}] ${JSON.stringify(c.options)}`).join('; ')}`);
    lib.render(doc, root, snap, Date.parse(snap['снято']));
    judge(calls.length === 1, `срез 11, ширина ${PHONE_PX}: перерисовка по опросу страницу не прокручивает`, `вызовов ${calls.length}`);
    tap(objectBlock(root, 'fuel'));
    judge(!detailNode(root, 'fuel') && withAttr(root, 'data-hint').length === 1,
      `срез 11, ширина ${PHONE_PX}: второе нажатие закрывает подробности и возвращает подсказку`, 'подробности остались или подсказки нет');
  } finally {
    delete FakeNode.prototype.scrollIntoView;
  }
}

function checkR11SelectedFrame(fixture) {
  for (const width of [1280, PHONE_PX]) {
    const { root, error } = drawn(r8Snapshot(fixture), width);
    if (!error) tap(objectBlock(root, 'fuel'));
    const blocks = error ? [] : objectBlocks(root);
    const fuel = objectBlock(root, 'fuel');
    const others = blocks.filter((b) => b !== fuel).map(frameWidth);
    judge(fuel && fuel.getAttribute('data-selected') === '1' && frameWidth(fuel) >= SELECTED_STROKE_MIN && others.length === 8 && others.every((w) => w === 2),
      `срез 11, ширина ${width}: выбранный блок — рамка stroke-width ≥ ${SELECTED_STROKE_MIN}, прочие — 2`,
      error ? error.message : `Топливо ${fuel && frameWidth(fuel)}, прочие ${JSON.stringify(others)}`);
  }
}

// ── 6. Браузер: самостарт, вход заголовком, опрос, пауза, видимость ────────
function jsonResponse(status, body) {
  return {
    status, ok: status >= 200 && status < 300,
    headers: { get: (k) => (String(k).toLowerCase() === 'content-type' ? 'application/json' : null) },
    json: async () => body,
    text: async () => JSON.stringify(body),
  };
}

function headerOf(options, name) {
  const headers = options && options.headers;
  if (!headers) return null;
  if (typeof headers.get === 'function') return headers.get(name);
  const key = Object.keys(headers).find((k) => k.toLowerCase() === name.toLowerCase());
  return key ? headers[key] : null;
}

// Отказ промиса внутри опроса (async) иначе роняет node мимо пробы: он
// приписывается текущему стенду браузера и судится как исключение скрипта.
let asyncSink = null;
process.on('unhandledRejection', (error) => {
  if (asyncSink) asyncSink.push(error); else pathBad(`необработанный отказ промиса: ${error && error.message}`);
});

async function flush() {
  for (let i = 0; i < 30; i += 1) await new Promise((r) => setImmediate(r));
}

function browser({ hash, loginText, reply }) {
  const doc = makeDocument(1280);
  const root = makeRoot(doc, loginText);
  const timers = [];
  const frames = [];
  const fetches = [];
  let nextId = 1;
  const errors = [];
  asyncSink = errors;
  const storage = () => { const m = new Map(); return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) }; };
  const sandbox = {
    document: doc,
    location: { hash, search: '', pathname: '/puls', href: `https://panel.stend.example/puls${hash}`, origin: 'https://panel.stend.example' },
    fetch: (url, options) => { fetches.push({ url: String(url), options }); return Promise.resolve(reply(fetches.length)); },
    setTimeout: (fn, delay) => { const id = nextId++; timers.push({ id, fn, delay: Number(delay) || 0 }); return id; },
    clearTimeout: (id) => { const i = timers.findIndex((t) => t.id === id); if (i >= 0) timers.splice(i, 1); },
    setInterval: (fn, delay) => { const id = nextId++; timers.push({ id, fn, delay: Number(delay) || 0, every: true }); return id; },
    clearInterval: (id) => { const i = timers.findIndex((t) => t.id === id); if (i >= 0) timers.splice(i, 1); },
    requestAnimationFrame: (fn) => { frames.push(fn); return frames.length; },
    cancelAnimationFrame: () => {},
    performance: { now: () => Date.now() },
    sessionStorage: storage(),
    localStorage: storage(),
    innerWidth: 1280,
    innerHeight: 800,
    console,
    URLSearchParams, URL, Date, Math, JSON, Promise, Map, Set, Number, String, Array, Object, Error,
    encodeURIComponent, decodeURIComponent, parseInt, parseFloat, isNaN,
    Headers: globalThis.Headers, AbortController: globalThis.AbortController, queueMicrotask,
    addEventListener: () => {},
    removeEventListener: () => {},
  };
  vm.createContext(sandbox);
  sandbox.window = vm.runInContext('this', sandbox);
  sandbox.self = sandbox.window;
  doc.defaultView = sandbox.window;
  try {
    vm.runInContext(source, sandbox, { filename: SCRIPT });
    doc.dispatchEvent({ type: 'DOMContentLoaded' });
  } catch (error) {
    errors.push(error);
  }
  return {
    doc, root, timers, fetches, errors,
    async runTimers() {
      const due = timers.splice(0, timers.length);
      for (const t of due) {
        if (t.every) timers.push(t);
        try { t.fn(); } catch (error) { errors.push(error); }
      }
      await flush();
    },
    runFrames(count) {
      for (let i = 0; i < count && frames.length; i += 1) {
        const fn = frames.shift();
        try { fn(Date.now() + i * 16); } catch (error) { errors.push(error); }
      }
    },
    setHidden(hidden) {
      doc.hidden = hidden;
      doc.visibilityState = hidden ? 'hidden' : 'visible';
      doc.dispatchEvent({ type: 'visibilitychange' });
    },
  };
}

async function checkBrowserStart(fixture) {
  const snap = fixture || {
    v: 1, снято: new Date().toISOString(), период_с: 5, окно_с: 60, сборка_мс: 1,
    машина: { load1: 1, ядер: 8, места: { занято: 0, всего: 4 } }, токены: null,
    объекты: [], связи: [], события: [], исполнители: [], источники: [],
  };
  const fresh = Object.assign({}, snap, { снято: new Date().toISOString(), устарел: false });

  // Н-4: страница входа открыта из Telegram — скрипт входит заголовком tma,
  // получает 200 и снимает «Войдите».
  const initData = 'query_id=AAH&user=%7B%22id%22%3A100000001%7D&auth_date=1700000000&signature=c2ln&hash=abc';
  const tg = browser({
    hash: `#tgWebAppData=${encodeURIComponent(initData)}&tgWebAppVersion=7.10&tgWebAppPlatform=ios`,
    loginText: LOGIN_TEXT,
    reply: () => jsonResponse(200, fresh),
  });
  await flush();
  judge(tg.errors.length === 0, 'в браузере скрипт стартует без исключений', tg.errors.map((e) => e.message).join('; '));
  const first = tg.fetches[0];
  judge(first && /\/puls\/snimok$/.test(first.url.split('?')[0]), 'в браузере скрипт сам запрашивает /puls/snimok',
    first ? `запрошено ${first.url}` : 'запроса нет');
  judge(first && headerOf(first.options, 'Authorization') === `tma ${initData}`,
    'при #tgWebAppData — заголовок Authorization: tma <initData> (§7)',
    `вышло ${JSON.stringify(first && headerOf(first.options, 'Authorization'))}`);
  judge(!allText(tg.doc.documentElement).includes('Войдите'),
    'БОЛЬНОЙ: tgWebAppData и ответ 200 — «Войдите» снят (Н-4)', 'текст «Войдите» остался на странице');
  judge(withAttr(tg.root, 'data-object').length === (snap['объекты'] || []).length,
    'после 200 карта нарисована в #karta', `блоков ${withAttr(tg.root, 'data-object').length}`);
  judge(tg.timers.some((t) => t.delay === 5000), 'после 200 следующий опрос через 5 000 мс',
    `таймеры ${JSON.stringify(tg.timers.map((t) => t.delay))}`);
  tg.runFrames(120);
  judge(tg.errors.length === 0 && tg.doc.violations.length === 0, 'кадры анимации идут без исключений и без innerHTML',
    tg.errors.map((e) => e.message).concat(tg.doc.violations).join('; ') +
    ' (не хватает API подставного DOM — дописать в FakeNode)');

  // Видимость: в фоне опроса нет, на возврате — есть.
  const before = tg.fetches.length;
  tg.setHidden(true);
  await tg.runTimers();
  await tg.runTimers();
  judge(tg.fetches.length === before, 'вкладка скрыта (visibilitychange) — опрос стоит',
    `запросов в фоне: ${tg.fetches.length - before}`);
  tg.setHidden(false);
  await flush();
  await tg.runTimers();
  judge(tg.fetches.length > before, 'вкладка снова видна — опрос возобновлён', 'запросов после возврата нет');

  // §5.6 п. 7: открытая карта получила 401 — «Войдите», не «устарели».
  const expired = browser({ hash: '', loginText: '', reply: () => jsonResponse(401, { беда: 'нужен пропуск' }) });
  await flush();
  const expiredFirst = expired.fetches[0];
  judge(expiredFirst && !String(headerOf(expiredFirst.options, 'Authorization') || '').startsWith('tma'),
    'без #tgWebAppData заголовка tma нет (вход по куке)', expiredFirst ? 'заголовок tma послан' : 'запроса нет');
  const expiredText = allText(expired.doc.documentElement);
  judge(expiredText.includes(LOGIN_TEXT) && !expiredText.includes('устарел'),
    `БОЛЬНОЙ: 401 на /puls/snimok — на странице «${LOGIN_TEXT}», не «устарели» (К-8)`,
    `текст страницы ${JSON.stringify(expiredText.slice(0, 120))}`);

  // Срез 7: реестр частей карте не нужен — «беда» старого сборщика не выводит текста
  // о реестре, объекты и дерево помощников на месте.
  const noRegistry = browser({ hash: '', loginText: '', reply: () => jsonResponse(200,
    Object.assign({}, fresh, { беда: 'нет architecture.yaml' })) });
  await flush();
  const nrText = allText(noRegistry.doc.documentElement);
  judge(!nrText.includes(NO_REGISTRY_TEXT) && withAttr(noRegistry.root, 'data-object').length === (snap['объекты'] || []).length,
    '«беда: нет architecture.yaml» — текста о реестре частей нет, блоки объектов на месте',
    `блоков ${withAttr(noRegistry.root, 'data-object').length}, текст ${JSON.stringify(nrText.slice(0, 100))}`);
  judge(withAttr(noRegistry.root, 'data-agent').length === (snap['исполнители'] || []).length + 1,
    'снимок с «беда» — дерево помощников нарисовано', `узлов ${withAttr(noRegistry.root, 'data-agent').length}`);

  // §5.6 п. 3: устаревший снимок — карта серая, плашка не сдвигает её.
  const old = Object.assign({}, snap, { снято: new Date(Date.now() - 400000).toISOString(), устарел: true });
  const stale = browser({ hash: '', loginText: '', reply: () => jsonResponse(200, old) });
  await flush();
  const staleSvg = stale.root.getElementsByTagName('svg')[0];
  judge(staleSvg && staleSvg.classList.contains('stale'), 'устарел: true — у svg класс stale (карта серая)',
    staleSvg ? `class=${staleSvg.getAttribute('class')}` : 'svg нет');
  const banner = stale.root.getElementsByTagName('p')[0];
  judge(banner && banner.classList.contains('banner') && /данные устарели/.test(banner.textContent),
    'устарел — плашка «данные устарели» с классом banner', banner ? `class=${banner.getAttribute('class')}` : 'плашки нет');
  const block = objectBlocks(stale.root)[0];
  if (block) tap(block);
  const kept = stale.root.getElementsByTagName('p')[0];
  judge(block && kept && kept.classList.contains('banner') && /данные устарели/.test(kept.textContent),
    'нажатие по блоку перерисовывает карту, а плашка «данные устарели» остаётся', block ? 'плашка пропала' : 'блока нет');
  const freshSvg = tg.root.getElementsByTagName('svg')[0];
  judge(freshSvg && !freshSvg.classList.contains('stale'), 'свежий снимок — svg без класса stale', 'класс stale на свежем');

  // 503 — «ещё не собрана».
  const notBuilt = browser({ hash: '', loginText: '', reply: () => jsonResponse(503, { 'нет данных': NOT_BUILT_TEXT }) });
  await flush();
  judge(allText(notBuilt.doc.documentElement).includes(NOT_BUILT_TEXT),
    `503 — на странице «${NOT_BUILT_TEXT}»`, 'текста нет');

  // 429 подряд — пауза растёт вдвое (опрос живой, а не только nextDelay).
  const busy = browser({ hash: '', loginText: '', reply: () => jsonResponse(429, { беда: 'слишком часто' }) });
  await flush();
  const delays = [];
  for (let i = 0; i < 2; i += 1) {
    const pending = busy.timers.filter((t) => !t.every).map((t) => t.delay);
    delays.push(Math.max(0, ...pending));
    await busy.runTimers();
  }
  judge(JSON.stringify(delays) === JSON.stringify([10000, 20000]),
    'опрос на 429 — пауза 10 000, затем 20 000', `паузы ${JSON.stringify(delays)}`);
  const thrown = [expired, notBuilt, busy, noRegistry, stale].flatMap((b) => b.errors.concat(b.doc.violations));
  judge(thrown.length === 0, 'на 401, 503 и 429 скрипт не бросает и не трогает innerHTML',
    thrown.map((e) => (e && e.message) || String(e)).join('; '));
}

main().catch((error) => { pathBad(`проба упала: ${error.stack}`); finish(); });
