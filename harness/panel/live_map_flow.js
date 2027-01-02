'use strict';
// Вкладка «План, ветки, выпуски» живой карты (страница /puls) и переключатель вкладок.
// Ванильный JS без внешних загрузок. Строки данных кладутся ТОЛЬКО текстом (textContent):
// названия веток, карточек и проверок приходят из чужих рук и могут нести разметку.
// Слова этапов и причин уже переведены сборщиком (scripts/lib/branch_flow.py), здесь — только вид.
// Под node модуль отдаёт функции для пробы и ничего не запускает.
(function (factory) {
  const lib = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = lib;
  else lib.start(window, document);
}(function () {
  const POLL_MS = 5000;
  const MAX_PAUSE_MS = 60000;
  const TICK_MS = 1000;
  const STALE_PERIODS = 3;
  const HISTORY_STEP = 10;
  const SHOWN_TASKS = 3;
  const NARROW_PX = 600;
  const TAB_KEY = 'puls-tab';
  const TONE = { работа: 'work', ждёт: 'wait', беда: 'bad', тихо: '' };
  const STEP = { прошёл: 'past', идёт: 'now work', ждёт: 'now wait', беда: 'now bad', будет: '' };
  const KIND = {
    слита: ['Ветка принята', 'work'], вернулась: ['Ветка вернулась', 'bad'], выпуск: ['Выпуск', 'work'],
    отказ: ['Выпуск', 'bad'], выкат: ['Установка', ''],
  };
  const FILTERS = { всё: null, ветки: ['слита', 'вернулась'], выпуски: ['выпуск', 'отказ', 'выкат'] };

  // ── время ──────────────────────────────────────────────────────────────
  const two = (n) => String(n).padStart(2, '0');
  const clock = (ts) => { const d = new Date(ts * 1000); return `${two(d.getHours())}:${two(d.getMinutes())}`; };
  const dayOf = (ts) => { const d = new Date(ts * 1000); return `${two(d.getDate())}.${two(d.getMonth() + 1)}`; };

  function span(seconds) {
    const s = Math.max(0, Math.round(seconds));
    if (s < 60) return 'меньше минуты';
    const m = Math.floor(s / 60);
    if (m < 60) return `${m}\u00a0мин`;
    if (m < 1440) return m % 60 ? `${Math.floor(m / 60)}\u00a0ч ${m % 60}\u00a0мин` : `${m / 60}\u00a0ч`;
    return `${Math.floor(m / 1440)}\u00a0дн`;
  }

  function when(ts, now) {
    if (dayOf(ts) === dayOf(now)) return `в ${clock(ts)}`;
    return dayOf(ts) === dayOf(now - 86400) ? `вчера в ${clock(ts)}` : `${dayOf(ts)} в ${clock(ts)}`;
  }

  // ── узлы ───────────────────────────────────────────────────────────────
  function make(ui, tag, cls, ...kids) {
    const node = ui.doc.createElement(tag);
    if (cls) node.setAttribute('class', cls);
    for (const kid of kids) {
      if (kid === null || kid === undefined || kid === '') continue;
      if (typeof kid === 'string') node.appendChild(ui.doc.createTextNode(kid)); else node.appendChild(kid);
    }
    return node;
  }

  // Узел, чьи минуты идут сами: между снимками его правит tick, не перерисовывая страницу.
  function ticking(ui, tag, cls, words) {
    const node = make(ui, tag, cls);
    const update = () => { const text = words(ui.now()); if (node.textContent !== text) node.textContent = text; };
    update();
    ui.ticks.push(update);
    return node;
  }

  const lasts = (ui, tag, cls, since, prefix) => ticking(ui, tag, cls, (now) => `${prefix || ''}${span(now - since)}`);

  // Раскрытое помнится по ключу: перерисовка по новому снимку его не закрывает.
  function fold(ui, key, title, fill) {
    const node = make(ui, 'details', '', make(ui, 'summary', '', title));
    const open = () => { if (node.childNodes.length < 2) fill(node); };
    if (ui.open.has(key)) { node.open = true; open(); }
    node.addEventListener('toggle', () => {
      if (node.open) { ui.open.add(key); open(); } else ui.open.delete(key);
    });
    return node;
  }

  const list = (ui, items) => make(ui, 'ul', 'list', ...items.map((text) => make(ui, 'li', '', text)));

  // ── ветка ──────────────────────────────────────────────────────────────
  function track(ui, stages, key, tone) {
    const at = stages.findIndex((s) => s['ключ'] === key);
    const cls = (n) => (n < at ? 'past' : n === at ? `now ${TONE[tone] || ''}` : '');
    const steps = make(ui, 'ol', 'steps', ...stages.map((s, n) => make(ui, 'li', cls(n))));
    steps.setAttribute('aria-hidden', 'true');
    const next = stages[at + 1];
    const name = at < 0 ? String(key) : stages[at]['имя'];
    return [steps, make(ui, 'div', 'where', make(ui, 'span', TONE[tone], `Этап ${at + 1} из ${stages.length}: ${name}`),
      next && tone !== 'беда' ? make(ui, 'span', '', `дальше: ${next['имя'].toLowerCase()}`) : null)];
  }

  function branchDetails(ui, card) {
    return fold(ui, `ветка:${card['ветка']}`, 'Подробнее', (node) => {
      if (card['задача']) node.appendChild(make(ui, 'p', 'soft', `Задача: ${card['задача']}`));
      if (card['подробно']) node.appendChild(make(ui, 'p', 'soft', card['подробно']));
      if (card['правки'].length) {
        node.appendChild(make(ui, 'p', 'text', 'Что внутри:'));
        node.appendChild(list(ui, card['правки']));
      }
      node.appendChild(make(ui, 'p', 'tech', [`ветка ${card['ветка']}`, ...card['задачи'], ...(card['что_имена'] || [])].join('\n')));
    });
  }

  const checks = (ui, names) => (names && names.length ? make(ui, 'p', 'soft', `Где именно: ${names.join(', ')}`) : null);

  function branch(ui, card, stages, inPack) {
    const since = card['с'];
    const returned = Boolean(card['чинит']);
    const times = card['раз'] > 1 ? ` Так уже ${card['раз']} раза подряд.`.replace('раза', card['раз'] > 4 ? 'раз' : 'раза') : '';
    return make(ui, 'article', 'box',
      make(ui, 'p', 'name', card['срочная'] ? 'Срочная: ' : '', card['заголовок']),
      card['зачем'] ? make(ui, 'p', 'soft', card['зачем']) : null,
      // Без описания заголовок — имя задачи, а ею заняты несколько веток: различает их последняя правка.
      !card['зачем'] && card['правка'] ? make(ui, 'p', 'soft', card['правка']) : null,
      card['пометка'] ? make(ui, 'p', 'soft', card['пометка']) : null,
      card['план'] ? make(ui, 'p', 'soft plan-link', card['план']) : null,
      ...(inPack || returned ? [] : track(ui, stages, card['этап'], card['тон'])),
      card['сейчас'] ? make(ui, 'p', `text ${returned || card['тон'] === 'беда' ? 'bad' : ''}`, card['сейчас'] + (returned ? `.${times}` : '')) : null,
      checks(ui, card['что']),
      card['ждёт'] ? make(ui, 'p', 'text', card['ждёт']) : null,
      since && returned ? ticking(ui, 'p', 'soft', (now) => `Вернулась ${when(since, now)}`) : null,
      since && !returned ? lasts(ui, 'p', 'soft', since, card['что_имена'] ? 'Отмечена готовой назад: ' : 'Ждёт уже ') : null,
      returned ? ticking(ui, 'p', 'soft', (now) => card['чинит'] + (card['чинит_с'] ? `, уже ${span(now - card['чинит_с'])}` : '')) : null,
      branchDetails(ui, card));
  }

  // ── план: сейчас, дальше, потом ─────────────────────────────────────────
  const total = (row) => row['осталось'] + row['сделано'];

  function bar(ui, row) {
    const fill = make(ui, 'i', '');
    fill.setAttribute('style', `width:${row['процент']}%`);
    return make(ui, 'div', 'bar', fill);
  }

  const due = (ui, row) => (row['просрочен'] ? make(ui, 'p', 'bad', `Срок прошёл ${row['срок']}, не сделано`)
    : make(ui, 'p', 'soft', row['статус'] === 'сделано' ? 'Сделано' : `Срок до ${row['срок']}`));

  const placeTone = (rank) => (rank === 4 ? 'wait' : rank > 2 ? 'work' : '');

  function task(ui, row) {
    return make(ui, 'li', '', make(ui, 'p', '', row['имя']),
      row['зачем'] ? make(ui, 'p', 'soft', row['зачем']) : null,
      make(ui, 'p', `where-now ${placeTone(row['ранг'])}`, row['где'][0].toUpperCase() + row['где'].slice(1) + (row['шаги'] ? `, шагов ${row['шаги']['сделано']} из ${row['шаги']['всего']}` : '')),
      row['пометка'] ? make(ui, 'p', 'soft', row['пометка'][0].toUpperCase() + row['пометка'].slice(1)) : null);
  }

  // Сдвинутые с места видны сразу, остальное — по нажатию: полный список на телефоне длиннее всей страницы.
  function tasks(ui, key, rows, what) {
    const first = rows.filter((row) => row['ранг'] > 2).slice(0, SHOWN_TASKS);
    const rest = rows.filter((row) => !first.includes(row));
    const count = rest.reduce((sum, row) => sum + (row['штук'] || 1), 0);
    const put = (items) => make(ui, 'ul', 'list tasks', ...items.map((row) => task(ui, row)));
    return [first.length ? put(first) : null,
      rest.length ? fold(ui, key, `${first.length ? 'Ещё' : 'Показать'} ${count} ${what}`, (node) => node.appendChild(put(rest))) : null];
  }

  // «Сделано» без оговорки читалось бы как проверенное.
  const doneText = (row) => (row['ждут_проверки'] ? `Сделано ${row['сделано']}: проверено ${row['сделано'] - row['ждут_проверки']}, ждут проверки на работающей системе ${row['ждут_проверки']}` : '');

  // На телефоне пункт — название, остаток и срок; всё прочее по нажатию, иначе очередь уходит на шестой экран.
  function point(ui, row) {
    const look = `point ${row['просрочен'] ? 'bad' : row['статус'] === 'делается' ? 'work' : ''}`;
    const top = [make(ui, 'p', 'name', row['имя']),
      make(ui, 'p', 'left', `Осталось ${row['осталось']} из ${total(row)}${row['файлы'] ? ` ${row['чего']}` : ''}${row['частью'] ? `, частью сделано ${row['частью']}` : ''}`)];
    const rest = pointDetails(ui, row);
    if (!ui.narrow) return make(ui, 'div', look, ...top, bar(ui, row), due(ui, row), ...rest);
    return make(ui, 'div', look, ...top, due(ui, row),
      fold(ui, `пункт:${row['имя']}`, 'Показать задачи', (node) => rest.filter(Boolean).forEach((part) => node.appendChild(part))));
  }

  function pointDetails(ui, row) {
    const key = `план:${row['имя']}`;
    const files = row['файлы'];
    const late = row['позже'];
    return [
      row['письма'] ? make(ui, 'p', 'text', `Писем на карте ${row['письма']['пришло']}: сделано ${row['письма']['сделано']}, закрыто без правки ${row['письма']['без_правки']}, осталось ${row['письма']['осталось']}. До серверов доехало ${row['письма']['доехало']}`) : null,
      row['откуда'] ? make(ui, 'p', 'soft', row['откуда']) : null,
      doneText(row) ? make(ui, 'p', 'soft', doneText(row)) : null,
      row['даёт'] ? make(ui, 'p', 'soft', row['даёт']) : null,
      row['ждёт'] ? make(ui, 'p', 'soft', `Ждёт ${row['ждёт']}`) : null,
      ...(files ? tasks(ui, `${key}:файлы`, files, 'длинных файлов') : []),
      ...(files ? [fold(ui, `${key}:задачи`, `Задачи пункта: ${row['задачи'].length}`,
        (node) => node.appendChild(make(ui, 'ul', 'list tasks', ...row['задачи'].map((t) => task(ui, t)))))] : tasks(ui, key, row['задачи'], 'задач')),
      late ? make(ui, 'p', 'text', `Пришло позже плана: осталось ${late['осталось']} из ${late['осталось'] + late['сделано']}`) : null,
      late && late['задачи'].length ? fold(ui, `${key}:позже`, 'Показать пришедшие позже',
        (node) => node.appendChild(make(ui, 'ul', 'list tasks', ...late['задачи'].map((t) => task(ui, t))))) : null,
      row['готовые'].length ? fold(ui, `${key}:готово`, files ? 'Сделанные задачи' : `Сделано ${row['сделано']}`, (node) => node.appendChild(list(ui, row['готовые'].map((name) => ((row['готовые_ждут'] || []).includes(name) ? `${name} (ждёт проверки на работающей системе)` : name))))) : null];
  }

  function step(ui, row) {
    const count = total(row) ? `Осталось ${row['осталось']} из ${total(row)} задач${row['ждут_проверки'] ? `, ждут проверки на работающей системе ${row['ждут_проверки']}` : ''}` : 'Задачи ещё не заведены';
    return make(ui, 'div', 'point',
      make(ui, 'p', '', row['что'], ' ', make(ui, 'span', 'tech', row['номер'])),
      make(ui, 'p', 'soft', row['даёт']),
      make(ui, 'p', 'soft', `Готово, когда ${row['готово']}`),
      make(ui, 'p', 'soft', count),
      row['задачи'].length ? fold(ui, `шаг:${row['номер']}`, 'Показать задачи',
        (node) => node.appendChild(make(ui, 'ul', 'list tasks', ...row['задачи'].map((t) => task(ui, t))))) : null);
  }

  function stage(ui, row) {
    const parts = row['шаги'].length;
    return [row['даёт'] ? make(ui, 'p', 'text', row['даёт']) : null, due(ui, row),
      fold(ui, `этап:${row['имя']}`, `Показать шаги: ${parts}`, (node) => row['шаги'].forEach((s) => node.appendChild(step(ui, s))))];
  }

  function laterStages(ui, later) {
    const all = () => later.map((row) => make(ui, 'div', 'stage', make(ui, 'p', 'name', row['имя']), ...stage(ui, row)));
    return ui.narrow ? [fold(ui, 'план:потом', `Показать этапы: ${later.length}`, (node) => all().forEach((part) => node.appendChild(part)))] : all();
  }

  const low = (text) => text[0].toLowerCase() + text.slice(1);

  function plan(ui) {
    const data = ui.plan.body;
    if (!data) return null;
    const { сейчас: here, дальше: next, потом: later } = data;
    return make(ui, 'section', '', make(ui, 'h2', '', 'План работ'),
      here ? make(ui, 'div', 'box', make(ui, 'p', 'name', `Сейчас: ${low(here['имя'])}`), due(ui, here),
        ...here['пункты'].map((item) => point(ui, item)), ...(here['шаги'].length ? stage(ui, here) : []))
        : make(ui, 'div', 'box', make(ui, 'p', '', 'Весь план сделан')),
      next ? make(ui, 'div', 'box', make(ui, 'p', 'name', `Следующий: ${low(next['имя'])}`), ...stage(ui, next)) : null,
      later.length ? make(ui, 'div', 'box', make(ui, 'p', 'name', 'Потом'), ...laterStages(ui, later)) : null,
      make(ui, 'p', 'soft', `Открытых задач, не вошедших в план: ${data['вне_плана']}. Это мелочи и новое, их берут в свободные места`));
  }

  const section = (ui, title, cards) => (cards.length ? [make(ui, 'h3', '', title), ...cards] : []);

  function pack(ui, data, stages) {
    if (!data) return [];
    const many = data['ветки'].length > 1;
    const top = make(ui, 'div', 'top',
      make(ui, 'p', 'name', many ? `Эти ${data['ветки'].length} проверяются вместе` : 'Эта ветка идёт одна'),
      ...track(ui, stages, data['этап'], data['тон']),
      make(ui, 'p', `text ${data['тон'] === 'работа' ? '' : TONE[data['тон']]}`, data['сейчас']),
      ticking(ui, 'p', 'soft', (now) => (data['повтор'] ? `Повторная проверка идёт ${span(now - data['этап_с'])}, всего в работе ${span(now - data['с'])}`
        : `В работе ${span(now - data['с'])}`)
        + (data['обычно_мин'] ? `. Обычно около ${data['обычно_мин']} мин` : '')));
    return [make(ui, 'div', 'box pack', top, ...data['ветки'].map((card) => branch(ui, card, stages, true)))];
  }

  function queue(ui, snap) {
    const stages = snap['этапы'];
    const cards = (name, keep) => snap[name].filter(keep || (() => true)).map((card) => branch(ui, card, stages, false));
    // Отметка готовности отклонена: такую ветку очередь сама не подаст, она ждёт автора вместе с вернувшимися.
    const refused = (card) => card['тон'] === 'беда';
    const parts = [
      ...pack(ui, snap['пачка'], stages),
      ...section(ui, 'Стоят в очереди', cards('очередь')),
      ...section(ui, 'Отложены', cards('держатся')),
      ...section(ui, 'Готовы, ещё не в очереди', cards('готовы', (card) => !refused(card))),
      ...section(ui, 'Вернулись, их надо чинить', [...cards('готовы', refused), ...cards('вернулись')]),
    ];
    if (snap['вернулись_ещё']) parts.push(make(ui, 'p', 'soft', `И ещё вернулись: ${snap['вернулись_ещё']}`));
    if (!parts.length) parts.push(make(ui, 'div', 'box', make(ui, 'p', '', 'Очередь пуста: ни одна ветка не ждёт')));
    return make(ui, 'section', '', make(ui, 'h2', '', 'Очередь веток'),
      make(ui, 'p', 'soft hint', 'Ветка — готовая правка программы. Несколько веток проверяются вместе и принимаются в основную версию'), ...parts);
  }

  // ── выпуск и выкаты ────────────────────────────────────────────────────
  function releaseSteps(ui, data) {
    const at = data['шаги'].findIndex((s) => /now/.test(STEP[s['состояние']] || ''));
    const steps = make(ui, 'ol', 'steps', ...data['шаги'].map((s) => make(ui, 'li', STEP[s['состояние']])));
    steps.setAttribute('aria-hidden', 'true');
    if (at < 0) return [];
    const next = data['идёт'] && data['шаги'][at + 1];
    return [steps, make(ui, 'div', 'where', make(ui, 'span', TONE[data['тон']], `Этап ${at + 1} из ${data['шаги'].length}: ${data['шаги'][at]['имя']}`),
      next ? make(ui, 'span', '', `дальше: ${next['имя'].toLowerCase()}`) : null)];
  }

  function refusal(ui, data) {
    return [
      make(ui, 'p', 'text bad', data['почему']),
      data['где'] ? make(ui, 'p', 'soft', `Остановился на шаге: ${data['где']}`) : null,
      checks(ui, data['что']),
      ticking(ui, 'p', 'soft', (now) => `Это было ${when(data['ts'], now)}`),
      data['теперь'] ? make(ui, 'p', 'text', `Сейчас: ${data['теперь']}`) : null,
    ];
  }

  function release(ui, data) {
    const last = data['последний'];
    const cargo = data['войдёт'];
    const more = data['войдёт_ещё'] ? [`и ещё ${data['войдёт_ещё']}`] : [];
    return make(ui, 'section', '', make(ui, 'h2', '', 'Выпуск'), make(ui, 'div', 'box',
      make(ui, 'p', `name ${data['идёт'] || data['тон'] === 'беда' ? TONE[data['тон']] : ''}`, data['сейчас']),
      ...releaseSteps(ui, data),
      data['идёт'] ? ticking(ui, 'p', 'soft', (now) => `На этом этапе ${span(now - data['этап_с'])}, всего ${span(now - data['с'])}`) : null,
      ...(data['отказ'] && !data['идёт'] ? refusal(ui, data['отказ']) : []),
      last ? ticking(ui, 'p', 'text', (now) => `Последний: ${last['тег']}, вышел ${when(last['ts'], now)}`) : make(ui, 'p', 'text', 'Выпусков в журнале ещё нет'),
      ticking(ui, 'p', 'text', (now) => `Следующий: ${data['следующий'][0].toLowerCase()}${data['следующий'].slice(1)}${data['следующий_до'] ? ` ${when(data['следующий_до'], now).replace(/^в /, '')}` : ''}`),
      cargo.length ? fold(ui, 'войдёт', `${data['идёт'] ? 'Что в нём' : 'Что войдёт'}: ${cargo.length + data['войдёт_ещё']}`,
        (node) => node.appendChild(list(ui, [...cargo, ...more]))) : null));
  }

  function deploy(ui, data) {
    const last = data['последний'];
    const mark = data['метка'];
    return make(ui, 'section', '', make(ui, 'h2', '', 'Установка на этот сервер'), make(ui, 'div', 'box',
      make(ui, 'p', 'name', data['сейчас']),
      data['идёт'] && data['с'] ? lasts(ui, 'p', 'soft', data['с'], 'Идёт ') : null,
      last ? ticking(ui, 'p', `text ${last['успех'] ? 'work' : 'bad'}`, (now) => `Последняя ${last['успех'] ? 'прошла' : 'не прошла'}, ${when(last['ts'], now)}`) : null,
      last && last['итог'] ? make(ui, 'p', 'soft', last['итог']) : null,
      mark ? ticking(ui, 'p', 'text', (now) => `Последняя отметка об установке — ${when(mark['ts'], now)}. Чем она кончилась, не записано`) : null));
  }

  // ── история ────────────────────────────────────────────────────────────
  function event(ui, item) {
    const [name, tone] = KIND[item['вид']] || [item['вид'], ''];
    const items = item['список'] || [];
    const more = item['ещё'] ? [`и ещё ${item['ещё']}`] : [];
    return make(ui, 'div', 'event', make(ui, 'time', '', clock(item['ts'])), make(ui, 'div', '',
      make(ui, 'p', `badge ${tone}`, name + (item['раз'] > 1 ? `, ${item['раз']} раз подряд`.replace(/([234]) раз /, '$1 раза ') : '')),
      make(ui, 'p', '', item['заголовок']),
      item['зачем'] || item['пометка'] ? make(ui, 'p', 'soft', item['зачем'] || item['пометка']) : null,
      item['текст'] ? make(ui, 'p', `soft ${tone}`, item['текст']) : null,
      item['где'] ? make(ui, 'p', 'soft', `Остановился на шаге: ${item['где']}`) : null,
      checks(ui, item['что']),
      item['с'] ? make(ui, 'p', 'soft', `Занял ${span(item['ts'] - item['с'])}`) : null,
      items.length ? fold(ui, `выпуск:${item['ts']}`, `Что в нём: ${items.length + (item['ещё'] || 0)}`,
        (node) => node.appendChild(list(ui, [...items, ...more]))) : null));
  }

  function days(ui, items) {
    const nodes = [];
    let day = null;
    for (const item of items) {
      if (dayOf(item['ts']) !== day) {
        day = dayOf(item['ts']);
        const word = day === dayOf(ui.now()) ? 'Сегодня' : day === dayOf(ui.now() - 86400) ? 'Вчера' : day;
        nodes.push(make(ui, 'h3', '', word));
      }
      nodes.push(event(ui, item));
    }
    return nodes;
  }

  function history(ui, snap) {
    const chips = make(ui, 'div', 'chips', ...Object.keys(FILTERS).map((name) => {
      const chip = make(ui, 'button', ui.filter === name ? 'выбрано' : '', name[0].toUpperCase() + name.slice(1));
      chip.addEventListener('click', () => { ui.filter = name; ui.shown = HISTORY_STEP; ui.redraw(); });
      return chip;
    }));
    const kinds = FILTERS[ui.filter];
    const { recent, older } = ui.past;
    const found = [...(recent || []), ...(older || [])].filter((i) => !kinds || kinds.includes(i['вид']));
    const nodes = recent ? days(ui, found.slice(0, ui.shown)) : [make(ui, 'p', 'soft', 'История загружается')];
    if (recent && !nodes.length) nodes.push(make(ui, 'p', 'soft', 'Сегодня и вчера записей нет'));
    // Длинная лента на телефоне не листается: показана порция, дальше — по нажатию, старое — отдельной загрузкой.
    const hidden = found.length > ui.shown;
    if (hidden || (snap['раньше'] && !older)) {
      const more = make(ui, 'button', 'more', hidden ? 'Показать ещё' : 'Показать, что было раньше');
      more.addEventListener('click', () => {
        ui.shown += HISTORY_STEP;
        if (hidden) ui.redraw(); else ui.loadOlder();
      });
      nodes.push(make(ui, 'p', 'text', more));
    }
    return make(ui, 'section', '', make(ui, 'h2', '', 'История'), chips, ...nodes);
  }

  // ── страница ───────────────────────────────────────────────────────────
  // Возраст данных: сколько им было в ответе плюс сколько прошло с ответа. Часы телефона не участвуют.
  const ageOf = (ui) => ui.snap['возраст_с'] + (ui.clock() - ui.gotAt) / 1000;
  // Панель ответила отказом — свежесть нарисованного больше ничем не подтверждена.
  const isStale = (ui) => ui.refused || ageOf(ui) > (ui.snap['порог_с'] || STALE_PERIODS * ui.snap['период_с']);

  function headline(ui, line) {
    const text = (now) => line['текст'] + (line['с'] ? `, ${span(now - line['с'])}` : '');
    return make(ui, 'div', 'box',
      ticking(ui, 'p', `big ${TONE[line['тон']] || ''}`, text),
      line['почему'] ? make(ui, 'p', 'text', line['почему']) : null,
      line['выпуск'] ? make(ui, 'p', 'text', `Идёт выпуск: ${line['выпуск'][0].toLowerCase()}${line['выпуск'].slice(1)}`) : null,
      ticking(ui, 'p', 'soft', (now) => (line['слияние'] ? `Последняя ветка принята ${when(line['слияние'], now)}` : 'За неделю ни одной ветки не принято')));
  }

  function staleMark(ui) {
    const node = ticking(ui, 'p', 'alarm', () => `Данные устарели: им ${span(ageOf(ui))}. Что происходит сейчас, неизвестно`);
    const update = () => {
      const stale = isStale(ui);
      node.hidden = !stale;
      ui.root.classList.toggle('stale', stale);
    };
    update();
    ui.ticks.push(update);
    return node;
  }

  function render(ui) {
    const snap = ui.snap;
    ui.ticks = [];
    ui.narrow = (ui.root.clientWidth || 1200) <= NARROW_PX;
    const live = make(ui, 'div', 'live', headline(ui, snap['сейчас']), plan(ui),
      make(ui, 'div', 'cols', queue(ui, snap), make(ui, 'div', '', release(ui, snap['выпуск']), deploy(ui, snap['выкаты']))));
    ui.root.replaceChildren(
      staleMark(ui),
      ...snap['беды'].map((text) => make(ui, 'p', 'alarm', text)),
      live,
      ticking(ui, 'p', 'soft', () => `Обновляется само. Данным ${span(ageOf(ui))}`),
      history(ui, snap));
  }

  // Одинаковый по сути снимок страницу не перерисовывает: палец и выделение остаются на месте.
  function signature(snap) {
    const same = { ...snap };
    for (const key of ['снято', 'возраст_с', 'устарел']) delete same[key];
    return JSON.stringify(same);
  }

  function newUi(doc, root, clockMs) {
    const ui = { doc, root, clock: clockMs || (() => Date.now()), ticks: [], open: new Set(), filter: 'всё', shown: HISTORY_STEP,
      snap: null, drawn: '', gotAt: 0, past: { recent: null, older: null, seal: '' }, plan: { body: null, seal: '' }, loadOlder: () => {} };
    // Время сервера: снимок плюс прошедшее, чтобы сбитые часы телефона не врали в минутах.
    ui.now = () => Date.parse(ui.snap['снято']) / 1000 + ageOf(ui);
    ui.redraw = () => render(ui);
    return ui;
  }

  function show(ui, snap) {
    ui.snap = snap;
    ui.refused = false;
    ui.gotAt = ui.clock();
    const drawn = signature(snap);
    if (drawn !== ui.drawn) { ui.drawn = drawn; render(ui); } else tick(ui);
  }

  const tick = (ui) => ui.ticks.forEach((update) => update());

  function message(ui, text) {
    ui.drawn = '';
    ui.ticks = [];
    ui.root.replaceChildren(make(ui, 'p', 'alarm', text));
  }

  function trouble(status, body) {
    if (status === 401) return 'Войдите: нажмите «Карта» в чате ещё раз';
    if (body && body['нет данных']) return 'Данных о ветках ещё нет: сборщик их не записал';
    return 'Панель не отвечает как обычно, пробую снова';
  }

  function tabs(win, doc) {
    const buttons = [...doc.querySelectorAll('#vkladki button')];
    const pick = (name) => {
      for (const button of buttons) {
        const on = button.getAttribute('data-tab') === name;
        button.setAttribute('class', on ? 'выбрано' : '');
        doc.getElementById(button.getAttribute('data-tab')).hidden = !on;
      }
      // Хранилища во фрейме может не быть: тогда вкладка просто не запомнится.
      try { win.localStorage.setItem(TAB_KEY, name); } catch (error) { /* вкладка не запомнится */ }
      doc.dispatchEvent(new win.Event('tabchange'));
    };
    buttons.forEach((button) => button.addEventListener('click', () => pick(button.getAttribute('data-tab'))));
    let saved = null;
    try { saved = win.localStorage.getItem(TAB_KEY); } catch (error) { saved = null; }
    if (buttons.some((button) => button.getAttribute('data-tab') === saved)) pick(saved);
  }

  function start(win, doc) {
    const ui = newUi(doc, doc.getElementById('vetki'));
    const tg = new URLSearchParams((win.location.hash || '').slice(1)).get('tgWebAppData');
    const headers = tg ? { Authorization: 'tma ' + tg } : {};
    let delay = POLL_MS;
    let timer = null;

    async function get(path) {
      const res = await win.fetch(path, { headers, credentials: 'same-origin' });
      return { status: res.status, body: await res.json() };
    }

    async function loadRecent(seal) {
      const got = await get('/puls/vetki/istoria');
      if (got.status !== 200) return;
      ui.past.recent = got.body['история'];
      ui.past.seal = seal;
      ui.redraw();
    }

    async function loadPlan(seal) {
      const got = await get('/puls/vetki/plan');
      if (got.status !== 200) return;
      ui.plan = { body: got.body['план'], seal };
      ui.redraw();
    }

    ui.loadOlder = async () => {
      const got = await get('/puls/vetki/ranshe').catch(() => null);
      if (!got || got.status !== 200) return;
      ui.past.older = got.body['история'];
      ui.redraw();
    };

    async function poll() {
      timer = null;
      if (doc.hidden || ui.root.hidden) return;
      try {
        const { status, body } = await get('/puls/vetki');
        delay = status === 200 ? POLL_MS : Math.min(MAX_PAUSE_MS, delay * 2);
        if (status === 200) {
          show(ui, body);
          if (body['печать_плана'] !== ui.plan.seal) await loadPlan(body['печать_плана']);
          if (body['печать_истории'] !== ui.past.seal) await loadRecent(body['печать_истории']);
        } else if (ui.snap && status !== 401) {      // показанное остаётся на месте с пометкой: пустая страница говорит меньше
          ui.refused = true;
          tick(ui);
        } else message(ui, trouble(status, body));
      } catch (error) {
        delay = Math.min(MAX_PAUSE_MS, delay * 2);
        // Нарисованное остаётся: его возраст растёт, и пометка «устарели» встанет сама.
        if (!ui.snap) message(ui, 'Нет связи с панелью, пробую снова');
      }
      timer = win.setTimeout(poll, delay);
    }

    const wake = () => {
      if (doc.hidden || ui.root.hidden) {
        if (timer) win.clearTimeout(timer);
        timer = null;
      } else if (!timer) poll();
    };
    doc.addEventListener('visibilitychange', wake);
    doc.addEventListener('tabchange', wake);
    win.setInterval(() => { if (!ui.root.hidden && ui.drawn) tick(ui); }, TICK_MS);
    tabs(win, doc);
    wake();
  }

  return { newUi, show, tick, message, trouble, span, when, start };
}));
