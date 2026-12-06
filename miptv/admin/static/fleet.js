// Раздел «Сервер»: живой мониторинг наших серверов (Оператор, Сталкер, Астра, Флюс) — спидометры, графики, таблицы.
// Только просмотр. Данные приходят раз в 5 секунд, пока страница открыта.
import {action, api, bar, el, tell} from './common.js';

const SVG = 'http://www.w3.org/2000/svg';
const OK = '#34d399', WARN = '#fbbf24', BAD = '#f87171', BLUE = '#60a5fa', VIOLET = '#a78bfa', CYAN = '#22d3ee', PINK = '#f472b6';
const svg = (tag, attrs = {}, ...kids) => {
  const node = document.createElementNS(SVG, tag);
  for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
  node.append(...kids.flat().filter(Boolean));
  return node;
};
const bytes = value => {
  if (value == null) return '—';
  const units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
  let n = Number(value), i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return (n >= 100 || i === 0 ? n.toFixed(0) : n.toFixed(1)) + ' ' + units[i];
};
const mbit = bps => (bps || 0) * 8 / 1e6;
const fmtMbit = bps => { const v = mbit(bps); return (v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2)) + ' Мбит/с'; };
const uptime = s => { if (s == null) return '—'; const d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60); return d ? `${d} дн ${h} ч` : h ? `${h} ч ${m} мин` : `${m} мин`; };
const clip = (v, lo, hi) => Math.max(lo, Math.min(hi, v));
const zone = (value, warn, bad) => value >= bad ? BAD : value >= warn ? WARN : OK;
const store = {get: k => { try { return localStorage.getItem('miptv-fleet-' + k); } catch { return null; } },
  set: (k, v) => { try { localStorage.setItem('miptv-fleet-' + k, v); } catch { /* память браузера недоступна */ } }};

// ---------- спидометр ----------
// дуга 240°: от -120° до +120°; стрелка плавно доезжает до значения (CSS transition)
function gauge({label, max = 100, unit = '%', warn = 70, bad = 90, decimals = 0, format}) {
  const R = 74, C = 100, START = -210, SPAN = 240;
  const pt = (deg, r) => { const a = deg * Math.PI / 180; return [C + r * Math.cos(a), C + r * Math.sin(a)]; };
  const arc = (from, to, r) => {
    const [x1, y1] = pt(from, r), [x2, y2] = pt(to, r);
    return `M${x1.toFixed(2)} ${y1.toFixed(2)} A${r} ${r} 0 ${to - from > 180 ? 1 : 0} 1 ${x2.toFixed(2)} ${y2.toFixed(2)}`;
  };
  const angle = v => START + SPAN * clip(v / max, 0, 1);
  const track = svg('path', {d: arc(START, START + SPAN, R), class: 'g-track'});
  const w = clip(warn / max, 0, 1), b = clip(bad / max, 0, 1);
  const zones = [[0, w, OK], [w, b, WARN], [b, 1, BAD]].filter(z => z[1] > z[0]).map(([a, z, color]) =>
    svg('path', {d: arc(START + SPAN * a, START + SPAN * z, R + 8), class: 'g-zone', stroke: color}));
  const ticks = [];
  for (let i = 0; i <= 10; i++) {
    const deg = START + SPAN * i / 10, [x1, y1] = pt(deg, R - 12), [x2, y2] = pt(deg, R - (i % 5 === 0 ? 20 : 16));
    ticks.push(svg('line', {x1, y1, x2, y2, class: 'g-tick'}));
  }
  const value = svg('path', {d: arc(START, START + 0.01, R), class: 'g-value'});
  const needle = svg('g', {class: 'g-needle'}, svg('polygon', {points: '97,100 100,32 103,100', class: 'g-hand'}), svg('circle', {cx: 100, cy: 100, r: 6, class: 'g-hub'}));
  const text = svg('text', {x: 100, y: 138, class: 'g-text'}, '—');
  const sub = svg('text', {x: 100, y: 154, class: 'g-unit'}, unit);
  const root = svg('svg', {viewBox: '0 0 200 175', class: 'gauge', role: 'img', 'aria-label': label}, track, zones, ticks, value, needle, text, sub);
  const box = el('figure', {className: 'gauge-box'}, root, el('figcaption', {}, label));
  const note = el('small', {className: 'muted'}, '');
  box.append(note);
  return {node: box, set(v, extra = '') {
    if (v == null) { text.textContent = '—'; note.textContent = extra; return; }
    const shown = clip(v, 0, max);
    needle.style.transform = `rotate(${angle(shown) + 90}deg)`;
    value.setAttribute('d', arc(START, START + Math.max(0.01, SPAN * shown / max), R));
    value.setAttribute('stroke', zone(v, warn, bad));
    text.textContent = format ? format(v) : v.toFixed(decimals);
    note.textContent = extra;
  }};
}

// ---------- график ----------
function chart({title, series, fmt = v => v.toFixed(1), max = null, height = 150}) {
  const W = 640, H = height, L = 46, B = 20, T = 8, Rr = 8;
  const root = svg('svg', {viewBox: `0 0 ${W} ${H}`, class: 'chart2', role: 'img', 'aria-label': title});
  const legend = el('div', {className: 'legend'}, series.map(s => el('span', {}, el('i', {style: 'background:' + s.color}), s.label)));
  const tip = el('div', {className: 'chart-tip', hidden: true});
  const now = el('span', {className: 'chart-now'}, '');
  const box = el('figure', {className: 'chart-box'}, el('figcaption', {}, el('span', {}, title), now), legend, el('div', {className: 'chart-wrap'}, root, tip));
  let pts = [];
  const x = (t, t0, t1) => L + (W - L - Rr) * (t1 === t0 ? 1 : (t - t0) / (t1 - t0));
  function draw(points) {
    pts = points;
    root.replaceChildren();
    if (points.length < 2) { root.append(svg('text', {x: W / 2, y: H / 2, class: 'c-empty'}, 'данные копятся…')); return; }
    const t0 = points[0].t, t1 = points.at(-1).t;
    let top = max ?? Math.max(...series.flatMap(s => points.map(p => p[s.key] ?? 0)), 1e-9) * 1.15;
    if (!max) top = niceTop(top);
    const y = v => T + (H - T - B) * (1 - clip(v / top, 0, 1));
    for (let i = 0; i <= 4; i++) {
      const v = top * i / 4, yy = y(v);
      root.append(svg('line', {x1: L, x2: W - Rr, y1: yy, y2: yy, class: 'c-grid'}), svg('text', {x: L - 5, y: yy + 4, class: 'c-axis', 'text-anchor': 'end'}, fmt(v)));
    }
    const span = t1 - t0;
    for (let i = 0; i <= 4; i++) {
      const t = t0 + span * i / 4, d = new Date(t * 1000);
      root.append(svg('text', {x: x(t, t0, t1), y: H - 4, class: 'c-axis', 'text-anchor': i === 0 ? 'start' : i === 4 ? 'end' : 'middle'},
        span > 86400 ? d.toLocaleDateString('ru-RU', {day: 'numeric', month: 'short'}) + ' ' + d.toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'})
          : d.toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit', second: span < 900 ? '2-digit' : undefined})));
    }
    const id = 'g' + Math.random().toString(36).slice(2, 8);
    series.forEach((s, index) => {
      const own = points.filter(p => p[s.key] != null);
      if (own.length < 2) return;
      const line = own.map((p, i) => `${i ? 'L' : 'M'}${x(p.t, t0, t1).toFixed(1)} ${y(p[s.key]).toFixed(1)}`).join(' ');
      root.append(svg('defs', {}, svg('linearGradient', {id: id + index, x1: 0, y1: 0, x2: 0, y2: 1},
        svg('stop', {offset: '0%', 'stop-color': s.color, 'stop-opacity': '.38'}), svg('stop', {offset: '100%', 'stop-color': s.color, 'stop-opacity': '0'}))));
      root.append(svg('path', {d: `${line} L${x(own.at(-1).t, t0, t1).toFixed(1)} ${H - B} L${x(own[0].t, t0, t1).toFixed(1)} ${H - B} Z`, fill: `url(#${id}${index})`}),
        svg('path', {d: line, class: 'c-line', stroke: s.color}));
    });
    now.textContent = series.map(s => { const v = points.findLast(p => p[s.key] != null)?.[s.key]; return v == null ? '' : s.label + ' ' + fmt(v); }).filter(Boolean).join(' · ');
    box.dataset.range = `${t0},${t1},${top}`;
  }
  const niceTop = v => { const p = 10 ** Math.floor(Math.log10(v)); const n = v / p; return (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p; };
  root.addEventListener('pointermove', event => {
    if (pts.length < 2) return;
    const rect = root.getBoundingClientRect();
    const ratio = clip((event.clientX - rect.left) / rect.width * W, L, W - Rr);
    const [t0, t1] = box.dataset.range.split(',').map(Number);
    const t = t0 + (t1 - t0) * (ratio - L) / (W - L - Rr);
    const p = pts.reduce((a, b) => Math.abs(b.t - t) < Math.abs(a.t - t) ? b : a);
    tip.hidden = false;
    tip.style.left = clip((ratio / W) * 100, 12, 80) + '%';
    tip.replaceChildren(el('b', {}, new Date(p.t * 1000).toLocaleString('ru-RU')), ...series.map(s => el('div', {}, el('i', {style: 'background:' + s.color}), s.label + ': ' + (p[s.key] == null ? '—' : fmt(p[s.key])))));
  });
  root.addEventListener('pointerleave', () => { tip.hidden = true; });
  return {node: box, draw};
}

const meterBar = (percent, label) => {
  const fill = el('span', {}); fill.style.width = clip(percent, 0, 100) + '%'; fill.style.background = zone(percent, 75, 90);
  return el('div', {className: 'meter', role: 'img', 'aria-label': label + ': ' + Math.round(percent) + '%'}, fill);
};
const chips = (named, failed) => el('div', {className: 'chips'}, Object.entries(named || {}).map(([name, state]) =>
  el('span', {className: 'chip ' + (state === 'running' ? 'on' : state === 'failed' ? 'off' : 'idle')}, name + ' · ' + (state === 'running' ? 'работает' : state === 'failed' ? 'сбой' : state))),
  (failed || []).filter(n => !(named || {})[n]).map(n => el('span', {className: 'chip off'}, n + ' · сбой')));
const rows = (headings, data) => el('div', {className: 'scroll'}, el('table', {className: 'table'},
  el('thead', {}, el('tr', {}, headings.map(h => el('th', {scope: 'col'}, h)))),
  el('tbody', {}, data.map(r => el('tr', {}, r.map(c => el('td', {}, c)))))));

// ---------- карточка одного сервера ----------
const RANGES = [['5 мин', 5], ['30 мин', 30], ['1 час', 60], ['6 ч', 360], ['24 ч', 1440], ['7 дн', 10080]];

function serverCard(info) {
  const id = info.id;
  const isOpen = store.get('open-' + id) === '1';
  const head = el('summary', {className: 'srv-head'});
  const body = el('div', {className: 'srv-body'});
  const root = el('details', {className: 'srv', open: isOpen}, head, body);
  root.addEventListener('toggle', () => { store.set('open-' + id, root.open ? '1' : '0'); if (root.open) built || build(); });
  let built = false, range = Number(store.get('range') || 5), last = info, timer = 0;
  const g = {cpu: gauge({label: 'Процессор', warn: 65, bad: 85}), mem: gauge({label: 'Память', warn: 75, bad: 90}),
    load: gauge({label: 'Нагрузка (load)', max: 4, unit: 'load на ядро', warn: 1.5, bad: 2.5, decimals: 2}),
    rx: gauge({label: 'Входящий трафик', max: 1000, unit: 'Мбит/с', warn: 600, bad: 900, format: v => v >= 100 ? v.toFixed(0) : v.toFixed(1)}),
    tx: gauge({label: 'Исходящий трафик', max: 1000, unit: 'Мбит/с', warn: 600, bad: 900, format: v => v >= 100 ? v.toFixed(0) : v.toFixed(1)}),
    temp: gauge({label: 'Температура', max: 110, unit: '°C', warn: 75, bad: 90}), gpu: gauge({label: 'Видеокарта', warn: 70, bad: 90}),
    disk: gauge({label: 'Диск (самый полный)', warn: 80, bad: 92})};
  const c = {cpu: chart({title: 'Процессор, %', series: [{key: 'cpu', label: 'CPU', color: BLUE}, {key: 'gpu', label: 'GPU', color: PINK}], fmt: v => v.toFixed(0) + '%', max: 100}),
    mem: chart({title: 'Память, %', series: [{key: 'mem', label: 'RAM', color: VIOLET}, {key: 'swap', label: 'swap', color: WARN}], fmt: v => v.toFixed(0) + '%', max: 100}),
    net: chart({title: 'Сеть, Мбит/с', series: [{key: 'rxm', label: 'вход', color: CYAN}, {key: 'txm', label: 'выход', color: OK}], fmt: v => v >= 10 ? v.toFixed(0) : v.toFixed(1)}),
    load: chart({title: 'Нагрузка (load average)', series: [{key: 'load', label: 'load1', color: WARN}], fmt: v => v.toFixed(2)}),
    io: chart({title: 'Диск: чтение и запись, МБ/с', series: [{key: 'drm', label: 'чтение', color: BLUE}, {key: 'dwm', label: 'запись', color: PINK}], fmt: v => v.toFixed(1)}),
    conn: chart({title: 'Соединения (ESTABLISHED)', series: [{key: 'conn', label: 'соединений', color: CYAN}], fmt: v => v.toFixed(0)}),
    temp: chart({title: 'Температура, °C', series: [{key: 'temp', label: '°C', color: BAD}], fmt: v => v.toFixed(0), max: 110})};
  const tables = el('div', {className: 'stack'});
  const gaugeRow = el('div', {className: 'gauges'});
  const chartRow = el('div', {className: 'charts'});
  const cores = el('div', {className: 'cores'});
  const speedBox = el('div', {className: 'speedbox'});
  const state = el('div', {className: 'srv-state'});
  const rangeBar = el('div', {className: 'ranges', role: 'group', 'aria-label': 'Период графиков'}, RANGES.map(([name, minutes]) =>
    el('button', {type: 'button', 'aria-pressed': String(minutes === range), onclick: () => { range = minutes; store.set('range', String(minutes)); [...rangeBar.children].forEach(b => b.setAttribute('aria-pressed', String(b.textContent === name))); loadHistory(); }}, name)));

  async function loadHistory() {
    if (!built || !root.open) return;
    try {
      const points = (await api(`/system/fleet/${id}/history?minutes=${range}`)).map(p => ({...p, rxm: mbit(p.rx), txm: mbit(p.tx), drm: (p.dr || 0) / 1048576, dwm: (p.dw || 0) / 1048576,
        gpu: p.gpu, temp: p.temp}));
      c.cpu.draw(points); c.mem.draw(points); c.net.draw(points); c.load.draw(points); c.io.draw(points); c.conn.draw(points); c.temp.draw(points);
    } catch (e) { /* график подождёт следующего замера */ }
  }

  function summary(data) {
    const v = data.view;
    const dot = el('span', {className: 'dot ' + (data.ok ? 'ok' : 'bad'), title: data.ok ? 'отвечает' : data.err});
    const mini = (name, value, text) => el('span', {className: 'mini'}, el('small', {}, name), value == null ? el('b', {}, '—') : el('b', {style: 'color:' + zone(value, 70, 90)}, text), value == null ? '' : meterBar(value, name));
    head.replaceChildren(el('span', {className: 'srv-title'}, dot, el('strong', {}, data.title), el('small', {className: 'muted'}, data.role + ' · ' + data.host)),
      v ? el('span', {className: 'minis'}, mini('CPU', v.cpu.pct, v.cpu.pct.toFixed(0) + '%'), mini('RAM', v.mem.pct, v.mem.pct.toFixed(0) + '%'),
        mini('Диск', Math.max(0, ...v.disks.map(d => d.pct)), Math.max(0, ...v.disks.map(d => d.pct)).toFixed(0) + '%'),
        el('span', {className: 'mini'}, el('small', {}, 'Сеть'), el('b', {}, '↓' + mbit(v.rx).toFixed(1) + ' ↑' + mbit(v.tx).toFixed(1)), el('small', {}, 'Мбит/с')),
        el('span', {className: 'mini'}, el('small', {}, 'Работает'), el('b', {}, uptime(v.uptime))))
        : el('span', {className: 'muted'}, data.access === false ? 'доступ ещё не настроен (см. «Подключение» ниже)' : data.err || 'нет данных'));
  }

  function update(data) {
    last = data;
    summary(data);
    if (!root.open) return;
    if (!built) build();
    const v = data.view;
    state.replaceChildren(...(data.ok ? [] : [el('p', {className: 'bad', role: 'alert'}, 'Сервер не ответил: ' + data.err + (v ? ' (ниже — последние известные данные)' : ''))]),
      v ? el('p', {className: 'muted'}, [v.os, v.kernel, v.model, v.ncores ? v.ncores + ' ядер' : '', v.mem.total ? 'RAM ' + bytes(v.mem.total) : '', 'ответ за ' + v.took + ' мс',
        'данные ' + (data.age ?? '?') + ' с назад'].filter(Boolean).join(' · ')) : null, v?.note ? el('p', {className: 'muted'}, v.note) : null);
    if (!v) return;
    g.cpu.set(v.cpu.pct, v.cpu.user == null ? '' : `польз. ${v.cpu.user}% · сист. ${v.cpu.sys}% · io ${v.cpu.iowait}% · steal ${v.cpu.steal}%`);
    g.mem.set(v.mem.pct, `${bytes(v.mem.used)} из ${bytes(v.mem.total)}` + (v.mem.swap_total ? ` · swap ${v.mem.swap_pct}%` : ''));
    g.load.set(v.ncores ? v.load[0] / v.ncores : v.load[0], `${v.load.map(x => x.toFixed(2)).join(' / ')} · ядер ${v.ncores || '?'}`);
    for (const key of ['rx', 'tx']) g[key].set(mbit(v[key]), `${bytes(v[key])}/с`);
    const temp = Math.max(0, ...v.temps.map(t => t.c));
    g.temp.set(v.temps.length ? temp : null, v.temps.length ? v.temps.slice(0, 3).map(t => `${t.label} ${t.c.toFixed(0)}°`).join(' · ') : 'датчиков нет (виртуальный сервер)');
    const gpu = v.gpu[0];
    g.gpu.set(gpu ? gpu.util : null, gpu ? `${gpu.name}${gpu.mem_total ? ' · ' + gpu.mem_used + '/' + gpu.mem_total + ' МБ' : ''}${gpu.temp != null ? ' · ' + gpu.temp + '°' : ''}` : 'видеокарты нет');
    const fullest = [...v.disks].sort((a, b) => b.pct - a.pct)[0];
    g.disk.set(fullest ? fullest.pct : null, fullest ? `${fullest.mount}: свободно ${bytes(fullest.free)}` : '');
    cores.replaceChildren(...(v.cores.length ? [el('h3', {}, `Ядра процессора (${v.cores.length})`), el('div', {className: 'core-grid'}, v.cores.map((p, i) => {
      const cell = el('div', {className: 'core', title: `ядро ${i}: ${p}%${v.mhz[i] ? ', ' + v.mhz[i] + ' МГц' : ''}`}, el('i', {style: `height:${clip(p, 2, 100)}%;background:${zone(p, 65, 85)}`}), el('small', {}, String(i)));
      return cell;
    }))] : []));
    const procs = v.procs;
    tables.replaceChildren(
      el('div', {className: 'two'},
        el('section', {}, el('h3', {}, 'Что грузит процессор'), rows(['Программа', 'Процессов', 'CPU %', 'Память'], procs.top_cpu.map(p => [p.name, String(p.n), p.cpu.toFixed(1), bytes(p.rss)]))),
        el('section', {}, el('h3', {}, 'Что занимает память'), rows(['Программа', 'Процессов', 'Память', '% RAM'], procs.top_mem.map(p => [p.name, String(p.n), bytes(p.rss), p.mem.toFixed(1)])))),
      el('section', {}, el('h3', {}, 'Диски'), rows(['Раздел', 'Занято', 'Свободно', ''], v.disks.map(d => [d.mount + (d.dev ? ' (' + d.dev + (d.fs ? ', ' + d.fs : '') + ')' : ''), `${bytes(d.used)} из ${bytes(d.size)} · ${d.pct}%`, bytes(d.free), meterBar(d.pct, d.mount)])),
        Object.keys(v.io).length ? rows(['Устройство', 'Чтение', 'Запись', 'Операций/с', 'Занято'], Object.entries(v.io).map(([n, x]) => [n, bytes(x.r) + '/с', bytes(x.w) + '/с', x.iops.toFixed(0), x.busy.toFixed(0) + '%'])) : null),
      el('section', {}, el('h3', {}, 'Сетевые интерфейсы'), rows(['Интерфейс', 'Вход', 'Выход', 'Пакетов/с', 'Скорость порта', 'Ошибки'], Object.entries(v.net).map(([n, x]) =>
        [n + (x.up ? '' : ' (не активен)'), fmtMbit(x.rx), fmtMbit(x.tx), `${x.rxp.toFixed(0)} / ${x.txp.toFixed(0)}`, x.mbit ? x.mbit + ' Мбит/с' : '—', String(x.err)]))),
      el('section', {}, el('h3', {}, 'Службы' + (v.services.running != null ? ` (запущено ${v.services.running})` : '')), chips(v.services.named, v.services.failed),
        v.services.failed.length ? el('p', {className: 'bad'}, 'Со сбоем: ' + v.services.failed.join(', ')) : el('p', {className: 'muted'}, 'Сбойных служб нет.')),
      el('div', {className: 'two'},
        el('section', {}, el('h3', {}, 'Соединения'), el('p', {className: 'muted'}, Object.entries(v.sockets.states).map(([k, n]) => `${k}: ${n}`).join(' · ') || '—'),
          rows(['Порт', 'Соединений'], Object.entries(v.sockets.by_port || {}).map(([p, n]) => [p, String(n)]))),
        v.sockets.listen.length ? el('section', {}, el('h3', {}, 'Открытые порты'), rows(['Адрес', 'Программа'], v.sockets.listen.slice(0, 16).map(l => [l.addr, l.proc]))) : null),
      v.temps.length || v.gpu.length ? el('section', {}, el('h3', {}, 'Датчики'), rows(['Датчик', 'Значение'], [...v.temps.map(t => [`${t.chip} ${t.label}`, t.c.toFixed(1) + ' °C']),
        ...v.gpu.map(x => [`GPU ${x.i} ${x.name}`, `${x.util}% · память ${x.mem_used}/${x.mem_total} МБ · ${x.temp}°C${x.power != null ? ' · ' + x.power + ' Вт' : ''}`])])) : null,
      el('p', {className: 'muted'}, `Процессов всего: ${procs.count ?? '—'}${Object.keys(procs.states || {}).length ? ' (' + Object.entries(procs.states).map(([k, n]) => k + ':' + n).join(' ') + ')' : ''}`
        + (v.psi.cpu != null ? ` · давление CPU/память/диск: ${v.psi.cpu}/${v.psi.memory}/${v.psi.io}%` : '') + (v.users.length ? ' · вошли по ssh: ' + v.users.length : '')));
    drawSpeed(data.speed);
  }

  let speedDial = null;
  function drawSpeed(sp) {
    const supported = id !== 'stalker';
    if (!speedDial) {
      speedDial = {down: gauge({label: 'Скачивание', max: 1000, unit: 'Мбит/с', warn: 1e9, bad: 2e9, format: v => v >= 100 ? v.toFixed(0) : v.toFixed(1)}),
        up: gauge({label: 'Отдача', max: 1000, unit: 'Мбит/с', warn: 1e9, bad: 2e9, format: v => v >= 100 ? v.toFixed(0) : v.toFixed(1)})};
    }
    const r = sp.last;
    speedDial.down.set(r?.ok ? r.down_mbit : null, r ? (r.ok ? new Date(r.at * 1000).toLocaleString('ru-RU') : r.error || r.down_error || '') : 'замера ещё не было');
    speedDial.up.set(r?.ok ? r.up_mbit : null, '');
    const button = action(sp.running ? 'Идёт замер…' : 'Замерить скорость (≈10 с)', async () => {
      await api(`/system/fleet/${id}/speed`, 'POST', {}); tell('Замер запущен: около 10 секунд, канал сервера на это время занят');
    }, true, supported ? 'Скачивание и отдача через speed.cloudflare.com' : 'На «Сталкере» ничего не меняем без вашего разрешения');
    button.disabled = sp.running || !supported;
    speedBox.replaceChildren(el('h3', {}, 'Замер скорости интернета'), el('div', {className: 'gauges'}, speedDial.down.node, speedDial.up.node),
      bar(button, supported ? el('small', {className: 'muted'}, 'Идёт с самого сервера через speed.cloudflare.com; сервер на 10 секунд занимает свой канал.')
        : el('small', {className: 'muted'}, 'На «Сталкере» замер скорости не установлен: для него нужен агент, а менять там что-либо можно только с вашего разрешения.')),
      sp.log.length > 1 ? rows(['Когда', 'Скачивание', 'Отдача'], [...sp.log].reverse().map(x => [new Date(x.at * 1000).toLocaleString('ru-RU'), x.ok ? x.down_mbit + ' Мбит/с' : (x.error || 'ошибка'), x.ok ? x.up_mbit + ' Мбит/с' : '—'])) : null);
  }

  function build() {
    built = true;
    gaugeRow.replaceChildren(g.cpu.node, g.mem.node, g.load.node, g.rx.node, g.tx.node, g.disk.node, g.temp.node, g.gpu.node);
    chartRow.replaceChildren(c.cpu.node, c.mem.node, c.net.node, c.load.node, c.io.node, c.conn.node, c.temp.node);
    body.replaceChildren(state, gaugeRow, el('div', {className: 'bar spread'}, el('h3', {}, 'Графики'), rangeBar), chartRow, cores, speedBox, tables);
    loadHistory();
    clearInterval(timer);
    timer = setInterval(() => { if (root.isConnected && root.open) loadHistory(); }, 10000);
  }

  update(info);
  if (isOpen) build(), update(info);
  return {node: root, update, dispose: () => clearInterval(timer)};
}

// ---------- страница ----------
export async function fleetSection() {
  let data = await api('/system/fleet');
  const cards = new Map();
  const list = el('div', {className: 'fleet'});
  for (const item of data) {
    const card = serverCard(item);
    cards.set(item.id, card);
    list.append(card.node);
  }
  const setup = el('details', {className: 'srv'}, el('summary', {className: 'srv-head'}, el('strong', {}, 'Подключение серверов «Астра» и «Флюс»')),
    el('div', {className: 'srv-body'}, el('p', {className: 'muted'}, 'Панель читает эти серверы по ssh отдельным ключом: на них разрешён только наш отчёт (только чтение), с адреса «Оператора», без терминала. '
      + 'Ничего из существующего там не меняется; перед записью ключа делается копия authorized_keys, откат — run-fleet-rollback.bat. '
      + 'Установка: на ПК запустите G:\\evvant\\Projects\\SSH\\run-fleet-install.bat.'),
      ...data.filter(s => s.kind === 'ssh').map(s => el('p', {}, s.title + ': ', el('span', {className: 'badge'}, s.access ? 'доступ настроен' : 'доступ не настроен')))));
  let timer = setInterval(async () => {
    if (!list.isConnected) return;
    try {
      data = await api('/system/fleet');
      data.forEach(item => cards.get(item.id)?.update(item));
    } catch (e) { /* связь с панелью пропала на секунду — следующий опрос подхватит */ }
  }, 5000);
  const node = el('div', {className: 'stack'}, el('div', {className: 'bar spread'}, el('h2', {}, 'Мониторинг серверов'),
    el('small', {className: 'muted'}, 'обновляется каждые 5 секунд · нажмите на сервер, чтобы развернуть')), list, setup);
  return {node, dispose: () => { clearInterval(timer); cards.forEach(c => c.dispose()); }};
}
