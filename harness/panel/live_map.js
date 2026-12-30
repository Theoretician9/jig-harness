'use strict';
// Рисунок живой карты работы (страница /puls). Ванильный JS без внешних загрузок.
// Строки данных кладутся ТОЛЬКО текстовыми узлами (textContent) и createElementNS:
// имя задачи или путь файла приходят из журналов и могут нести разметку.
// Под node модуль отдаёт функции для пробы и ничего не запускает; в браузере
// стартует сам и рисует в #karta.
(function (factory) {
  const lib = factory();
  if (typeof module !== 'undefined' && module.exports) module.exports = lib;
  else lib.start(window, document);
}(function () {
  const SVG = 'http://www.w3.org/2000/svg';
  const LOGIN = 'Войдите: нажмите «Карта» в чате ещё раз';
  const NOT_BUILT = 'Карта ещё не собрана: сборщик не запускался';
  const STATE_COLOR = {
    error: '#ef4444', refused: '#eab308', active: '#22c55e', quiet: '#4b5563',
    owner: '#3b82f6', fuel: '#38bdf8', waiting: '#eab308', release: '#ff5a1f',
  };
  const EDGE_COLOR = { idle: '#4b5563', live: '#22c55e' };
  const POLL_MS = 5000;
  const MAX_PAUSE_MS = 60000;
  const DOT_MS = 1500;
  const FLASH_MS = 600;
  // Ширина корня, а не экрана: телефон 412 даёт ~376, планшет боком — больше 600.
  const NARROW_PX = 600;
  // Телефон: всё не влезает — блок несёт главное, остальное по нажатию; карта двигается и масштабируется.
  const PHONE_PX = 480;
  // Доля экрана под карту: ниже должна оставаться полоса подробностей, по которой листается страница.
  const MAP_SCREEN_SHARE = 0.7;
  const ZOOM_STEP = 1.2;
  const MIN_ZOOM = 0.2;
  const MAX_ZOOM = 4;
  // Сдвиг пальца больше этого — перетаскивание, а не нажатие по блоку.
  const DRAG_PX = 6;
  // Наконечник на экране не мельче этого при любом масштабе: иначе не видно, куда ведёт связь.
  const MARKER_PX = 9;
  const DIM_OPACITY = 0.15;
  const PAD = 12;
  const ARROW_GAP = 3;
  // Оценка ширины знака: по ней сводка переносится по словам, не вылезая из блока.
  const CHAR_PX = 6.5;
  const LINE_H = 16;
  const MAX_LINES = 3;
  const OBJECT_TOP = 44;
  const MIN_CELL_H = 84;
  const EDGE_OPACITY = { idle: 0.5, live: 1 };
  const LANE_PX = 8;
  const DASH = '6 4';
  const SAMPLE_PX = 4;
  const CLEAR_PX = 4;
  const BEND_COST = 30;
  const FUEL_WARN = 80;
  const LEGEND_LINE_PX = 28;
  const LEGEND_ROW = 22;

  // ── разметка ───────────────────────────────────────────────────────────
  function el(doc, tag, attrs, text) {
    const node = doc.createElementNS(SVG, tag);
    for (const key of Object.keys(attrs || {})) node.setAttribute(key, attrs[key]);
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function label(doc, x, y, text, attrs) {
    return el(doc, 'text', Object.assign({ x, y }, attrs), text);
  }

  function clip(text, max) {
    const s = String(text === null || text === undefined ? '' : text);
    return s.length > max ? s.slice(0, max - 1) + '…' : s;
  }

  // ── числа и время для человека ─────────────────────────────────────────
  function pad2(n) { return String(n).padStart(2, '0'); }

  // Часы зрителя, а не строки: смещение у снимка и у токенов бывает разным.
  function localTime(iso) {
    const d = new Date(Date.parse(iso));
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}:${pad2(d.getSeconds())}`;
  }

  function humanAge(seconds) {
    const minutes = Math.floor(seconds / 60);
    if (minutes < 1) return 'меньше минуты';
    if (minutes < 60) return `${minutes} мин`;
    const rest = minutes % 60;
    return rest ? `${Math.floor(minutes / 60)} ч ${rest} мин` : `${Math.floor(minutes / 60)} ч`;
  }

  function secondsSince(iso, now) { return (now - Date.parse(iso)) / 1000; }

  function dayTime(iso) {
    const d = new Date(Date.parse(iso));
    return `${pad2(d.getDate())}.${pad2(d.getMonth() + 1)} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }

  // ── что сказать, когда карты нет ───────────────────────────────────────
  function staleSeconds(body) {
    return Math.round((Date.now() - Date.parse(body['снято'])) / 1000);
  }

  function stateText(response) {
    const body = response.body || {};
    // Причина отказа — от службы: без неё «Войдите» на копии не говорит, чего не хватило.
    if (response.status === 401) return body['причина'] ? `${LOGIN} · ${body['причина']}` : LOGIN;
    if (response.status === 503) return NOT_BUILT;
    if (body['устарел']) return `данные устарели: ${staleSeconds(body)} с`;
    return null;
  }

  // Пауза опроса: 429 удваивает её до потолка, любой другой ответ — обычный ритм.
  function nextDelay(prev, status) {
    return status === 429 ? Math.min(prev * 2, MAX_PAUSE_MS) : POLL_MS;
  }

  // Сравнивается момент времени, а не строка: смещение пояса у событий может быть разным.
  function newEvents(snapshot, lastTs) {
    const last = lastTs ? Date.parse(lastTs) : -Infinity;
    return (snapshot['события'] || []).filter((e) => Date.parse(e.ts) > last);
  }

  // Самое позднее ts среди событий (порядок в снимке не гарантирован).
  function latest(events, fallback) {
    return events.reduce((best, e) => (Date.parse(e.ts) > Date.parse(best) ? e.ts : best), fallback);
  }

  // Слово длиннее блока (id без пробелов) режется по знакам: иначе выйдет за рамку.
  function splitLong(word, maxChars) {
    const size = Math.max(1, maxChars);
    const pieces = [];
    for (let i = 0; i < word.length; i += size) pieces.push(word.slice(i, i + size));
    return pieces;
  }

  // Строки, перенесённые по словам под ширину в знаках: длинная строка не режется «…»,
  // а занимает несколько строк.
  function wrapLines(lines, maxChars) {
    const rows = [];
    for (const line of lines) {
      let row = '';
      for (const word of String(line).split(/\s+/).filter(Boolean).flatMap((w) => splitLong(w, maxChars))) {
        if (row && row.length + 1 + word.length > maxChars) { rows.push(row); row = word; }
        else row = row ? `${row} ${word}` : word;
      }
      if (row) rows.push(row);
    }
    return rows;
  }

  function box(x, y, w, h) { return { x, y, w, h, cx: x + w / 2, cy: y + h / 2 }; }

  // ── фигуры и знаки: рисунок в таблице, цвет — у фигуры свой ─────────────
  const FIGURES = {
    'фигурка': [['circle', { cx: 24, cy: 14, r: 9, fill: '#3b82f6' }], ['path', { d: 'M6 45 C6 27 42 27 42 45 Z', fill: '#3b82f6' }]],
    'звезда': [['polygon', { points: '24,3 30,18 46,19 34,29 38,45 24,36 10,45 14,29 2,19 18,18', fill: '#22c55e' }]],
    'доска': [
      ['rect', { x: 3, y: 3, width: 42, height: 42, rx: 4, fill: 'none', stroke: '#9ca3af', 'stroke-width': 3 }],
      ['rect', { x: 9, y: 10, width: 8, height: 28, rx: 2, fill: '#9ca3af' }],
      ['rect', { x: 20, y: 10, width: 8, height: 28, rx: 2, fill: '#22c55e' }],
      ['rect', { x: 31, y: 10, width: 8, height: 28, rx: 2, fill: '#3b82f6' }],
    ],
    'фигурки': [
      ['circle', { cx: 24, cy: 11, r: 6, fill: '#7c5cff' }], ['path', { d: 'M13 27 C13 16 35 16 35 27 Z', fill: '#7c5cff' }],
      ['circle', { cx: 10, cy: 31, r: 5, fill: '#7c5cff' }], ['path', { d: 'M1 45 C1 34 19 34 19 45 Z', fill: '#7c5cff' }],
      ['circle', { cx: 38, cy: 31, r: 5, fill: '#14b8a6' }], ['path', { d: 'M29 45 C29 34 47 34 47 45 Z', fill: '#14b8a6' }],
    ],
    'щит': [
      ['path', { d: 'M24 3 L42 10 V24 C42 35 34 42 24 46 C14 42 6 35 6 24 V10 Z', fill: '#22c55e' }],
      ['path', { d: 'M15 24 L22 31 L34 17', fill: 'none', stroke: '#0f1115', 'stroke-width': 4 }],
    ],
    'воронка': [['polygon', { points: '3,5 45,5 28,26 28,43 20,47 20,26', fill: '#9ca3af' }]],
    'ракета': [
      ['path', { d: 'M24 2 C35 12 36 28 31 40 H17 C12 28 13 12 24 2 Z', fill: '#ff7a3d' }],
      ['circle', { cx: 24, cy: 18, r: 4, fill: '#0f1115' }],
      ['polygon', { points: '17,32 6,44 17,40', fill: '#ff5a1f' }],
      ['polygon', { points: '31,32 42,44 31,40', fill: '#ff5a1f' }],
    ],
    'стойка': [3, 18, 33].flatMap((y) => [
      ['rect', { x: 4, y, width: 40, height: 12, rx: 3, fill: '#4b5563' }],
      ['circle', { cx: 37, cy: y + 6, r: 2.5, fill: '#22c55e' }],
    ]),
    'шкала': [
      ['circle', { cx: 24, cy: 26, r: 20, fill: '#1d2028', stroke: '#38bdf8', 'stroke-width': 3 }],
      ['line', { x1: 24, y1: 26, x2: 33, y2: 12, stroke: '#e5e7eb', 'stroke-width': 3 }],
      ['circle', { cx: 24, cy: 26, r: 3, fill: '#e5e7eb' }],
    ],
  };

  // Знак связи: 16×16, место цвета связи — PAINT.
  const PAINT = '@';
  const INK = '#0f1115';
  const LINK_SIGNS = {
    'конверт': [
      ['rect', { x: 0, y: 2, width: 16, height: 12, rx: 2, fill: PAINT }],
      ['path', { d: 'M1 4 L8 10 L15 4', fill: 'none', stroke: INK, 'stroke-width': 1.4 }],
    ],
    'карточка': [
      ['rect', { x: 1, y: 1, width: 14, height: 14, rx: 2, fill: PAINT }],
      ['line', { x1: 4, y1: 6, x2: 12, y2: 6, stroke: INK, 'stroke-width': 1.4 }],
      ['line', { x1: 4, y1: 10, x2: 10, y2: 10, stroke: INK, 'stroke-width': 1.4 }],
    ],
    'квадрат': [['rect', { x: 2, y: 2, width: 12, height: 12, rx: 2, fill: PAINT }]],
    'коробка': [
      ['rect', { x: 1, y: 5, width: 14, height: 10, rx: 1, fill: PAINT }],
      ['rect', { x: 0, y: 1, width: 16, height: 4, rx: 1, fill: PAINT }],
    ],
    'молния': [['polygon', { points: '9,0 2,9 7,9 6,16 14,6 9,6', fill: PAINT }]],
  };
  const SIGN_FALLBACK = LINK_SIGNS['квадрат'];
  const LINK_SIGN_PX = 16;

  function drawFigure(doc, parent, name, x, y, size) {
    const shapes = FIGURES[name];
    if (!Array.isArray(shapes)) return;
    // Свой размер в style: правило страницы «#karta svg» растягивает вложенный svg на всю ширину.
    const figure = el(doc, 'svg', { 'data-figure': name, x, y, width: size, height: size, viewBox: '0 0 48 48', style: `width:${size}px;height:${size}px` });
    shapes.forEach(([tag, attrs]) => figure.appendChild(el(doc, tag, attrs)));
    parent.appendChild(figure);
  }

  function drawLinkSign(doc, parent, name, colour, cx, cy, id) {
    const shapes = Array.isArray(LINK_SIGNS[name]) ? LINK_SIGNS[name] : SIGN_FALLBACK;
    const sign = el(doc, 'g', { 'data-link-sign': id, transform: `translate(${r1(cx - LINK_SIGN_PX / 2)} ${r1(cy - LINK_SIGN_PX / 2)})` });
    shapes.forEach(([tag, attrs]) => {
      const painted = {};
      for (const key of Object.keys(attrs)) painted[key] = attrs[key] === PAINT ? colour : attrs[key];
      sign.appendChild(el(doc, tag, painted));
    });
    parent.appendChild(sign);
  }

  // ── то, что лежит внутри блока объекта ─────────────────────────────────
  const TASK_COLUMNS = [
    { key: 'plan', name: 'план', color: '#9ca3af' }, { key: 'wip', name: 'в работе', color: '#22c55e' },
    { key: 'test', name: 'ждёт', color: '#eab308' }, { key: 'done', name: 'готово', color: '#3b82f6' },
  ];
  const COLUMN_H = 54;
  const COLUMN_GAP = 6;
  const TREE_ROW = 22;
  const TREE_INDENT = 14;
  const SEAT_PX = 14;
  const SEAT_GAP = 4;
  const DOT_PITCH = 10;
  const BAR_ROW = 22;
  const GAUGE_R = 36;
  const GAUGE_H = GAUGE_R + 14;
  const SOFT_FILL = '#2d323d';

  const arcPath = (cx, cy, r, share) => {
    const turn = Math.PI * Math.min(Math.max(share, 0), 1);
    return `M${r1(cx - r)} ${r1(cy)} A${r} ${r} 0 0 1 ${r1(cx - r * Math.cos(turn))} ${r1(cy - r * Math.sin(turn))}`;
  };

  function drawTaskColumns(doc, g, cell, top, statuses) {
    const perRow = cell.narrow ? 2 : TASK_COLUMNS.length;
    const w = (cell.w - 24 - (perRow - 1) * COLUMN_GAP) / perRow;
    TASK_COLUMNS.forEach((col, i) => {
      const x = cell.x + 12 + (i % perRow) * (w + COLUMN_GAP);
      const y = top + Math.floor(i / perRow) * (COLUMN_H + COLUMN_GAP);
      const node = el(doc, 'g', { 'data-column': col.key });
      node.appendChild(el(doc, 'rect', { x: r1(x), y, width: r1(w), height: COLUMN_H, rx: 6, fill: '#1d2028', stroke: SOFT_FILL }));
      node.appendChild(label(doc, r1(x + w / 2), y + 16, col.name, { 'text-anchor': 'middle', class: 'тихо' }));
      node.appendChild(label(doc, r1(x + w / 2), y + 42, String(statuses[col.key] || 0),
        { 'text-anchor': 'middle', style: `font-size:22px;font-weight:700;fill:${col.color}` }));
      g.appendChild(node);
    });
  }

  function drawHelperTree(doc, g, cell, top, tree) {
    const rows = agentRows(tree).filter((row) => row.agent);
    const centre = new Map();
    rows.forEach((row, i) => {
      const x = cell.x + 12 + row.depth * TREE_INDENT;
      const y = top + i * TREE_ROW + 14;
      centre.set(row.agent['вызов'], { x: x + 6, y: y - 4 });
      const node = el(doc, 'g', { 'data-helper': row.agent['вызов'], 'data-parent': row.parent });
      const up = centre.get(row.parent);
      if (up) node.appendChild(el(doc, 'path', { d: `M${r1(up.x)} ${r1(up.y + 7)} V${r1(y - 4)} H${r1(x - 1)}`, fill: 'none', stroke: '#6b7280' }));
      node.appendChild(el(doc, 'circle', { cx: x + 6, cy: y - 9, r: 3, fill: '#7c5cff' }));
      node.appendChild(el(doc, 'path', { d: `M${x} ${y + 1} C${x} ${y - 6} ${x + 12} ${y - 6} ${x + 12} ${y + 1} Z`, fill: '#7c5cff' }));
      const room = Math.floor((cell.w - 24 - row.depth * TREE_INDENT - 20) / CHAR_PX);
      node.appendChild(label(doc, x + 20, y, clip(`${row.agent['этап']} · ${row.agent['модель']}`, room)));
      g.appendChild(node);
    });
  }

  // Машина: полоса нагрузки, клетки мест пула, точки сторожей (молчащая — красная).
  function drawMachineInside(doc, g, cell, top, inside) {
    const x = cell.x + 12;
    const w = cell.w - 24;
    const share = Math.min(inside['нагрузка'] / inside['ядер'], 1);
    g.appendChild(el(doc, 'rect', { 'data-load-track': '1', x, y: top, width: w, height: 8, rx: 4, fill: SOFT_FILL }));
    g.appendChild(el(doc, 'rect', { 'data-load-fill': '1', x, y: top, width: r1(w * share), height: 8, rx: 4, fill: share > 0.7 ? '#eab308' : '#22c55e' }));
    const seats = inside['места'] || { занято: 0, всего: 0 };
    const perRow = Math.max(1, Math.floor((w + SEAT_GAP) / (SEAT_PX + SEAT_GAP)));
    for (let i = 0; i < seats['всего']; i += 1) {
      g.appendChild(el(doc, 'rect', {
        'data-seat': i, 'data-busy': i < seats['занято'] ? '1' : '0', rx: 3, width: SEAT_PX, height: SEAT_PX,
        x: x + (i % perRow) * (SEAT_PX + SEAT_GAP), y: top + BAR_ROW + Math.floor(i / perRow) * (SEAT_PX + SEAT_GAP),
        fill: i < seats['занято'] ? '#22c55e' : SOFT_FILL,
      }));
    }
    const dotsTop = top + BAR_ROW + seatRows(seats['всего'], w) * (SEAT_PX + SEAT_GAP) + 6;
    const watch = inside['сторожа'] || { живы: 0, молчат: [] };
    const dots = Array.from({ length: watch['живы'] }, () => 'ok').concat(watch['молчат']);
    const dotsPerRow = Math.max(1, Math.floor(w / DOT_PITCH));
    dots.forEach((name, i) => {
      const silent = i >= watch['живы'];
      g.appendChild(el(doc, 'circle', {
        'data-watch': name, 'data-silent': silent ? '1' : '0', r: 3.5, fill: silent ? '#ef4444' : '#22c55e',
        cx: r1(x + 4 + (i % dotsPerRow) * DOT_PITCH), cy: dotsTop + 4 + Math.floor(i / dotsPerRow) * DOT_PITCH,
      }));
    });
  }

  const seatRows = (count, width) => Math.ceil(count / Math.max(1, Math.floor((width + SEAT_GAP) / (SEAT_PX + SEAT_GAP))));

  function machineHeight(inside, cell) {
    const w = cell.w - 24;
    const watch = inside['сторожа'] || { живы: 0, молчат: [] };
    const dotRows = Math.ceil((watch['живы'] + watch['молчат'].length) / Math.max(1, Math.floor(w / DOT_PITCH)));
    return BAR_ROW + seatRows((inside['места'] || {})['всего'] || 0, w) * (SEAT_PX + SEAT_GAP) + 6 + dotRows * DOT_PITCH + 4;
  }

  function drawFuelGauge(doc, g, cell, top, share) {
    const cx = cell.x + 16 + GAUGE_R;
    const cy = top + GAUGE_R + 4;
    const gauge = el(doc, 'g', { 'data-gauge': 'fuel', 'data-value': String(share) });
    gauge.appendChild(el(doc, 'path', { d: arcPath(cx, cy, GAUGE_R, 1), fill: 'none', stroke: SOFT_FILL, 'stroke-width': 9 }));
    gauge.appendChild(el(doc, 'path', { 'data-gauge-fill': '1', d: arcPath(cx, cy, GAUGE_R, share / 100), fill: 'none', stroke: share >= FUEL_WARN ? '#eab308' : '#38bdf8', 'stroke-width': 9 }));
    g.appendChild(gauge);
  }

  // Аккаунт словами: идущий — доля и сброс его окна, в лимите — до когда, прочий — свободен.
  const accountState = (a) => (a['сейчас'] ? 'now' : a['в_лимите'] ? 'limit' : 'free');
  function accountWords(a) {
    if (a['сейчас']) {
      return ['сейчас', typeof a['доля'] === 'number' ? `${Math.round(a['доля'])} %` : null, a['сброс'] ? `сброс ${dayTime(a['сброс'])}` : null]
        .filter(Boolean).join(' · ');
    }
    if (a['в_лимите']) return a['сброс'] ? `в лимите до ${dayTime(a['сброс'])}` : 'в лимите';
    return 'свободен';
  }
  const ACCOUNT_COLOR = { now: STATE_COLOR.fuel, limit: STATE_COLOR.waiting, free: null };

  function fuelRows(inner, cell) {
    const chars = Math.floor((cell.w - 24) / CHAR_PX);
    const list = Array.isArray(inner['аккаунты']) ? inner['аккаунты'] : [];
    const rows = list.length
      ? list.map((a) => ({ attrs: { 'data-account': a['имя'], 'data-account-state': accountState(a) }, lines: wrapLines([`${a['имя']} · ${accountWords(a)}`], chars) }))
      : [{ attrs: { 'data-accounts': 'none' }, lines: ['аккаунты: нет данных'] }];
    const go = inner['переход'];
    const words = go ? `переход → ${go['куда']}${go['идёт'] ? ' идёт' : ' (план)'}` : 'переход не планируется';
    return rows.concat([{ attrs: { 'data-switch': go ? (go['идёт'] ? 'going' : 'plan') : 'none' }, lines: wrapLines([words], chars) }]);
  }

  const gaugeHeight = (inner) => (typeof inner['доля'] === 'number' ? GAUGE_H + 8 : 0);
  const fuelHeight = (inner, cell) => gaugeHeight(inner) + fuelRows(inner, cell).reduce((n, row) => n + row.lines.length, 0) * LINE_H;

  function drawFuelInside(doc, g, cell, top, inner) {
    if (typeof inner['доля'] === 'number') drawFuelGauge(doc, g, cell, top, inner['доля']);
    let y = top + gaugeHeight(inner) + 12;
    for (const row of fuelRows(inner, cell)) {
      const node = el(doc, 'g', row.attrs);
      const colour = ACCOUNT_COLOR[row.attrs['data-account-state']];
      row.lines.forEach((line, i) => node.appendChild(label(doc, cell.x + 12, y + i * LINE_H, line, colour ? { style: `fill:${colour}` } : { class: 'тихо' })));
      y += row.lines.length * LINE_H;
      g.appendChild(node);
    }
  }

  // Что и как лежит внутри блока: откуда брать данные, сколько места, чем рисовать.
  const INSIDE = {
    tasks: { data: (inner) => inner['статусы'], height: (d, c) => (c.narrow ? 2 : 1) * COLUMN_H + (c.narrow ? COLUMN_GAP : 0), draw: drawTaskColumns },
    helpers: { data: (inner) => (inner['дерево'] && inner['дерево'].length ? inner['дерево'] : null), height: (d) => d.length * TREE_ROW, draw: drawHelperTree },
    machine: { data: (inner) => (typeof inner['ядер'] === 'number' && typeof inner['нагрузка'] === 'number' ? inner : null), height: machineHeight, draw: drawMachineInside },
    // Список аккаунтов рисуется и без данных: «нет данных» честнее пустого места.
    fuel: { data: (inner) => inner, height: fuelHeight, draw: drawFuelInside },
  };

  function insideOfObject(obj, cell) {
    const spec = INSIDE[obj.id];
    const data = spec ? spec.data(obj['внутри'] || {}) : null;
    return data === null || data === undefined ? null : { spec, data, height: spec.height(data, cell) };
  }

  // ── объекты круга 5 ────────────────────────────────────────────────────
  // Блок объекта несёт его в поле part: роутер и сцена ищут блоки по cell.part.id.
  // Сверху вниз: фигура с именем, крупное число, подпись, внутренность, строки, плашка.
  // Ряды и столбцы в данных с единицы, внутри — с нуля.
  const NAME_CHAR_PX = 7.6;
  const SELECTED_FRAME_PX = 4;
  const FIGURE_PX = { wide: 52, narrow: 32 };

  // Размеры блока ширины cellW; compact — только главное (телефон): подпись одной строкой,
  // строки и внутренность — в подробностях, иначе девять блоков не помещаются в экран.
  function sizeCell(obj, cellW, narrow, compact) {
    const figure = narrow ? FIGURE_PX.narrow : FIGURE_PX.wide;
    const nameRows = wrapLines([obj['имя'] || ''], narrow ? Math.floor((cellW - 34 - figure) / NAME_CHAR_PX) : Infinity);
    const nameTop = 22 + Math.max(0, (figure - nameRows.length * LINE_H) / 2);
    const headH = Math.max(figure + 14, nameTop + (nameRows.length - 1) * LINE_H + 8);
    const numberY = headH + 22;
    const captionChars = Math.floor((cellW - 24) / CHAR_PX);
    const caption = compact ? [clip(obj['подпись'] || '', captionChars)] : wrapLines([obj['подпись'] || ''], captionChars);
    const captionEnd = numberY + 20 + (caption.length - 1) * LINE_H;
    const rows = compact ? [] : wrapLines((obj['строки'] || []).slice(0, MAX_LINES), Math.floor((cellW - 24) / CHAR_PX));
    const inside = compact ? null : insideOfObject(obj, { w: cellW, narrow });
    const insideTop = captionEnd + 12;
    const rowsTop = inside ? insideTop + inside.height + 18 : captionEnd + 20;
    const bodyEnd = rows.length ? rowsTop + (rows.length - 1) * LINE_H : inside ? insideTop + inside.height : captionEnd;
    const h = bodyEnd + 12 + (obj['плашка'] ? 28 : 0);
    return { part: obj, w: cellW, narrow, figure, nameRows, nameTop, numberY, caption, rows, inside, insideTop, rowsTop, h };
  }

  function layoutObjects(objects, width, top) {
    const narrow = width <= NARROW_PX;
    const cols = narrow ? 2 : 3;
    const gapX = narrow ? 16 : 104;
    const gapY = 64;
    const cellW = (width - 2 * PAD - gapX * (cols - 1)) / cols;
    const sized = objects.map((obj, i) => {
      const [row, col] = narrow ? [Math.floor(i / 2) + 1, (i % 2) + 1] : obj['место'];
      return Object.assign(sizeCell(obj, cellW, narrow, width <= PHONE_PX), { row: row - 1, col: col - 1 });
    });
    const rowH = [];
    sized.forEach((c) => { rowH[c.row] = Math.max(rowH[c.row] || MIN_CELL_H, c.h); });
    const rowTop = [];
    let y = top;
    rowH.forEach((h, r) => { rowTop[r] = y; y += h + gapY; });
    const cells = sized.map((c) => Object.assign(c, box(PAD + c.col * (cellW + gapX), rowTop[c.row], cellW, rowH[c.row])));
    return { cells, bottom: Math.max(y - gapY, top + MIN_CELL_H) };
  }

  // attrs — чем блок назван: на карте data-object, в подробностях data-detail (два блока с одним именем карту сломали бы).
  // Выбранный блок — толстая рамка: одни подсвеченные связи не говорят, какой блок открыт.
  function drawObject(doc, svg, cell, attrs) {
    const obj = cell.part;
    const color = STATE_COLOR[obj['состояние']] || STATE_COLOR.quiet;
    const g = el(doc, 'g', Object.assign({ 'data-state': obj['состояние'] }, attrs));
    const frame = attrs['data-selected'] === '1' ? SELECTED_FRAME_PX : 2;
    g.appendChild(el(doc, 'rect', { x: cell.x, y: cell.y, width: cell.w, height: cell.h, rx: 12, fill: '#17191f', stroke: color, 'stroke-width': frame }));
    drawFigure(doc, g, obj['знак'], cell.x + 12, cell.y + 10, cell.figure);
    cell.nameRows.forEach((row, i) => g.appendChild(label(doc, cell.x + 22 + cell.figure, cell.y + cell.nameTop + i * LINE_H, row, { style: 'font-size:13px;font-weight:600' })));
    const number = obj['число'] === null || obj['число'] === undefined ? '—' : String(obj['число']);
    g.appendChild(label(doc, cell.x + 12, cell.y + cell.numberY, number, { style: 'font-size:24px;font-weight:700' }));
    cell.caption.forEach((row, i) => g.appendChild(label(doc, cell.x + 12, cell.y + cell.numberY + 20 + i * LINE_H, row, { class: 'тихо' })));
    if (cell.inside) cell.inside.spec.draw(doc, g, cell, cell.y + cell.insideTop, cell.inside.data);
    cell.rows.forEach((row, i) => g.appendChild(label(doc, cell.x + 12, cell.y + cell.rowsTop + i * LINE_H, row)));
    if (obj['плашка']) g.appendChild(drawBadge(doc, cell, obj['плашка']));
    svg.appendChild(g);
    return g;
  }

  function mapBlockAttrs(cell, selected) {
    return {
      'data-object': cell.part.id, 'data-row': cell.row + 1, 'data-col': cell.col + 1,
      'data-selected': selected === cell.part.id ? '1' : '0', style: 'cursor:pointer',
    };
  }

  function drawBadge(doc, cell, text) {
    const badge = el(doc, 'g', { 'data-badge': '1' });
    badge.appendChild(el(doc, 'rect', { x: cell.x + 12, y: cell.y + cell.h - 28, width: cell.w - 24, height: 20, rx: 6, fill: '#3a2f0b', stroke: '#eab308' }));
    badge.appendChild(label(doc, cell.x + 18, cell.y + cell.h - 14, text, { style: 'fill:#eab308' }));
    return badge;
  }

  // Значок беды источников у полосы; что именно сломано — в подсказке (§5.6 п. 4).
  function drawTrouble(doc, svg, snapshot, width, y = 52) {
    const sick = (snapshot['источники'] || []).filter((s) => s['беда']);
    if (!sick.length) return;
    const g = el(doc, 'g', { 'data-trouble': sick.length });
    g.appendChild(label(doc, width - PAD, y, `⚠ источников с бедой: ${sick.length}`, { 'text-anchor': 'end', style: 'fill:#eab308' }));
    g.appendChild(el(doc, 'title', {}, sick.map((s) => `${s['имя']}: ${s['беда']}`).join('\n')));
    svg.appendChild(g);
  }

  // Стрелка на конце связи: у живой — по маркеру её цвета, у тихой — серая общая.
  // Размер в единицах рисунка: под масштабом k на экране выйдет max(MARKER_PX, MARKER_PX / k)·k ≥ MARKER_PX.
  const markerSize = (k) => Math.max(MARKER_PX, MARKER_PX / k);

  function drawMarkers(doc, svg, links, k) {
    const defs = el(doc, 'defs', {});
    const kinds = [{ id: 'idle', colour: EDGE_COLOR.idle }].concat(links.map((l) => ({ id: l.id, colour: l['цвет'] || EDGE_COLOR.idle })));
    for (const kind of kinds) {
      const marker = el(doc, 'marker', { id: `arrow-${kind.id}`, viewBox: '0 0 8 8', refX: 8, refY: 4, markerWidth: markerSize(k), markerHeight: markerSize(k), markerUnits: 'userSpaceOnUse', orient: 'auto' });
      marker.appendChild(el(doc, 'path', { d: 'M0 0 L8 4 L0 8 z', fill: kind.colour }));
      defs.appendChild(marker);
    }
    svg.appendChild(defs);
  }

  const r1 = (n) => Math.round(n * 10) / 10;

  // ── проходы между блоками ──────────────────────────────────────────────
  // Полоса k лежит между рядами k и k+1 (−1 — над первым), промежуток j — между
  // столбцами j и j+1 (−1 — слева от первого). Путь идёт по ним, не по блокам.
  function gridOf(cells, width) {
    const rows = Math.max(...cells.map((c) => c.row)) + 1;
    const cols = Math.max(...cells.map((c) => c.col)) + 1;
    const inRow = (r) => cells.filter((c) => c.row === r);
    const inCol = (k) => cells.filter((c) => c.col === k);
    const top = (r) => Math.min(...inRow(r).map((c) => c.y));
    const bottom = (r) => Math.max(...inRow(r).map((c) => c.y + c.h));
    const left = (k) => Math.min(...inCol(k).map((c) => c.x));
    const right = (k) => Math.max(...inCol(k).map((c) => c.x + c.w));
    const span = (lo, hi) => ({ mid: (lo + hi) / 2, size: hi - lo });
    return {
      rows,
      band: (k) => span(k < 0 ? top(0) - 2 * PAD : bottom(k), k >= rows - 1 ? bottom(rows - 1) + 2 * PAD : top(k + 1)),
      channel: (j) => span(j < 0 ? 0 : right(j), j >= cols - 1 ? width : left(j + 1)),
    };
  }

  const SIDES = ['top', 'right', 'bottom', 'left'];
  // В каком проходе стоит сторона блока.
  const CORRIDOR = {
    top: (c) => ({ band: c.row - 1 }), bottom: (c) => ({ band: c.row }),
    left: (c) => ({ channel: c.col - 1 }), right: (c) => ({ channel: c.col }),
  };

  // Точка у стороны блока на доле t её длины; стрелка стоит в ARROW_GAP от блока.
  function anchorAt(cell, side, t) {
    const x = cell.x + cell.w * t;
    const y = cell.y + cell.h * t;
    return {
      top: { x, y: cell.y - ARROW_GAP }, bottom: { x, y: cell.y + cell.h + ARROW_GAP },
      left: { x: cell.x - ARROW_GAP, y }, right: { x: cell.x + cell.w + ARROW_GAP, y },
    }[side];
  }

  // Путь по проходам: два конца в одном проходе или в полосе и промежутке, иначе пути нет.
  function cornerKind(a, b) {
    if (a.channel !== undefined && b.channel !== undefined) return a.channel === b.channel ? { kind: 'channel', channel: a.channel } : null;
    if (a.band !== undefined && b.band !== undefined) return a.band === b.band ? { kind: 'band', band: a.band } : null;
    const [inChannel, inBand] = a.channel !== undefined ? [a, b] : [b, a];
    return { kind: 'cross', channel: inChannel.channel, band: inBand.band };
  }

  // Отрезки только по осям: от стороны блока поперёк к середине прохода, вдоль него,
  // и так же к другому блоку — косая через полкарты не читается.
  function routePoints(route, a, b, grid) {
    if (!route.kind) return [a, b];
    const x = () => grid.channel(route.channel).mid + route.shift;
    const y = () => grid.band(route.band).mid + (route.kind === 'band' ? route.shift : 0);
    const onLine = (p, side) => (side === 'left' || side === 'right' ? { x: x(), y: p.y } : { x: p.x, y: y() });
    const [pa, pb] = [onLine(a, route.sa), onLine(b, route.sb)];
    return route.kind === 'cross' ? [a, pa, { x: x(), y: y() }, pb, b] : [a, pa, pb, b];
  }

  const isAxial = (pts) => pts.slice(1).every((p, i) => Math.abs(p.x - pts[i].x) < 0.5 || Math.abs(p.y - pts[i].y) < 0.5);

  function sampleSegment(a, b) {
    const n = Math.max(1, Math.ceil(Math.hypot(b.x - a.x, b.y - a.y) / SAMPLE_PX));
    return Array.from({ length: n + 1 }, (_, k) => ({ x: a.x + (b.x - a.x) * k / n, y: a.y + (b.y - a.y) * k / n }));
  }

  // Путь чист, если ни одна точка не внутри блока: чужие — с запасом, свои — вплотную.
  function isClear(pts, cells, own) {
    const inside = (p, c) => {
      const pad = own.includes(c) ? 0 : CLEAR_PX;
      return p.x > c.x - pad && p.x < c.x + c.w + pad && p.y > c.y - pad && p.y < c.y + c.h + pad;
    };
    return pts.slice(1).every((p, i) => sampleSegment(pts[i], p).every((s) => !cells.some((c) => inside(s, c))));
  }

  // Из всех пар сторон, прямых и с изломом берётся самый короткий чистый путь.
  function pickRoute(from, to, grid, cells) {
    const ranked = [];
    for (const sa of SIDES) {
      for (const sb of SIDES) {
        const kind = cornerKind(CORRIDOR[sa](from), CORRIDOR[sb](to));
        [{ sa, sb }].concat(kind ? [Object.assign({ sa, sb, shift: 0 }, kind)] : []).forEach((route) => {
          const pts = routePoints(route, anchorAt(from, sa, 0.5), anchorAt(to, sb, 0.5), grid);
          ranked.push({ route, pts, score: pathLength(pts) + (route.kind ? BEND_COST : 0) });
        });
      }
    }
    ranked.sort((x, y) => x.score - y.score);
    return (ranked.find((r) => isAxial(r.pts) && isClear(r.pts, cells, [from, to])) || ranked[0]).route;
  }

  // Места на стороне блока: пути, делящие сторону, расходятся по порядку их вторых концов.
  function assignSlots(plans) {
    const sides = new Map();
    plans.forEach((plan, i) => {
      const a = anchorAt(plan.from, plan.route.sa, 0.5);
      const b = anchorAt(plan.to, plan.route.sb, 0.5);
      [['a', plan.from, plan.route.sa, b], ['b', plan.to, plan.route.sb, a]].forEach(([end, cell, side, other]) => {
        const key = `${cell.part.id}|${side}`;
        if (!sides.has(key)) sides.set(key, []);
        sides.get(key).push({ plan, end, i, along: side === 'top' || side === 'bottom' ? other.x : other.y });
      });
    });
    for (const list of sides.values()) {
      list.sort((x, y) => x.along - y.along || x.i - y.i);
      list.forEach((item, k) => { item.plan.t[item.end] = (k + 1) / (list.length + 1); });
    }
  }

  // Место у прохода: n путей делят его поровну вокруг середины.
  function spread(count, room, step) {
    const spacing = count > 1 ? Math.min(step, room / (count - 1)) : 0;
    return Array.from({ length: count }, (_, i) => (i - (count - 1) / 2) * spacing);
  }

  function assignLanes(plans, grid) {
    const lanes = new Map();
    plans.filter((plan) => plan.route.kind).forEach((plan) => {
      const route = plan.route;
      const key = route.kind === 'band' ? `band${route.band}` : `channel${route.channel}`;
      if (!lanes.has(key)) lanes.set(key, []);
      lanes.get(key).push(plan);
    });
    for (const list of lanes.values()) {
      const route = list[0].route;
      const size = route.kind === 'band' ? grid.band(route.band).size : grid.channel(route.channel).size;
      spread(list.length, Math.max(0, size - 6), LANE_PX).forEach((shift, i) => { list[i].route = Object.assign({}, list[i].route, { shift }); });
    }
  }

  function pathLength(pts) {
    return pts.reduce((sum, p, i) => (i ? sum + Math.hypot(p.x - pts[i - 1].x, p.y - pts[i - 1].y) : 0), 0);
  }

  // Точка на доле t длины ломаной (для бегущей точки и середины подписи).
  function pointAlong(pts, t) {
    let left = pathLength(pts) * t;
    for (let i = 1; i < pts.length; i += 1) {
      const len = Math.hypot(pts[i].x - pts[i - 1].x, pts[i].y - pts[i - 1].y);
      if (left <= len && len > 0) return { x: pts[i - 1].x + (pts[i].x - pts[i - 1].x) * left / len, y: pts[i - 1].y + (pts[i].y - pts[i - 1].y) * left / len };
      left -= len;
    }
    return pts[pts.length - 1];
  }

  const pathData = (pts) => pts.map((p, i) => `${i ? 'L' : 'M'}${r1(p.x)} ${r1(p.y)}`).join(' ');

  // Пути отрезков связей: индекс отрезка → { pts, a, b, d }.
  function routeEdges(segments, plan, grid) {
    const byId = new Map(plan.cells.map((c) => [c.part.id, c]));
    const plans = [];
    segments.forEach((seg, index) => {
      const from = byId.get(seg['от']);
      const to = byId.get(seg['к']);
      if (from && to) plans.push({ index, from, to, route: pickRoute(from, to, grid, plan.cells), t: { a: 0.5, b: 0.5 } });
    });
    assignSlots(plans);
    assignLanes(plans, grid);
    const out = new Map();
    plans.forEach((p) => {
      const a = anchorAt(p.from, p.route.sa, p.t.a);
      const b = anchorAt(p.to, p.route.sb, p.t.b);
      const pts = routePoints(p.route, a, b, grid);
      out.set(p.index, { pts, a, b, d: pathData(pts) });
    });
    return out;
  }

  // ── подпись и знак связи ───────────────────────────────────────────────
  function labelBox(spot, text) {
    const w = text.length * CHAR_PX;
    const left = spot.anchor === 'middle' ? spot.x - w / 2 : spot.anchor === 'end' ? spot.x - w : spot.x;
    return { x: left, y: spot.y - 11, w, h: 14 };
  }

  const overlapsBox = (a, r) => a.x < r.x + r.w && a.x + a.w > r.x && a.y < r.y + r.h && a.y + a.h > r.y;

  // Подпись — у знака; негде рядом (узкий промежуток) — в полосе между рядами под знаком.
  function placeLabel(text, route, mid, around, width) {
    const vertical = Math.abs(route.b.y - route.a.y) > Math.abs(route.b.x - route.a.x);
    const half = text.length * CHAR_PX / 2 + 2;
    const clampX = (x) => Math.min(Math.max(x, half), width - half);
    const near = [
      { x: mid.x, y: mid.y - 12, anchor: 'middle' }, { x: mid.x, y: mid.y + 22, anchor: 'middle' },
      { x: mid.x + 14, y: mid.y + 4, anchor: 'start' }, { x: mid.x - 14, y: mid.y + 4, anchor: 'end' },
    ];
    const ordered = vertical ? [near[2], near[3], near[0], near[1]] : near;
    // В полосе подпись сдвигается вбок от чужого знака, а не уходит в дальнюю полосу.
    const inBands = around.bands.slice().sort((x, y) => Math.abs(x - mid.y) - Math.abs(y - mid.y))
      .flatMap((y) => [0, -2 * half, 2 * half].map((dx) => ({ x: clampX(mid.x + dx), y: y + 4, anchor: 'middle' })));
    const spots = ordered.concat(inBands);
    const free = (spot) => ![...around.cells, ...around.taken].some((r) => overlapsBox(labelBox(spot, text), r));
    return spots.find(free) || spots[0];
  }

  function drawEdgeLabel(doc, svg, index, text, spot) {
    const box = labelBox(spot, text);
    const g = el(doc, 'g', { 'data-edge-label': index });
    g.appendChild(el(doc, 'rect', { x: r1(box.x - 4), y: r1(box.y), width: r1(box.w + 8), height: box.h, rx: 3, style: 'fill:var(--фон,#0f1115)', opacity: 0.85 }));
    g.appendChild(label(doc, r1(spot.x), r1(spot.y), text, { 'text-anchor': spot.anchor, class: 'тихо' }));
    svg.appendChild(g);
  }

  // ── связи круга 5: по отрезку на путь ──────────────────────────────────
  function linkSegments(snapshot) {
    return (snapshot['связи'] || []).flatMap((link) => {
      const kind = link['за_час'] > 0 ? 'live' : 'idle';
      return (link['отрезки'] || []).map(([from, to]) => ({
        'от': from, 'к': to, 'связь': link.id, 'имя': link['имя'], 'за_час': link['за_час'], kind,
        colour: kind === 'live' ? link['цвет'] || EDGE_COLOR.live : EDGE_COLOR.idle, dashed: Boolean(link['пунктир']), sign: link['знак'],
      }));
    });
  }

  const dashAttrs = (dashed) => (dashed ? { 'stroke-dasharray': DASH } : {});

  // Выбран блок — его связи горят, прочие тускнеют; не выбран — всё как есть.
  function litAttrs(seg, selected) {
    if (!selected) return { opacity: EDGE_OPACITY[seg.kind] };
    const own = seg['от'] === selected || seg['к'] === selected;
    return { 'data-lit': own ? '1' : '0', opacity: own ? 1 : DIM_OPACITY };
  }

  // non-scaling-stroke: под масштабом карты толщина связи остаётся экранной.
  function drawLink(doc, svg, seg, route, selected) {
    const attrs = Object.assign({
      d: route.d, fill: 'none', stroke: seg.colour, 'marker-end': `url(#arrow-${seg.kind === 'live' ? seg['связь'] : 'idle'})`,
      'vector-effect': 'non-scaling-stroke', 'stroke-width': seg.kind === 'live' ? 2.5 : 1,
      'data-link': seg['связь'], 'data-kind': seg.kind, 'data-from': seg['от'], 'data-to': seg['к'],
    }, litAttrs(seg, selected), dashAttrs(seg.dashed));
    const path = el(doc, 'path', attrs);
    path.appendChild(el(doc, 'title', {}, seg['имя'] || seg['связь']));
    svg.appendChild(path);
  }

  // Знак и подпись у первого отрезка живой связи: имя и число за час.
  function drawLinkMarks(doc, svg, segments, routes, plan, grid, width) {
    const bands = Array.from({ length: Math.max(0, grid.rows - 1) }, (_, k) => grid.band(k).mid);
    const seen = new Set();
    const marks = segments.map((seg, i) => ({ seg, i })).filter(({ seg, i }) => {
      if (seg.kind !== 'live' || seen.has(seg['связь']) || !routes.has(i)) return false;
      seen.add(seg['связь']);
      return true;
    }).map((m) => Object.assign(m, { route: routes.get(m.i), mid: pointAlong(routes.get(m.i).pts, 0.5) }));
    // Сначала все знаки: подпись одной связи не должна лечь под знак другой (на 390 — общий проход).
    const signBox = (mid) => ({ x: mid.x - LINK_SIGN_PX / 2, y: mid.y - LINK_SIGN_PX / 2, w: LINK_SIGN_PX, h: LINK_SIGN_PX });
    const around = { cells: plan.cells, taken: marks.map((m) => signBox(m.mid)), bands };
    marks.forEach(({ seg, mid }) => drawLinkSign(doc, svg, seg.sign, seg.colour, mid.x, mid.y, seg['связь']));
    marks.forEach(({ seg, i, route, mid }) => {
      const text = `${seg['имя']} · ${seg['за_час']}`;
      const spot = placeLabel(text, route, mid, around, width);
      around.taken.push(labelBox(spot, text));
      drawEdgeLabel(doc, svg, i, text, spot);
    });
  }

  // Легенда: по строке-образцу на связь — линия своего цвета, знак и имя; строки переносятся по ширине.
  function drawLinkLegend(doc, svg, y, links, width) {
    const g = el(doc, 'g', { 'data-legend': 'links' });
    let x = PAD;
    let ly = y;
    links.forEach((link) => {
      const colour = link['цвет'] || EDGE_COLOR.idle;
      const name = String(link['имя'] || '');
      const need = LEGEND_LINE_PX + LINK_SIGN_PX + 20 + name.length * CHAR_PX + 24;
      if (x > PAD && x + need > width - PAD) { x = PAD; ly += LEGEND_ROW; }
      g.appendChild(el(doc, 'line', Object.assign({ x1: x, y1: ly - 4, x2: x + LEGEND_LINE_PX, y2: ly - 4, stroke: colour, 'stroke-width': 2.5 }, dashAttrs(link['пунктир']))));
      drawLinkSign(doc, g, link['знак'], colour, x + LEGEND_LINE_PX + 4 + LINK_SIGN_PX / 2, ly - 4, link.id);
      g.appendChild(label(doc, x + LEGEND_LINE_PX + 12 + LINK_SIGN_PX, ly, name, { class: 'тихо' }));
      x += need;
    });
    svg.appendChild(g);
    return ly;
  }

  // ── дерево исполнителей ────────────────────────────────────────────────
  // Порядок обхода: строка «Смена», под ней корни, затем дети каждого;
  // родитель не из списка — под Сменой.
  function agentRows(agents) {
    const known = new Set(agents.map((a) => a['вызов']));
    const children = new Map();
    for (const agent of agents) {
      const parent = known.has(agent['родитель']) ? agent['родитель'] : 'shift';
      if (!children.has(parent)) children.set(parent, []);
      children.get(parent).push(agent);
    }
    const rows = [{ agent: null, depth: 0, parent: '' }];
    const walk = (parent, depth) => {
      for (const agent of children.get(parent) || []) {
        rows.push({ agent, depth, parent });
        walk(agent['вызов'], depth + 1);
      }
    };
    walk('shift', 1);
    return rows;
  }

  // Возраст исполнителя: справа на широком, второй строкой на узком.
  function agentMeta(agent, now) {
    return agent['с'] ? humanAge(secondsSince(agent['с'], now)) : '';
  }

  function drawAgents(doc, svg, snapshot, y, width, now) {
    const narrow = width <= NARROW_PX;
    svg.appendChild(label(doc, PAD, y, 'Помощники', { 'font-weight': 600, 'font-size': 14 }));
    let rowY = y + 24;
    for (const row of agentRows(snapshot['исполнители'] || [])) {
      const a = row.agent;
      const x = PAD + row.depth * 18;
      if (!a) {
        const lead = el(doc, 'g', { 'data-agent': 'shift', 'data-parent': '', 'data-depth': 0 });
        lead.appendChild(el(doc, 'circle', { cx: x + 4, cy: rowY - 4, r: 4, fill: '#eab308' }));
        lead.appendChild(label(doc, x + 14, rowY, 'Смена'));
        svg.appendChild(lead);
        rowY += 22;
        continue;
      }
      const g = el(doc, 'g', { 'data-agent': a['вызов'], 'data-parent': row.parent, 'data-depth': row.depth });
      const meta = agentMeta(a, now);
      const room = narrow ? width - x - 14 - PAD : width - x - 14 - PAD - meta.length * 7 - 24;
      // Запуск без карточки пишет в задачу «-»: вместо чёрточки — слова.
      const task = a['задача'] && a['задача'] !== '-' ? a['задача'] : 'без задачи';
      // На узком задача одна в первой строке: тип и модель у всех одинаковы и
      // съедали её имя, а по имени задачи владелец узнаёт исполнителя.
      const head = narrow ? task : `${a['тип']} · ${a['модель']} · ${task}`;
      const tail = narrow ? `${a['тип']} · ${a['модель']} · ${meta}` : meta;
      g.appendChild(el(doc, 'circle', { cx: x + 4, cy: rowY - 4, r: 4, fill: '#7c5cff' }));
      g.appendChild(label(doc, x + 14, rowY, clip(head, Math.floor(room / 7))));
      if (narrow) g.appendChild(label(doc, x + 14, rowY + 16, tail, { class: 'тихо' }));
      else g.appendChild(label(doc, width - PAD, rowY, tail, { 'text-anchor': 'end', class: 'тихо' }));
      svg.appendChild(g);
      rowY += narrow ? 38 : 22;
    }
    return rowY;
  }

  // ── сцена: то, по чему потом бегут точки ───────────────────────────────
  let scene = { cells: new Map(), links: new Map(), colours: new Map(), svg: null, doc: null };

  // Рисунок круга 5 без «Помощников»: девять объектов и связи по отрезкам; отдаёт низ легенды.
  function drawMap(doc, layer, snapshot, width, ui, k) {
    const plan = layoutObjects(snapshot['объекты'] || [], width, OBJECT_TOP);
    const links = snapshot['связи'] || [];
    const segments = linkSegments(snapshot);
    const grid = gridOf(plan.cells, width);
    const routes = routeEdges(segments, plan, grid);
    drawMarkers(doc, layer, links, k);
    if (snapshot['снято']) layer.appendChild(label(doc, width - PAD, 16, `снимок ${localTime(snapshot['снято'])}`, { 'text-anchor': 'end', class: 'тихо' }));
    drawTrouble(doc, layer, snapshot, width, 32);
    segments.forEach((seg, i) => { if (routes.has(i)) drawLink(doc, layer, seg, routes.get(i), ui.selected); });
    drawLinkMarks(doc, layer, segments, routes, plan, grid, width);
    plan.cells.forEach((cell) => {
      const block = drawObject(doc, layer, cell, mapBlockAttrs(cell, ui.selected));
      block.addEventListener('click', () => ui.pick(cell.part.id));
    });
    const legendEnd = drawLinkLegend(doc, layer, plan.bottom + 28, links, width);
    const byLink = new Map();
    segments.forEach((seg, i) => {
      if (routes.has(i)) byLink.set(seg['связь'], (byLink.get(seg['связь']) || []).concat([routes.get(i)]));
    });
    const colours = new Map(links.map((l) => [l.id, l['цвет'] || EDGE_COLOR.live]));
    scene = { cells: new Map(plan.cells.map((c) => [c.part.id, c])), links: byLink, colours, svg: layer, doc };
    return legendEnd;
  }

  function newSvg(doc, snapshot, extra) {
    const svg = el(doc, 'svg', Object.assign({ xmlns: SVG }, extra));
    if (snapshot['устарел']) svg.setAttribute('class', 'stale');
    return svg;
  }

  // Широкий экран: одна карта, «Помощники» под легендой, масштаб не нужен.
  function drawWide(doc, root, snapshot, width, now, ui) {
    const svg = newSvg(doc, snapshot);
    const legendEnd = drawMap(doc, svg, snapshot, width, ui, 1);
    const end = drawAgents(doc, svg, snapshot, legendEnd + 34, width, now);
    svg.setAttribute('viewBox', `0 0 ${width} ${end + 8}`);
    return [svg];
  }

  // ── телефон: карта двигается и масштабируется, подробности — под ней ────
  const clampZoom = (k, fit) => Math.round(Math.min(MAX_ZOOM, Math.max(Math.min(MIN_ZOOM, fit), k)) * 1000) / 1000;
  const r2 = (n) => Math.round(n * 100) / 100;

  // Первый рисунок: вся карта в MAP_SCREEN_SHARE экрана, по центру; ниже остаётся место листать страницу.
  function fitView(doc, width, mapEnd) {
    const screen = (doc.defaultView && doc.defaultView.innerHeight) || 800;
    const k = Math.min(1, Math.floor(MAP_SCREEN_SHARE * screen / mapEnd * 1000) / 1000);
    return { k, fit: k, x: r2((width - width * k) / 2), y: 0, h: Math.ceil(mapEnd * k), width };
  }

  function applyView(svg, layer, view) {
    layer.setAttribute('transform', `translate(${view.x} ${view.y}) scale(${view.k})`);
    for (const marker of svg.getElementsByTagName('marker')) {
      marker.setAttribute('markerWidth', markerSize(view.k));
      marker.setAttribute('markerHeight', markerSize(view.k));
    }
  }

  // Масштаб вокруг точки (px, py): точка под пальцем остаётся на месте.
  function zoomAt(view, factor, px, py) {
    const k = clampZoom(view.k * factor, view.fit);
    view.x = r2(px - (px - view.x) * k / view.k);
    view.y = r2(py - (py - view.y) * k / view.k);
    view.k = k;
  }

  // Экранные пиксели → единицы рисунка: svg может быть растянут иначе, чем его viewBox.
  function screenScale(svg, view) {
    const rect = svg.getBoundingClientRect();
    return { rect, ratio: rect.width ? view.width / rect.width : 1 };
  }

  function attachWheel(svg, layer, ui) {
    svg.addEventListener('wheel', (e) => {
      e.preventDefault();
      const { rect, ratio } = screenScale(svg, ui.view);
      zoomAt(ui.view, e.deltaY < 0 ? ZOOM_STEP : 1 / ZOOM_STEP, (e.clientX - rect.left) * ratio, (e.clientY - rect.top) * ratio);
      applyView(svg, layer, ui.view);
    }, { passive: false });
  }

  // Один палец: пока сдвиг не больше DRAG_PX — это ещё нажатие, карту не двигаем.
  function moveOnePointer(ui, entry, e, ratio) {
    if (!ui.dragged && Math.hypot(e.clientX - entry.sx, e.clientY - entry.sy) <= DRAG_PX) return;
    ui.dragged = true;
    ui.view.x = r2(ui.view.x + (e.clientX - entry.x) * ratio);
    ui.view.y = r2(ui.view.y + (e.clientY - entry.y) * ratio);
  }

  // Щипок: масштаб по отношению расстояний между пальцами вокруг середины, середина ещё и тянет карту.
  function movePinch(ui, entry, other, e, scale) {
    const { rect, ratio } = scale;
    ui.dragged = true;
    const before = Math.hypot(entry.x - other.x, entry.y - other.y);
    const after = Math.hypot(e.clientX - other.x, e.clientY - other.y);
    const midX = ((e.clientX + other.x) / 2 - rect.left) * ratio;
    const midY = ((e.clientY + other.y) / 2 - rect.top) * ratio;
    if (before > 0 && after > 0) zoomAt(ui.view, after / before, midX, midY);
    ui.view.x = r2(ui.view.x + (e.clientX - entry.x) * ratio / 2);
    ui.view.y = r2(ui.view.y + (e.clientY - entry.y) * ratio / 2);
  }

  function attachPointers(svg, layer, root, ui) {
    const end = (e) => {
      ui.pointers.delete(e.pointerId);
      if (!ui.pointers.size && ui.stale) redraw(root, ui);
    };
    svg.addEventListener('pointerdown', (e) => {
      if (!ui.pointers.size) ui.dragged = false;
      ui.pointers.set(e.pointerId, { x: e.clientX, y: e.clientY, sx: e.clientX, sy: e.clientY });
      if (svg.setPointerCapture) svg.setPointerCapture(e.pointerId);
    });
    svg.addEventListener('pointermove', (e) => {
      const entry = ui.pointers.get(e.pointerId);
      if (!entry) return;
      const scale = screenScale(svg, ui.view);
      const other = Array.from(ui.pointers).find(([id]) => id !== e.pointerId);
      if (other) movePinch(ui, entry, other[1], e, scale);
      else moveOnePointer(ui, entry, e, scale.ratio);
      entry.x = e.clientX;
      entry.y = e.clientY;
      applyView(svg, layer, ui.view);
    });
    svg.addEventListener('pointerup', end);
    svg.addEventListener('pointercancel', end);
  }

  // Подробности нажатого блока: тот же блок целиком (строки и внутренность), во всю ширину.
  function drawDetail(doc, svg, snapshot, id, width, top) {
    const obj = (snapshot['объекты'] || []).find((o) => o.id === id);
    if (!obj) return top;
    const cell = sizeCell(obj, width - 2 * PAD, true, false);
    Object.assign(cell, box(PAD, top, cell.w, cell.h));
    drawObject(doc, svg, cell, { 'data-detail': id });
    return top + cell.h + 16;
  }

  // Пока ничего не выбрано, место подробностей говорит, как их открыть: на телефоне блок несёт только главное.
  function drawHint(doc, svg, top) {
    svg.appendChild(label(doc, PAD, top + 14, 'Нажмите на блок — подробности', { 'data-hint': '1', class: 'тихо' }));
    return top + 22;
  }

  function drawPhone(doc, root, snapshot, width, now, ui) {
    const layer = el(doc, 'g', { 'data-viewport': '1' });
    const map = newSvg(doc, snapshot, { style: 'touch-action:none' });
    map.appendChild(layer);
    const kept = ui.view && ui.view.width === width;
    const mapEnd = drawMap(doc, layer, snapshot, width, ui, kept ? ui.view.k : 1) + 8;
    if (!kept) ui.view = fitView(doc, width, mapEnd);
    applyView(map, layer, ui.view);
    map.setAttribute('viewBox', `0 0 ${width} ${ui.view.h}`);
    attachWheel(map, layer, ui);
    attachPointers(map, layer, root, ui);
    const below = newSvg(doc, snapshot);
    const agentsTop = (ui.selected ? drawDetail(doc, below, snapshot, ui.selected, width, 8) : drawHint(doc, below, 8)) + 14;
    below.setAttribute('viewBox', `0 0 ${width} ${drawAgents(doc, below, snapshot, agentsTop, width, now) + 8}`);
    return [map, below];
  }

  // Вид на каждый корень: масштаб и сдвиг, выбранный блок, жест — между перерисовками живут здесь.
  const UI = new WeakMap();
  function uiOf(root) {
    if (!UI.has(root)) {
      const ui = { view: null, selected: null, pointers: new Map(), dragged: false, stale: false, last: null };
      // Нажатие после перетаскивания — конец жеста, а не выбор блока.
      ui.pick = (id) => {
        if (ui.dragged) { ui.dragged = false; return; }
        ui.selected = ui.selected === id ? null : id;
        redraw(root, ui);
        // Подробности рисуются под картой, вне экрана: показать их — только по нажатию, опрос страницу не двигает.
        const detail = ui.selected && root.querySelector('g[data-detail]');
        if (detail && detail.scrollIntoView) detail.scrollIntoView({ block: 'nearest' });
      };
      UI.set(root, ui);
    }
    return UI.get(root);
  }

  // Перерисовка по нажатию или концу жеста — с той же плашкой, иначе она пропала бы до следующего опроса.
  const redraw = (root, ui) => render(ui.last.doc, root, ui.last.snapshot, ui.last.now, ui.last.banner);

  // Ширина читается ДО замены: пустой корень в раскладке сжимает страницу и сбрасывает прокрутку.
  // Идёт жест — рисунок не меняется под пальцем, его перерисует конец жеста.
  function render(doc, root, snapshot, now, banner) {
    const ui = uiOf(root);
    ui.last = { doc, snapshot, now: now === undefined ? Date.now() : now, banner };
    if (ui.pointers.size) { ui.stale = true; return; }
    ui.stale = false;
    const width = root.clientWidth || 1200;
    const draw = width <= PHONE_PX ? drawPhone : drawWide;
    root.replaceChildren(...draw(doc, root, snapshot, width, ui.last.now, ui));
    if (banner) showBanner(doc, root, banner);
  }

  // ── анимация: точка по ребру ~1,5 с и вспышка части 600 мс ──────────────
  function actorsFor(events) {
    const { cells, links, colours, svg, doc } = scene;
    const actors = [];
    for (const event of events) {
      const routes = links.get(event['связь']) || [];
      if (routes.length) {
        const dot = el(doc, 'circle', { r: 4, fill: colours.get(event['связь']) || EDGE_COLOR.live, cx: routes[0].a.x, cy: routes[0].a.y, 'data-dot': event['связь'] });
        svg.appendChild(dot);
        actors.push({ kind: 'dot', node: dot, curve: routes[0], ms: DOT_MS });
      }
      const cell = cells.get(event['объект']);
      if (cell) {
        const color = STATE_COLOR[event['исход'] === 'error' ? 'error' : 'active'];
        const glow = el(doc, 'rect', { x: cell.x, y: cell.y, width: cell.w, height: cell.h, rx: 12, fill: color, opacity: 0.5, 'data-flash': event['объект'] });
        svg.appendChild(glow);
        actors.push({ kind: 'flash', node: glow, ms: FLASH_MS });
      }
    }
    return actors;
  }

  // true — актёр ещё живёт; по окончании узел убирается из рисунка.
  function stepActor(actor, t) {
    if (t >= actor.ms) {
      if (actor.node.parentNode) actor.node.parentNode.removeChild(actor.node);
      return false;
    }
    const k = t / actor.ms;
    if (actor.kind === 'dot') {
      const p = pointAlong(actor.curve.pts, k);
      actor.node.setAttribute('cx', p.x);
      actor.node.setAttribute('cy', p.y);
    } else {
      actor.node.setAttribute('opacity', (0.5 * (1 - k)).toFixed(2));
    }
    return true;
  }

  function startAnimation(win, events) {
    const actors = actorsFor(events);
    if (!actors.length) return;
    const now = () => (win.performance ? win.performance.now() : Date.now());
    const born = now();
    const frame = () => {
      const alive = actors.filter((a) => stepActor(a, now() - born));
      if (alive.length) win.requestAnimationFrame(frame);
    };
    win.requestAnimationFrame(frame);
  }

  // ── браузер: опрос ─────────────────────────────────────────────────────
  function showText(doc, root, text) {
    const p = doc.createElement('p');
    p.textContent = text;
    root.replaceChildren(p);
  }

  // Плашка над нарисованной картой: своя узкая строка, карту не сдвигает.
  function showBanner(doc, root, text) {
    const p = doc.createElement('p');
    p.setAttribute('class', 'banner');
    p.textContent = text;
    root.insertBefore(p, root.firstChild);
  }

  function start(win, doc) {
    const root = doc.getElementById('karta');
    const tg = new URLSearchParams((win.location.hash || '').slice(1)).get('tgWebAppData');
    let delay = POLL_MS;
    let timer = null;
    let lastTs = null;

    // Первый снимок не анимируется: «новым» в нём было бы всё окно событий.
    function draw(body, text) {
      render(doc, root, body, undefined, text);
      const fresh = newEvents(body, lastTs);
      if (lastTs !== null) startAnimation(win, fresh);
      lastTs = latest(fresh, lastTs || body['снято']);
    }

    // Любой снимок 200 рисуется: без частей видны полоса, токены и исполнители,
    // а беда — плашкой рядом (план, Общие ограничения).
    function apply(status, body) {
      const text = stateText({ status, body });
      if (status === 200) draw(body, text);
      else showText(doc, root, text || '');
    }

    async function poll() {
      timer = null;
      if (doc.hidden || root.hidden) return;
      const headers = tg ? { Authorization: 'tma ' + tg } : {};
      try {
        const res = await win.fetch('/puls/snimok', { headers, credentials: 'same-origin' });
        const body = await res.json();
        delay = nextDelay(delay, res.status);
        apply(res.status, body);
      } catch (error) {
        delay = nextDelay(delay, 429);
        showText(doc, root, 'Нет связи с панелью — пробую снова');
      }
      timer = win.setTimeout(poll, delay);
    }

    // Скрытой вкладке карта не нужна: опрос стоит, а возврат к ней — тот же повод, что и к странице.
    const wake = () => {
      if (doc.hidden || root.hidden) {
        if (timer) win.clearTimeout(timer);
        timer = null;
      } else if (!timer) poll();
    };
    doc.addEventListener('visibilitychange', wake);
    doc.addEventListener('tabchange', wake);
    poll();
  }

  return { render, stateText, nextDelay, newEvents, start, splitLong };
}));
