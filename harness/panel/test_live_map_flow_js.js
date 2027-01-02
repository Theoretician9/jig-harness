#!/usr/bin/env node
'use strict';
// Проба рисунка вкладки «Ветки и выпуски» (harness/panel/live_map_flow.js) под node, без браузера.
// Дверь мутаций: PANEL_SERVER_DIR — каталог, где лежит live_map_flow.js.
// Прогон: node harness/panel/test_live_map_flow_js.js

const fs = require('fs');
const path = require('path');

const SCRIPT = path.join(process.env.PANEL_SERVER_DIR || __dirname, 'live_map_flow.js');
const lib = require(SCRIPT);
const XSS = '<img src=x onerror=alert(1)>';
let paths = 0;
let failures = 0;
function check(good, name, seen) {
  paths += 1;
  if (!good) failures += 1;
  console.log(good ? `ок  · ${name}` : `ПЛОХО · ${name}: ${String(seen).slice(0, 300)}`);
}

class Node {
  constructor(tag, text) { this.tag = tag; this.data = text || ''; this.childNodes = []; this.attrs = {}; this.on = {}; }
  appendChild(node) { this.childNodes.push(node); return node; }
  replaceChildren(...nodes) { this.childNodes = nodes; }
  setAttribute(k, v) { this.attrs[k] = v; }
  addEventListener(type, fn) { this.on[type] = fn; }
  get textContent() { return this.tag === '#text' ? this.data : this.childNodes.map((n) => n.textContent).join(''); }
  set textContent(v) { this.childNodes = [new Node('#text', v)]; }
  get classList() { return { toggle: (name, on) => { this.stale = name === 'stale' ? on : this.stale; } }; }
  all(test) { return [...(test(this) ? [this] : []), ...this.childNodes.flatMap((n) => n.all(test))]; }
}
const doc = { createElement: (tag) => new Node(tag), createTextNode: (text) => new Node('#text', text) };

const at = Date.parse('2026-12-30T12:00:00+05:00') / 1000;
const card = (name, more) => ({ ветка: name, заголовок: `Ветка ${name}`, описана: true, правка: null, подробно: 'Суть', правки: [], задачи: [], этап: 'в_очереди', тон: 'ждёт', ...more });
const snapshot = (more) => ({
  снято: '2026-12-30T12:00:00+05:00', период_с: 5, возраст_с: 1, устарел: false, беды: [],
  сейчас: { текст: 'Проверяется пачка из 1 ветки', с: at - 720, тон: 'работа', почему: null, слияние: at - 3600, выпуск: null },
  этапы: ['готова', 'в_очереди', 'собирается', 'проверяется', 'сливается', 'слита'].map((k) => ({ ключ: k, имя: k })),
  пачка: null, очередь: [card(XSS)], готовы: [], держатся: [], вернулись: [], вернулись_ещё: 0, раньше: 0, печать_истории: 'a',
  выпуск: { идёт: false, тон: 'тихо', сейчас: 'Сейчас выпуск не идёт', шаги: [], войдёт: [XSS], войдёт_ещё: 0, отказ: null, следующий: 'В ближайшие 5 минут', следующий_до: null, последний: null },
  выкаты: { идёт: false, с: null, последний: null, сейчас: 'Записей нет', метка: null }, ...more,
});

let clock = 0;
const root = new Node('div');
const ui = lib.newUi(doc, root, () => clock);
const texts = () => root.all((n) => n.tag === 'article').map((n) => n.textContent);
const details = () => root.all((n) => n.tag === 'details');
const alarm = () => root.childNodes[0];

lib.show(ui, snapshot());
check(root.textContent.includes(XSS), 'чужая разметка — текстом, дословно', root.textContent);
check(!/innerHTML|outerHTML|insertAdjacentHTML|document\.write/.test(fs.readFileSync(SCRIPT, 'utf8')), 'рисунок не умеет вставлять HTML');
check(root.textContent.includes('Проверяется пачка из 1 ветки, 12\u00a0мин'), 'строка «что сейчас» с минутами', root.textContent);
check(root.textContent.includes('Этап 2 из 6'), 'этап ветки на дорожке назван', root.textContent);

const fold = details()[0];
fold.open = true;
fold.on.toggle();
check(fold.textContent.includes('Суть'), 'подробности — по нажатию', fold.textContent);
const kept = root.childNodes[1];
lib.show(ui, snapshot({ снято: '2026-12-30T12:00:05+05:00' }));
check(root.childNodes[1] === kept, 'тот же по сути снимок страницу не перерисовывает');
lib.show(ui, snapshot({ беды: ['Журнал повреждён'] }));
check(details()[0] !== fold && details()[0].open === true && details()[0].textContent.includes('Суть'), 'новый снимок раскрытую карточку не закрывает');
check(root.textContent.includes('Журнал повреждён'), 'беда источника видна');

check(alarm().hidden === true && !root.stale, 'свежие данные — без пометки');
clock += 13000;
lib.tick(ui);
check(alarm().hidden === true, '14 с при периоде 5 — ещё не устарели');
clock += 3000;
lib.tick(ui);
check(alarm().hidden === false && root.stale && alarm().textContent.includes('Данные устарели'), 'старше трёх периодов — крупная пометка без нового ответа', alarm().textContent);

lib.show(ui, snapshot({ порог_с: 90, снято: '2026-12-30T12:01:00+05:00' }));
clock += 40000;
lib.tick(ui);
check(alarm().hidden === true && !root.stale, 'сборщик назвал порог 90 с — 41 с ещё свежие, страница цветная');
clock += 60000;
lib.tick(ui);
check(alarm().hidden === false, 'за порогом — устарели');

ui.past.recent = Array.from({ length: 15 }, (_, n) => ({ ts: at - n * 60, вид: n % 2 ? 'слита' : 'небывалое', заголовок: `запись ${n}`, что: [], раз: 1 }));
ui.redraw();
const events = () => root.all((n) => n.attrs.class === 'event').length;
check(events() === 10, 'история — порцией', events());
check(root.textContent.includes('небывалое'), 'незнакомый вид записи виден своим именем');
root.all((n) => n.attrs.class === 'more')[0].on.click();
check(events() === 15, 'остальное — по нажатию', events());
check(lib.trouble(401, {}).startsWith('Войдите') && lib.trouble(503, { 'нет данных': 'x' }).includes('ещё нет'), 'нет входа и нет данных — разные слова');

// Две ветки одной задачи без описания различает последняя правка; есть описание — она не нужна.
lib.show(ui, snapshot({ очередь: [card('b1', { заголовок: 'Одна задача', правка: 'Передача смены' }), card('b2', { заголовок: 'Одна задача', правка: 'Указания' }),
  card('b3', { заголовок: 'Описана', зачем: 'Затем', правка: 'Лишнее' })] }));
check(texts()[0].includes('Передача смены') && texts()[1].includes('Указания') && !texts()[2].includes('Лишнее'), 'ветки одной задачи различимы', texts());

// План на телефоне: название, остаток и срок; задачи — по нажатию.
const row = { имя: 'Письма', осталось: 2, сделано: 3, частью: 1, процент: 70, письма: { пришло: 9, сделано: 5, без_правки: 2, доехало: 4, осталось: 2 }, ждут_проверки: 1, срок: '29.12', просрочен: true, статус: 'делается', даёт: 'Польза', ждёт: null, откуда: null, позже: null, готовые: [], задачи: [{ имя: 'Дело', где: 'пишется', ранг: 4 }] };
const stageOf = (name) => ({ имя: name, даёт: null, срок: '01.01', статус: 'ждёт', просрочен: false, пункты: [], шаги: [] });
ui.plan.body = { сейчас: { ...stageOf('Начатое'), пункты: [row] }, дальше: stageOf('Второй'), потом: [stageOf('Третий')], вне_плана: 0 };
const planText = (width) => { root.clientWidth = width; ui.redraw(); return root.all((n) => n.tag === 'section')[0].textContent; };
const phone = planText(390);
check(['Письма', 'Осталось 2 из 5', 'Срок прошёл 29.12'].every((s) => phone.includes(s)) && !phone.includes('Дело') && !phone.includes('Третий'), 'на телефоне задачи плана свёрнуты', phone);
check(planText(1280).includes('Дело'), 'на широком экране — сразу');
check(planText(1280).includes('Писем на карте 9: сделано 5, закрыто без правки 2, осталось 2. До серверов доехало 4'), 'закрытое без правки сделанным не названо', planText(1280));

// Отказ панели не стирает показанное.
async function refusals() {
  const answers = [[200, snapshot({ печать_истории: '', печать_плана: '' })], [503, { 'нет данных': 'x' }], [500, {}], [200, snapshot({ печать_истории: '', печать_плана: '' })], [401, {}]];
  const page = new Node('div');
  const doc2 = { ...doc, hidden: false, getElementById: () => page, querySelectorAll: () => [], addEventListener() {}, dispatchEvent() {} };
  let next = null;
  const win = { location: { hash: '' }, localStorage: { getItem: () => null }, setInterval() {}, clearTimeout() {}, setTimeout: (fn) => { next = fn; return 1; },
    fetch: async () => { const [status, body] = answers.shift(); return { status, json: async () => body }; } };
  lib.start(win, doc2);
  const step = async () => { await new Promise((done) => setTimeout(done, 5)); };
  await step();
  const drawn = page.childNodes[2] || page.childNodes[1];
  for (const code of [503, 500]) {
    next(); await step();
    check((page.childNodes[2] || page.childNodes[1]) === drawn && page.stale === true && page.childNodes[0].hidden === false, `ответ ${code}: показанное на месте, помечено устаревшим`, page.textContent);
  }
  next(); await step();
  check(page.stale === false, 'панель ожила — пометка снята');
  next(); await step();
  check(page.textContent.startsWith('Войдите'), 'вход кончился — страница просит войти', page.textContent);
}

refusals().then(() => {
console.log(`ВЕТКИ-И-ВЫПУСКИ-РИСУНОК: путей ${paths}, неудач ${failures}`);
process.exit(failures ? 1 : 0);
});
