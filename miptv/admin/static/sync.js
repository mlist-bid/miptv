// M-лист → «Синхронизация со Сталкером»: сравнение каналов портала и плейлиста. Страница ничего не переносит, только показывает и помечает.
import {action, api, el, tell} from './common.js';

const STATES = {
  missing: ['Нет в плейлисте', '✕', 'bad'], hidden: ['В плейлисте скрыт', '◑', 'warn'], both: ['Есть в обоих', '✓', 'ok'],
  sdis: ['В Сталкере выключен', '‖', 'warn'], extra: ['Только в плейлисте', '+', 'info'], off: ['Неактивные', '○', 'dim'],
};
const HINTS = {
  missing: 'Включён в Сталкере, в плейлисте такого канала нет совсем', hidden: 'Включён в Сталкере, в плейлисте есть, но скрыт от абонентов',
  both: 'Включён в Сталкере и виден в плейлисте', sdis: 'Виден в плейлисте, а в Сталкере этот канал выключен',
  extra: 'Виден в плейлисте, в Сталкере такого канала нет', off: 'Выключен или скрыт там, где он есть: абоненты его нигде не видят',
};
const KINDS = {flus: 'Флюс', astra: 'Астра', kino: 'Наши кинозалы', ext: 'Внешний (регион.)', none: 'Нет адреса'};
const EPG = {
  same: ['ID одинаковый', 'ok'], prefix: ['Отличается только приставкой', 'info'], diff: ['ID разный', 'warn'],
  no_pl: ['Нет ID в плейлисте', 'warn'], no_st: ['Нет ID в Сталкере', 'warn'], none: ['Нет ID нигде', 'dim'],
};
const MARKS = {yes: ['Переносить', '✓', 'ok'], no: ['Не нужно', '✕', 'bad'], ask: ['Под вопросом', '?', 'warn']};
const PAGE = 100;
const num = value => Number(value || 0).toLocaleString('ru-RU');
const icon = name => { // значок из общего набора панели
  const ns = 'http://www.w3.org/2000/svg';
  const svg = document.createElementNS(ns, 'svg');
  svg.setAttribute('class', 'icon');
  svg.setAttribute('aria-hidden', 'true');
  const use = document.createElementNS(ns, 'use');
  use.setAttribute('href', '/admin/static/icons.svg#' + name);
  svg.append(use);
  return svg;
};
const tag = (text, tone, title = '') => el('span', {className: 'sy-tag ' + tone, title}, text);

export async function syncView() {
  const blank = {q: '', state: 'missing', kind: '', epg: '', mark: '', group: '', pgroup: '', host: '', group_diff: false, typo: false, by_name: false, sort: '', desc: false};
  let f = {...blank}, offset = 0, last = null, turn = 0, timer = null, tab = 'channels';
  const picked = new Set();
  const cards = el('div', {className: 'sy-cards'});
  const chips = el('div', {className: 'sy-filters'});
  const body = el('div', {});
  const selects = el('div', {className: 'sy-selects'});
  const stamp = el('span', {className: 'muted sy-small'});
  const query = el('input', {type: 'search', placeholder: 'Название, №, ID EPG или адрес', 'aria-label': 'Поиск канала', oninput: () => {
    clearTimeout(timer);
    timer = setTimeout(() => change({q: query.value.trim()}), 350);
  }});

  const change = patch => { Object.assign(f, patch); offset = 0; picked.clear(); return load(); };
  const chip = (label, count, on, handler, title = '', tone = '') => el('button', {type: 'button', title, className: 'sy-chip ' + tone + (on ? ' on' : ''),
    'aria-pressed': String(on), onclick: () => run(handler)}, label, count === null ? null : el('b', {}, num(count)));
  const run = job => Promise.resolve().then(job).catch(error => tell(error.message, true));

  function drawCards(d) {
    const t = d.totals, s = d.facets.state;
    const source = (name, main, rest, ic) => el('div', {className: 'sy-card'}, icon(ic), el('div', {}, el('small', {}, name), el('strong', {}, num(main)), el('span', {className: 'muted'}, rest)));
    cards.replaceChildren(
      source('Сталкер', t.stalker_on, 'включено из ' + num(t.stalker), 'tv'),
      source('Плейлист', t.playlist_on, 'видно из ' + num(t.playlist), 'users'),
      ...Object.entries(STATES).map(([key, [label, sign, tone]]) => el('button', {type: 'button', title: HINTS[key], 'aria-pressed': String(f.state === key),
        className: 'sy-card sy-state ' + tone + (f.state === key ? ' on' : ''), onclick: () => run(() => { tab = 'channels'; drawTabs(); return change({state: f.state === key ? '' : key}); })},
      el('i', {}, sign), el('div', {}, el('small', {}, label), el('strong', {}, num(s[key]))))));
  }

  function drawFilters(d) {
    const group = (label, ...nodes) => el('div', {className: 'sy-frow'}, el('span', {className: 'sy-flabel'}, label), nodes);
    const row = (name, map, counts) => Object.entries(map).filter(([key]) => counts[key] || f[name] === key)
      .map(([key, value]) => chip(Array.isArray(value) ? value[0] : value, counts[key] || 0, f[name] === key, () => change({[name]: f[name] === key ? '' : key})));
    chips.replaceChildren(
      group('Источник', row('kind', KINDS, d.facets.kind)),
      group('ID EPG', row('epg', EPG, d.facets.epg)),
      group('Группа', chip('Группа отличается', null, f.group_diff, () => change({group_diff: !f.group_diff}), 'Канал в плейлисте лежит не в той группе, где большинство каналов этой категории Сталкера')),
      group('Адрес', chip('Другой поток', d.totals.by_name, f.by_name, () => change({by_name: !f.by_name, state: ''}), 'Название совпало, а поток в плейлисте другой'),
        chip('Похоже на опечатку', d.totals.typo, f.typo, () => change({typo: !f.typo, state: ''}), 'Адреса отличаются одной-двумя буквами: канал в плейлисте может не работать')),
      group('Пометка', row('mark', {'-': 'Без пометки', ...MARKS}, d.facets.mark)));
    const pick = (label, name, list) => {
      const box = el('select', {'aria-label': label, onchange: () => run(() => change({[name]: box.value}))}, el('option', {value: ''}, label + ': все'),
        list.map(item => el('option', {value: item, selected: f[name] === item}, item)));
      return box;
    };
    selects.replaceChildren(pick('Категория Сталкера', 'group', d.groups), pick('Группа плейлиста', 'pgroup', d.pgroups),
      f.host ? chip('Сервер: ' + f.host + ' ✕', null, true, () => change({host: ''})) : '',
      Object.keys(blank).some(key => key !== 'state' && f[key] !== blank[key]) || f.state !== blank.state
        ? el('button', {type: 'button', className: 'sy-btn', onclick: () => { query.value = ''; run(() => change({...blank})); }}, 'Сбросить фильтры') : '');
  }

  const epgCell = (value, other) => value ? el('code', {title: value}, value) : el('span', {className: 'muted'}, other ? '—' : '');
  function mark(ids, value, extra = {}) {
    return api('/sync/marks', 'POST', {mark: value, ids, ...extra}).then(result => {
      tell(value ? `Помечено каналов: ${num(result.changed)}. В плейлист ничего не перенесено` : `Пометка снята: ${num(result.changed)}`);
      picked.clear();
      return load();
    });
  }

  function markButtons(row) {
    if (!row.sid) return el('span', {className: 'muted'}, '');
    return el('div', {className: 'sy-marks'}, Object.entries(MARKS).map(([key, [label, sign, tone]]) => el('button', {type: 'button', title: label, 'aria-label': label + ': ' + row.name,
      'aria-pressed': String(row.mark === key), className: 'sy-mark ' + tone + (row.mark === key ? ' on' : ''), onclick: () => run(() => mark([row.sid], row.mark === key ? '' : key))}, sign)));
  }

  function line(row) {
    const [label, sign, tone] = STATES[row.state];
    const box = row.sid ? el('input', {type: 'checkbox', checked: picked.has(row.sid), 'aria-label': 'Выбрать ' + row.name, onchange: () => {
      if (box.checked) picked.add(row.sid); else picked.delete(row.sid);
      drawBulk();
    }}) : '';
    const [epgText, epgTone] = EPG[row.epg_state];
    return el('tr', {},
      el('td', {}, box),
      el('td', {}, tag(sign, tone, label + '. ' + HINTS[row.state])),
      el('td', {className: 'sy-num'}, row.number ?? ''),
      el('td', {className: 'sy-name'}, row.sid ? el('a', {href: '/admin/#stalker/channels', title: 'Открыть каналы Сталкера'}, row.name) : el('span', {className: 'muted'}, 'нет в Сталкере'),
        row.sid && !row.on ? el('small', {className: 'muted'}, ' выключен') : ''),
      el('td', {}, row.group),
      el('td', {className: 'sy-name'}, row.pid ? [row.pname, row.pon ? '' : el('small', {className: 'muted'}, ' скрыт'),
        row.typo ? tag('опечатка?', 'bad', 'Адреса отличаются одной-двумя буквами.\nСталкер: ' + row.url + '\nПлейлист: ' + row.purl) : row.how === 'name' ? tag('другой поток', 'info', 'Поток другой, совпало только название. Адрес в плейлисте: ' + row.purl) : '',
        row.shared > 1 ? tag('×' + row.shared, 'dim', 'На этот канал плейлиста приходится несколько каналов Сталкера с тем же потоком') : '']
        : [el('span', {className: 'muted'}, 'нет'), row.similar ? el('small', {className: 'sy-like', title: 'В плейлисте есть канал с похожим названием (другое качество)'}, 'похож: ' + row.similar) : '']),
      el('td', {}, row.pgroup ? [row.pgroup, row.group_diff ? tag('≠', 'warn', 'Большинство каналов этой категории лежит в группе «' + row.target + '»') : '']
        : row.target ? el('span', {className: 'sy-target', title: 'Сюда попадает большинство каналов этой категории Сталкера'}, '→ ' + row.target) : ''),
      el('td', {}, epgCell(row.epg, true)),
      el('td', {}, epgCell(row.pepg, row.pid), row.pid && row.sid ? el('span', {className: 'sy-dot ' + epgTone, title: epgText}) : ''),
      el('td', {}, tag(KINDS[row.kind], row.kind), el('button', {type: 'button', className: 'sy-host', title: (row.url || '') + '\nНажмите, чтобы оставить только этот сервер',
        onclick: () => run(() => change({host: row.host}))}, row.host)),
      el('td', {}, markButtons(row)));
  }

  const bulk = el('div', {className: 'sy-bulk'});
  function drawBulk() {
    const many = picked.size;
    const total = Object.entries(last?.facets.mark || {}).filter(([key]) => !f.mark || f.mark === key).reduce((sum, [, n]) => sum + n, 0);
    const buttons = (ids, extra, count) => [...Object.entries(MARKS), ['', ['Снять пометку', '', '']]].map(([key, [label, sign, tone]]) =>
      el('button', {type: 'button', className: 'sy-btn ' + tone, disabled: !count, onclick: () => {
        if (extra.filter && !confirm(`${label}: ${num(count)} каналов. Меняется только пометка, в плейлист ничего не переносится. Продолжить?`)) return;
        run(() => mark(ids, key, extra));
      }}, sign ? sign + ' ' : '', label));
    bulk.replaceChildren(el('span', {className: 'muted'}, many ? 'Выбрано: ' + num(many) : 'Всё найденное: ' + num(total)),
      ...(many ? buttons([...picked], {}, many) : buttons([], {filter: {...f}, expect: total}, total)),
      el('a', {className: 'sy-btn', href: '/api/admin/sync/export?filter=' + encodeURIComponent(JSON.stringify(f)), download: ''}, '⬇ Скачать таблицу'));
  }

  function drawTable(d) {
    const head = (label, key) => {
      const on = f.sort === key || (key === 'number' && !f.sort);
      return el('th', {scope: 'col', 'aria-sort': on ? (f.desc ? 'descending' : 'ascending') : false},
        el('button', {type: 'button', className: 'sy-sort', onclick: () => run(() => change({sort: key, desc: on ? !f.desc : false}))}, label, on ? (f.desc ? ' ▾' : ' ▴') : ''));
    };
    const all = el('input', {type: 'checkbox', 'aria-label': 'Выбрать все на странице', onchange: () => {
      for (const row of d.rows) if (row.sid) { if (all.checked) picked.add(row.sid); else picked.delete(row.sid); }
      drawTable(d);
      drawBulk();
    }});
    const ids = d.rows.filter(row => row.sid);
    all.checked = ids.length > 0 && ids.every(row => picked.has(row.sid));
    const pages = Math.ceil(d.total / PAGE), page = offset / PAGE + 1;
    const go = value => run(() => { offset = value; return load(true); });
    const pager = el('div', {className: 'sy-pager'}, el('span', {className: 'muted'}, d.total ? `${num(offset + 1)}–${num(offset + d.rows.length)} из ${num(d.total)}` : ''),
      pages > 1 ? [el('button', {type: 'button', className: 'sy-btn', disabled: page <= 1, onclick: () => go(offset - PAGE)}, '‹ Назад'),
        el('span', {}, `${page} / ${pages}`), el('button', {type: 'button', className: 'sy-btn', disabled: page >= pages, onclick: () => go(offset + PAGE)}, 'Дальше ›')] : '');
    body.replaceChildren(bulk, d.rows.length ? el('div', {className: 'scroll sy-scroll', tabindex: '0', role: 'region', 'aria-label': 'Таблица каналов с прокруткой'}, el('table', {className: 'table sy-table'},
      el('thead', {}, el('tr', {}, el('th', {}, all), el('th', {scope: 'col', title: 'Состояние'}, ''), head('№', 'number'), head('Канал в Сталкере', 'name'), head('Категория', 'group'),
        el('th', {scope: 'col'}, 'Канал в плейлисте'), el('th', {scope: 'col'}, 'Группа плейлиста'), el('th', {scope: 'col'}, 'ID EPG Сталкер'), el('th', {scope: 'col'}, 'ID EPG плейлист'),
        head('Источник', 'host'), el('th', {scope: 'col'}, 'Перенос'))),
      el('tbody', {}, d.rows.map(line)))) : el('p', {className: 'empty'}, 'По этим фильтрам каналов нет'), pager);
  }

  async function drawGroups() {
    const list = await api('/sync/groups');
    if (tab !== 'groups') return;
    const open = (group, state) => run(async () => { tab = 'channels'; drawTabs(); query.value = ''; await change({...blank, group, state}); });
    const link = (value, group, state, tone) => value ? el('button', {type: 'button', className: 'sy-link ' + tone, onclick: () => open(group, state)}, num(value)) : el('span', {className: 'muted'}, '0');
    body.replaceChildren(el('div', {className: 'scroll sy-scroll', tabindex: '0', role: 'region', 'aria-label': 'Таблица групп с прокруткой'}, el('table', {className: 'table sy-table'},
      el('thead', {}, el('tr', {}, ['Категория Сталкера', 'Включено', 'Подходящая группа плейлиста', 'Видно в группе', 'Есть в обоих', 'Скрыто', 'Не хватает', 'Готово', 'В других группах']
        .map(title => el('th', {scope: 'col'}, title)))),
      el('tbody', {}, list.map(item => {
        const done = item.active ? Math.round(item.both * 100 / item.active) : 0;
        const fill = el('i');
        fill.style.width = done + '%'; // через свойство: строчные стили в разметке панель запрещает
        return el('tr', {}, el('td', {className: 'sy-name'}, el('button', {type: 'button', className: 'sy-link', onclick: () => open(item.group, '')}, item.group)), el('td', {className: 'sy-num'}, num(item.active)),
          el('td', {}, item.target || el('span', {className: 'bad'}, 'не нашлась')), el('td', {className: 'sy-num'}, item.target ? num(item.playlist) : ''),
          el('td', {className: 'sy-num'}, link(item.both, item.group, 'both', 'ok')), el('td', {className: 'sy-num'}, link(item.hidden, item.group, 'hidden', 'warn')),
          el('td', {className: 'sy-num'}, link(item.missing, item.group, 'missing', 'bad')),
          el('td', {}, el('span', {className: 'sy-bar', title: done + '% каналов категории видны в плейлисте'}, fill), ' ' + done + '%'),
          el('td', {className: 'muted'}, item.others.map(([name, count]) => name + ' (' + num(count) + ')').join(', ')));
      })))), el('p', {className: 'muted sy-small'}, 'Подходящая группа — та, где уже лежит большинство каналов этой категории. Нажмите на число, чтобы открыть эти каналы.'));
  }

  const tabs = el('div', {className: 'sy-tabs', role: 'group', 'aria-label': 'Вид'});
  const filters = el('div', {className: 'sy-panel'}, el('div', {className: 'sy-top'}, query, selects), chips);
  function drawTabs() {
    tabs.replaceChildren(...[['channels', 'Каналы', 'tv'], ['groups', 'Группы', 'journal']].map(([key, label, ic]) => el('button', {type: 'button', 'aria-pressed': String(tab === key), className: tab === key ? 'on' : '',
      onclick: () => run(() => { tab = key; drawTabs(); query.value = ''; f = {...blank, state: key === 'groups' ? '' : blank.state}; offset = 0; picked.clear(); return load().then(() => key === 'groups' ? drawGroups() : null); })}, icon(ic), label)));
    filters.hidden = tab !== 'channels';
  }

  async function load(keep = false, refresh = false) {
    const mine = ++turn;
    body.setAttribute('aria-busy', 'true');
    try {
      const d = await api('/sync/search', 'POST', {...f, limit: PAGE, offset, refresh});
      if (mine !== turn) return;
      last = d;
      stamp.textContent = 'Сравнение от ' + new Date(d.at * 1000).toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'})
        + (d.totals.doubles ? ' · повторов одного потока в плейлисте: ' + num(d.totals.doubles) : '');
      drawCards(d);
      drawFilters(d);
      if (tab === 'channels') { drawTable(d); drawBulk(); if (keep) body.scrollIntoView({block: 'start'}); }
    } finally { if (mine === turn) body.removeAttribute('aria-busy'); }
  }

  drawTabs();
  await load();
  const node = el('div', {className: 'stack sy'},
    el('div', {className: 'bar spread'}, el('h1', {}, 'Синхронизация со Сталкером'), el('div', {className: 'bar'}, stamp, action('↻ Сравнить заново', async () => {
      await load(false, true);
      if (tab === 'groups') await drawGroups();
    }))),
    el('p', {className: 'muted sy-small'}, 'Здесь только просмотр: каналы не переносятся, базы Сталкера и плейлиста не меняются. Пометки «переносить / не нужно» хранятся в панели.'),
    cards, tabs, filters, body);
  return {node, dispose: () => { turn++; clearTimeout(timer); }};
}
