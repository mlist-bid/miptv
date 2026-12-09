// «Сайт ЭПГ портала» — в стиле общего EPG-центра: плитки-счётчики, таблица источников (клик по заголовку сортирует),
// клик по источнику сразу открывает его каналы; у каждого канала меняется только ID ЭПГ (префикс + остальная часть).
import {action, api, el, tell} from './common.js';

const base = '/stalker/epgsite';
const num = v => v == null ? '—' : Number(v).toLocaleString('ru-RU');
const when = t => t ? new Date(t.replace(' ', 'T')).toLocaleString('ru-RU', {day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit'}) : '—';
const STATE = {fresh: ['свежий', 'ok'], aging: ['пора обновить', 'warn'], stale: ['давно не обновлялся', 'bad'], disabled: ['выключен', 'off'], unknown: ['нет даты', 'off']};
const ORDER = {fresh: 0, aging: 1, stale: 2, unknown: 3, disabled: 4};
const HOW = {id: 'по сверке ID', name: 'по названию', loose: 'почти (HD/SD)', '': 'не найден'};
const COLS = [['n', '№'], ['uri', 'Адрес'], ['prefix', 'Префикс'], ['channels', 'Каналов'], ['updated', 'Обновлён'], ['state', 'Состояние']];

export function epgSiteView() {
  const st = {data: null, sort: 'n', desc: false, filter: 'all', q: '', open: null, list: null, pack: null, plan: null, prefix: '', edit: new Map(), pick: new Set(), cq: ''};
  const root = el('div', {className: 'es stack'});
  let lower;

  async function load(refresh = false) { st.data = await api(base + (refresh ? '?refresh=true' : '')); paint(); }

  const sorted = () => {
    const q = st.q.trim().toLowerCase();
    const rows = st.data.sources.map((s, i) => ({...s, n: i + 1})).filter(s => (st.filter === 'all' || (st.filter === 'local' && s.local) || (st.filter === 'external' && !s.local) || (st.filter === 'on' && !s.disabled) || (st.filter === 'off' && s.disabled) || (st.filter === 'old' && (s.state === 'stale' || s.state === 'aging')))
      && (!q || s.uri.toLowerCase().includes(q) || s.prefix.toLowerCase().includes(q)));
    const key = {n: s => s.n, uri: s => s.uri.toLowerCase(), prefix: s => s.prefix.toLowerCase(), channels: s => s.channels, updated: s => s.updated || '', state: s => ORDER[s.state]}[st.sort];
    rows.sort((a, b) => key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0);
    return st.desc ? rows.reverse() : rows;
  };

  function chips() {
    const d = st.data, src = d.sources;
    const c = (big, label, on, click) => el('button', {type: 'button', className: 'es-chip2' + (on ? ' on' : ''), onclick: click}, el('strong', {}, big), el('small', {}, label));
    return el('div', {className: 'es-chips'},
      c(num(src.length), 'всего источников', st.filter === 'all', () => { st.filter = 'all'; paint(); }),
      c(num(src.filter(s => s.local && !s.disabled).length), 'localhost включено', st.filter === 'local', () => { st.filter = 'local'; paint(); }),
      c(num(src.filter(s => !s.local).length), 'внешних', st.filter === 'external', () => { st.filter = 'external'; paint(); }),
      c(num(src.filter(s => !s.disabled).length), 'включено', st.filter === 'on', () => { st.filter = 'on'; paint(); }),
      c(num(src.filter(s => s.disabled).length), 'выключено', st.filter === 'off', () => { st.filter = 'off'; paint(); }),
      c(num(src.filter(s => s.state === 'stale' || s.state === 'aging').length), 'давно не обновлялись', st.filter === 'old', () => { st.filter = 'old'; paint(); }));
  }

  function sourcesTable() {
    const rows = sorted();
    const head = el('tr', {}, ...COLS.map(([k, t]) => el('th', {}, el('button', {type: 'button', className: 'es-th' + (st.sort === k ? ' on' : ''), title: 'Сортировать',
      onclick: () => { if (st.sort === k) st.desc = !st.desc; else { st.sort = k; st.desc = false; } paint(); }}, t + (st.sort === k ? (st.desc ? ' ↓' : ' ↑') : '')))));
    return el('div', {className: 'es-wrap'}, el('table', {className: 'es-table'}, el('thead', {}, head), el('tbody', {}, rows.map(s => {
      const [label, kind] = STATE[s.state];
      return el('tr', {className: st.open === s.id ? 'open' : '', tabindex: '0', onclick: () => openSource(s), onkeydown: e => { if (e.key === 'Enter') openSource(s); }},
        el('td', {className: 'muted'}, String(s.n)), el('td', {}, el('a', {href: '#stalker/epgsite', onclick: e => e.preventDefault()}, s.uri), s.local ? el('small', {className: 'es-tag'}, 'localhost') : null),
        el('td', {}, el('code', {}, s.prefix || '—')), el('td', {}, num(s.channels)), el('td', {}, when(s.updated)),
        el('td', {}, el('span', {className: 'es-badge ' + kind, title: 'Когда Stalker последний раз загрузил файл'}, label + (s.age_hours != null && s.state !== 'disabled' ? (s.age_hours < 48 ? ` · ${Math.max(1, Math.round(s.age_hours))} ч` : ` · ${Math.round(s.age_hours / 24)} дн`) : ''))));
    }))), rows.length ? null : el('p', {className: 'muted'}, 'Ничего не найдено'));
  }

  async function openSource(s) {
    st.open = s.id; st.list = null; st.plan = null; st.pack = null; st.edit.clear(); st.pick.clear(); st.prefix = s.prefix; st.cq = '';
    paint();
    try { st.list = (await api(`${base}/${s.id}/channels`)).channels; } catch (e) { tell(e.message, true); }
    drawLower();
    lower?.scrollIntoView({behavior: 'smooth', block: 'start'});
  }

  // что сейчас стоит в строке: {prefix, rest}
  const src = () => st.data.sources.find(x => x.id === st.open);
  const cur = c => { const p = src().prefix; return (c.xmltv_id || '').startsWith(p) ? c.xmltv_id.slice(p.length) : c.xmltv_id; };
  const planRow = c => st.plan?.rows.find(r => r.itv_id === c.id);
  const rest = c => st.edit.get(c.id)?.rest ?? planRow(c)?.slug ?? cur(c);
  const prefixOf = c => st.edit.get(c.id)?.prefix ?? st.prefix;
  const newId = c => prefixOf(c) + rest(c);
  const changed = c => newId(c) !== c.xmltv_id;

  async function choosePack(id) {
    st.pack = id || null; st.plan = null; st.edit.clear();
    if (st.pack) {
      try { st.plan = await api(`${base}/${st.open}/plan?pack=${st.pack}&prefix=${encodeURIComponent(st.prefix)}`); } catch (e) { tell(e.message, true); }
    }
    st.pick = new Set(st.list.filter(changed).map(c => c.id));
    drawLower();
  }

  function drawLower() {
    const s = src();
    if (!s) { lower.replaceChildren(); return; }
    if (!st.list) { lower.replaceChildren(el('h2', {}, 'Каналы источника ', el('code', {}, s.prefix)), el('p', {className: 'muted'}, 'Загружаю…')); return; }
    const q = st.cq.trim().toLowerCase();
    const list = st.list.filter(c => !q || c.name.toLowerCase().includes(q) || c.xmltv_id.toLowerCase().includes(q) || newId(c).toLowerCase().includes(q));
    const packSel = el('select', {'aria-label': 'Набор EPG KIT', onchange: e => choosePack(Number(e.target.value))},
      el('option', {value: ''}, 'Набор EPG KIT (по желанию)…'),
      ...[...new Set(st.data.packs.map(p => p.group))].map(g => el('optgroup', {label: g || 'Без группы'}, ...st.data.packs.filter(p => p.group === g).map(p => el('option', {value: p.id, selected: st.pack === p.id}, `${p.title} (${p.channels})`)))));
    const prefix = el('input', {type: 'text', value: st.prefix, 'aria-label': 'Префикс для всех каналов', title: 'Новый префикс сразу у всех каналов источника',
      onchange: e => { st.prefix = e.target.value.trim(); st.edit.forEach(v => delete v.prefix); st.pick = new Set(st.list.filter(changed).map(c => c.id)); drawLower(); }});
    const dl = el('datalist', {id: 'es-kit'}, ...(st.plan?.candidates || []).map(c => el('option', {value: c.slug}, c.name)));
    const filter = el('input', {type: 'search', value: st.cq, placeholder: 'Фильтр по названию или ID', 'aria-label': 'Фильтр', oninput: e => { st.cq = e.target.value; clearTimeout(filter.t); filter.t = setTimeout(() => { drawLower(); lower.querySelector('input[type=search]')?.focus(); }, 250); }});
    const rows = list.map(c => {
      const row = planRow(c);
      const cb = el('input', {type: 'checkbox', checked: st.pick.has(c.id), 'aria-label': 'Сохранить ' + c.name, onchange: e => { e.target.checked ? st.pick.add(c.id) : st.pick.delete(c.id); foot(); }});
      const pi = el('input', {type: 'text', value: prefixOf(c), className: 'es-in es-pre', 'aria-label': 'Префикс', onchange: e => { const v = st.edit.get(c.id) || {}; v.prefix = e.target.value.trim(); st.edit.set(c.id, v); st.pick.add(c.id); drawLower(); }});
      const ri = el('input', {type: 'text', value: rest(c), list: 'es-kit', className: 'es-in', 'aria-label': 'ID канала', onchange: e => { const v = st.edit.get(c.id) || {}; v.rest = e.target.value.trim(); st.edit.set(c.id, v); st.pick.add(c.id); drawLower(); }});
      return el('tr', {className: changed(c) ? 'diff' : ''}, el('td', {}, cb), el('td', {}, String(c.number ?? '')), el('td', {}, c.name), el('td', {}, el('code', {}, c.xmltv_id)), el('td', {}, pi), el('td', {}, ri),
        el('td', {}, el('code', {className: changed(c) ? 'new' : ''}, newId(c))), st.plan ? el('td', {className: 'muted'}, st.edit.has(c.id) ? 'вручную' : HOW[row?.how ?? '']) : null);
    });
    const table = el('table', {className: 'es-table'}, el('thead', {}, el('tr', {}, ...['', '№', 'Канал в Stalker (название не меняется)', 'ID ЭПГ сейчас', 'Префикс', 'Остальная часть ID', 'ID ЭПГ станет', st.plan ? 'Как найден' : null].filter(h => h != null).map(h => el('th', {}, h)))), el('tbody', {}, rows));
    const footer = el('div', {className: 'es-foot'});
    function foot() {
      const n = st.list.filter(c => st.pick.has(c.id) && changed(c)).length;
      footer.replaceChildren(el('span', {}, `Каналов: ${st.list.length} · изменится ID у: ${st.list.filter(changed).length} · отмечено: ${n}`),
        el('div', {className: 'bar'}, el('button', {type: 'button', onclick: () => { st.pick = new Set(st.list.filter(changed).map(c => c.id)); drawLower(); }}, 'Отметить все изменённые'),
          el('button', {type: 'button', onclick: () => { st.pick.clear(); drawLower(); }}, 'Снять отметки'),
          el('button', {type: 'button', className: 'primary', disabled: !st.data.write || !n, title: st.data.write ? '' : 'Запись в Stalker выключена — сейчас только просмотр и подготовка', onclick: () => save()}, st.data.write ? `Сохранить в Stalker (${n})` : 'Запись выключена')));
    }
    async function save() {
      const items = st.list.filter(c => st.pick.has(c.id) && changed(c)).map(c => ({itv_id: c.id, new_id: newId(c)}));
      if (!confirm(`Записать в Stalker новые ID ЭПГ у ${items.length} каналов источника ${s.prefix}?\n\n${items.slice(0, 5).map(i => i.new_id).join('\n')}${items.length > 5 ? '\n…' : ''}\n\nСтарые ID сохранятся в «Сталкер → Журнал и откат».`)) return;
      try { const r = await api(`${base}/${s.id}/apply`, 'POST', {confirm: true, items}); tell(`Сохранено в Stalker: ${r.changed}`); await load(true); await openSource(src() || s); } catch (e) { tell(e.message, true); }
    }
    foot();
    lower.replaceChildren(el('h2', {}, 'Каналы источника ', el('code', {}, s.prefix), ' · ', num(st.list.length)),
      el('p', {className: 'muted'}, s.uri), 
      el('p', {className: 'muted'}, 'Меняется только ID ЭПГ канала. «Префикс» можно сменить сразу у всех (поле ниже) или у одного канала; «Остальная часть ID» — вписать вручную или выбрать из набора EPG KIT (подсказка по названию канала набора).'),
      el('div', {className: 'es-tools'}, el('label', {}, 'Новый префикс: ', prefix), packSel, filter), dl,
      st.list.length ? el('div', {className: 'es-wrap tall'}, table) : el('p', {className: 'muted'}, 'К этому префиксу не привязано ни одного канала.'), footer);
  }

  function addSource() {
    const uri = el('input', {type: 'url', placeholder: 'https://panel.mlist.bid/kit/armenia.xml.gz', 'aria-label': 'Адрес источника'});
    const prefix = el('input', {type: 'text', placeholder: 'Префикс, например armenia_', 'aria-label': 'Префикс'});
    const packs = el('select', {'aria-label': 'Набор EPG KIT', onchange: e => { const p = st.data.packs.find(x => String(x.id) === e.target.value); if (p) { uri.value = location.origin + '/kit/' + p.slug + '.xml.gz'; prefix.value = p.prefix || p.slug + '_'; } }},
      el('option', {value: ''}, 'Или выберите набор EPG KIT…'), ...st.data.packs.map(p => el('option', {value: p.id}, (p.group ? p.group + ' · ' : '') + p.title)));
    const box = el('dialog', {className: 'es-dialog'}, el('h2', {}, 'Добавить источник ЭПГ'),
      el('p', {className: 'muted'}, 'Адрес и префикс попадут в список источников Stalker. Пока запись выключена, кнопка сообщит об этом и ничего не изменит.'),
      packs, uri, prefix, el('div', {className: 'bar'}, el('button', {type: 'button', onclick: () => box.close()}, 'Отмена'),
        el('button', {type: 'button', className: 'primary', onclick: async () => { try { await api(base + '/source', 'POST', {uri: uri.value, prefix: prefix.value}); tell('Источник добавлен'); box.close(); await load(true); } catch (e) { tell(e.message, true); } }}, 'Добавить')));
    document.body.append(box); box.addEventListener('close', () => box.remove()); box.showModal();
  }

  function paint() {
    if (!st.data) return;
    const d = st.data;
    const q = el('input', {type: 'search', value: st.q, placeholder: 'Поиск по адресу или префиксу', 'aria-label': 'Поиск', oninput: e => { st.q = e.target.value; clearTimeout(q.t); q.t = setTimeout(() => { paint(); root.querySelector('.es-src input[type=search]')?.focus(); }, 250); }});
    const sw = el('button', {type: 'button', className: 'es-switch' + (d.write ? ' on' : ''), role: 'switch', 'aria-checked': String(d.write), onclick: async () => {
      if (!d.write && !confirm('Включить запись в Stalker?\n\nКнопки «Сохранить в Stalker» и «Добавить источник» начнут менять базу портала (только ID ЭПГ каналов и список источников). Всё пишется в журнал с откатом.')) return;
      try { await api(base + '/write', 'PUT', {on: !d.write}); await load(); } catch (e) { tell(e.message, true); }
    }}, el('span', {}, ''), d.write ? 'Запись в Stalker: ВКЛ' : 'Запись в Stalker: выкл');
    const keep = lower;
    lower = el('div', {className: 'es-lower'});
    root.replaceChildren(el('div', {className: 'es-hero'}, el('h1', {}, 'Сайт ЭПГ портала'), el('p', {className: 'muted'}, 'Все источники телепрограммы Stalker. Нажмите на заголовок колонки — сортировка, на источник — его каналы; меняется только ID ЭПГ.')),
      chips(), el('div', {className: 'es-src stack'}, el('div', {className: 'es-tools'}, q, action('⟳ Обновить список', async () => { await load(true); tell('Список перечитан из Stalker'); }),
        el('button', {type: 'button', className: 'primary', onclick: addSource}, '+ Добавить источник'), sw), sourcesTable()), lower);
    void keep;
    if (st.open) drawLower();
  }

  load().catch(e => root.replaceChildren(el('p', {className: 'bad'}, e.message)));
  return {node: root, dispose: () => {}};
}
