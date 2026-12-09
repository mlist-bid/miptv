// «Сайт ЭПГ портала» (Сталкер → ЭПГ портала → кнопка «Сайт ЭПГ портала»).
// 1) все источники ЭПГ, прописанные в Stalker, с сортировкой; клик по источнику — его каналы по префиксу;
// 2) перенос ID каналов источника на набор EPG KIT: соответствие каналов, правка вручную, сохранение в Stalker (по одному источнику).
import {action, api, el, tell} from './common.js';

const base = '/stalker/epgsite';
const num = v => v == null ? '—' : Number(v).toLocaleString('ru-RU');
const when = t => t ? new Date(t.replace(' ', 'T')).toLocaleString('ru-RU', {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}) : '—';
const ago = h => h == null ? '—' : h < 1 ? 'меньше часа назад' : h < 48 ? Math.round(h) + ' ч назад' : Math.round(h / 24) + ' дн назад';
const STATE = {fresh: ['свежий', 'ok'], aging: ['пора обновить', 'warn'], stale: ['давно не обновлялся', 'bad'], disabled: ['выключен', 'off'], unknown: ['нет даты', 'off']};
const HOW = {id: 'по сверке ID', name: 'по названию', loose: 'почти (HD/SD)', '': 'не найден', manual: 'выбран вручную'};
const SORTS = {id: 'по порядку в Stalker', uri: 'по адресу', prefix: 'по префиксу', updated: 'по дате обновления', channels: 'по количеству каналов'};

const chip = (text, on, click) => el('button', {type: 'button', className: 'es-chip' + (on ? ' on' : ''), onclick: click, 'aria-pressed': String(!!on)}, text);
const stat = (label, value, note = '') => el('div', {className: 'es-stat'}, el('small', {}, label), el('strong', {}, value), note ? el('small', {}, note) : null);

export function epgSiteView() {
  const st = {data: null, tab: 'sources', filter: 'all', sort: 'id', desc: false, q: '', open: null, map: null, source: null, pack: null, prefix: '', pick: new Map(), manual: new Map(), planQ: ''};
  const root = el('div', {className: 'es stack'});
  let channelsBox = null;

  async function load(refresh = false) {
    st.data = await api(base + (refresh ? '?refresh=true' : ''));
    paint();
  }

  function sorted() {
    const q = st.q.trim().toLowerCase();
    let rows = st.data.sources.filter(s => (st.filter === 'all' || (st.filter === 'local' && s.local) || (st.filter === 'external' && !s.local) || (st.filter === 'on' && !s.disabled) || (st.filter === 'old' && (s.state === 'stale' || s.state === 'aging')))
      && (!q || s.uri.toLowerCase().includes(q) || s.prefix.toLowerCase().includes(q)));
    const key = {id: s => s.id, uri: s => s.uri.toLowerCase(), prefix: s => s.prefix.toLowerCase(), updated: s => s.updated || '', channels: s => s.channels}[st.sort];
    rows = rows.slice().sort((a, b) => key(a) < key(b) ? -1 : key(a) > key(b) ? 1 : 0);
    return st.desc ? rows.reverse() : rows;
  }

  function header() {
    const d = st.data, local = d.sources.filter(s => s.local && !s.disabled).length, on = d.sources.filter(s => !s.disabled).length;
    const toggle = el('button', {type: 'button', className: 'es-switch' + (d.write ? ' on' : ''), role: 'switch', 'aria-checked': String(d.write), onclick: async () => {
      if (!d.write && !confirm('Включить запись в Stalker?\n\nТогда кнопки «Сохранить в Stalker» и «Добавить источник» начнут менять базу портала (только ID ЭПГ каналов и список источников). Каждое изменение пишется в «Сталкер → Журнал и откат» с копией «до».')) return;
      try { await api(base + '/write', 'PUT', {on: !d.write}); tell(d.write ? 'Запись в Stalker выключена' : 'Запись в Stalker включена'); await load(); } catch (e) { tell(e.message, true); }
    }}, el('span', {}, ''), d.write ? 'Запись в Stalker: ВКЛ' : 'Запись в Stalker: выкл');
    return el('div', {className: 'es-hero'},
      el('div', {}, el('h1', {}, 'Сайт ЭПГ портала'), el('p', {className: 'muted'}, 'Какие источники телепрограммы прописаны в Stalker, какие каналы к ним привязаны и как перенести их на наш EPG KIT. По умолчанию только просмотр.')),
      el('div', {className: 'es-stats'}, stat('Источников', num(d.sources.length), 'включено ' + num(on)), stat('localhost включено', num(local), 'нужно перенести'),
        stat('Каналов с ID', num(d.coverage.with_id), 'из ' + num(d.coverage.total))),
      el('div', {className: 'bar'}, toggle));
  }

  function tabs() {
    return el('div', {className: 'es-tabs', role: 'tablist'}, ...[['sources', 'Источники ЭПГ'], ['map', 'Перенос на EPG KIT']].map(([k, t]) =>
      el('button', {type: 'button', role: 'tab', className: st.tab === k ? 'on' : '', 'aria-selected': String(st.tab === k), onclick: () => { st.tab = k; paint(); }}, t)));
  }

  // ---------- вкладка «Источники» ----------
  function sources() {
    const rows = sorted();
    const q = el('input', {type: 'search', value: st.q, placeholder: 'Поиск по адресу или префиксу', 'aria-label': 'Поиск', oninput: e => { st.q = e.target.value; clearTimeout(q.t); q.t = setTimeout(() => { paint(); document.querySelector('.es input[type=search]')?.focus(); }, 300); }});
    const sort = el('select', {'aria-label': 'Сортировка', onchange: e => { st.sort = e.target.value; paint(); }}, ...Object.entries(SORTS).map(([k, t]) => el('option', {value: k, selected: st.sort === k}, 'Сортировка: ' + t)));
    const tool = el('div', {className: 'es-tools'}, q, sort,
      el('button', {type: 'button', onclick: () => { st.desc = !st.desc; paint(); }, title: 'Направление сортировки'}, st.desc ? '↓ по убыванию' : '↑ по возрастанию'),
      ...[['all', 'Все'], ['local', 'localhost'], ['external', 'Внешние'], ['on', 'Включённые'], ['old', 'Давно не обновлялись']].map(([k, t]) => chip(t, st.filter === k, () => { st.filter = k; paint(); })),
      action('⟳ Обновить список', async () => { await load(true); tell('Список перечитан из Stalker'); }),
      el('button', {type: 'button', className: 'primary', onclick: addSource}, '+ Добавить источник'));
    const table = el('table', {className: 'es-table'}, el('thead', {}, el('tr', {}, ...['№', 'Адрес', 'Префикс', 'Каналов', 'Обновлён', 'Состояние', ''].map(h => el('th', {}, h)))),
      el('tbody', {}, rows.map((s, i) => {
        const [label, kind] = STATE[s.state];
        return el('tr', {className: st.open === s.id ? 'open' : '', tabindex: '0', onclick: () => openSource(s), onkeydown: e => { if (e.key === 'Enter') openSource(s); }},
          el('td', {}, String(i + 1)), el('td', {}, el('code', {}, s.uri), s.local ? el('small', {className: 'es-tag'}, 'localhost') : null), el('td', {}, el('code', {}, s.prefix || '—')),
          el('td', {}, num(s.channels)), el('td', {}, when(s.updated), el('small', {className: 'muted'}, ' · ' + ago(s.age_hours))),
          el('td', {}, el('span', {className: 'es-badge ' + kind, title: 'Время последней загрузки файла самим Stalker'}, label)),
          el('td', {}, el('button', {type: 'button', onclick: e => { e.stopPropagation(); startMap(s); }}, 'Перенести →')));
      })));
    channelsBox = el('div', {className: 'es-drawer'});
    drawChannels();
    return el('div', {className: 'stack'}, tool, el('p', {className: 'muted'}, `Показано ${rows.length} из ${st.data.sources.length}. «Состояние» — когда Stalker в последний раз загрузил файл источника: до суток свежий, 1–2 суток пора обновить, дольше — давно не обновлялся. Нажмите на строку, чтобы увидеть каналы с этим префиксом.`),
      el('div', {className: 'es-wrap'}, table), channelsBox);
  }

  async function openSource(s) {
    st.open = st.open === s.id ? null : s.id;
    st.openChannels = null;
    paint();
    if (st.open) {
      try { st.openChannels = await api(`${base}/${s.id}/channels`); } catch (e) { tell(e.message, true); }
      drawChannels();
      channelsBox?.scrollIntoView({behavior: 'smooth', block: 'nearest'});
    }
  }

  function drawChannels() {
    if (!channelsBox) return;
    const s = st.data.sources.find(x => x.id === st.open);
    if (!s) { channelsBox.replaceChildren(); return; }
    const d = st.openChannels;
    channelsBox.replaceChildren(el('h2', {}, 'Каналы источника ', el('code', {}, s.prefix), d ? ' · ' + num(d.channels.length) : ''),
      !d ? el('p', {className: 'muted'}, 'Загружаю…') : !d.channels.length ? el('p', {className: 'muted'}, 'К этому префиксу в Stalker не привязано ни одного канала.')
        : el('div', {className: 'es-wrap'}, el('table', {className: 'es-table'}, el('thead', {}, el('tr', {}, ...['№', 'Канал', 'Жанр', 'ID ЭПГ', 'Вкл'].map(h => el('th', {}, h)))),
          el('tbody', {}, d.channels.map(c => el('tr', {}, el('td', {}, String(c.number ?? '')), el('td', {}, c.name), el('td', {className: 'muted'}, c.genre || ''), el('td', {}, el('code', {}, c.xmltv_id)), el('td', {}, c.status ? '✓' : '—')))))),
      el('div', {className: 'bar'}, el('button', {type: 'button', className: 'primary', onclick: () => startMap(s)}, 'Перенести эти каналы на EPG KIT →')));
  }

  function addSource() {
    const uri = el('input', {type: 'url', placeholder: 'https://panel.mlist.bid/kit/armenia.xml.gz', 'aria-label': 'Адрес источника'});
    const prefix = el('input', {type: 'text', placeholder: 'Префикс, например kit_armenia_', 'aria-label': 'Префикс'});
    const packs = el('select', {'aria-label': 'Взять из набора EPG KIT', onchange: e => { const p = st.data.packs.find(x => String(x.id) === e.target.value); if (p) { uri.value = location.origin + '/kit/' + p.slug + '.xml.gz'; prefix.value = p.prefix || 'kit_' + p.slug + '_'; } }},
      el('option', {value: ''}, 'Или выберите набор EPG KIT…'), ...st.data.packs.map(p => el('option', {value: p.id}, (p.group ? p.group + ' · ' : '') + p.title)));
    const box = el('dialog', {className: 'es-dialog'}, el('h2', {}, 'Добавить источник ЭПГ в Stalker'),
      el('p', {className: 'muted'}, 'Источник появится в списке Stalker (таблица epg_setting). Stalker сам скачает файл по адресу, а каналы получат ID «префикс + ID канала из набора». Запись должна быть включена вверху страницы.'),
      packs, uri, prefix, el('div', {className: 'bar'}, el('button', {type: 'button', onclick: () => box.close()}, 'Отмена'),
        el('button', {type: 'button', className: 'primary', onclick: async () => {
          try { await api(base + '/source', 'POST', {uri: uri.value, prefix: prefix.value}); tell('Источник добавлен в Stalker'); box.close(); await load(true); } catch (e) { tell(e.message, true); }
        }}, 'Добавить в Stalker')));
    document.body.append(box); box.addEventListener('close', () => box.remove()); box.showModal();
  }

  // ---------- вкладка «Перенос на EPG KIT» ----------
  function startMap(s) { st.tab = 'map'; st.source = s.id; st.map = null; st.pick.clear(); st.manual.clear(); paint(); }

  async function buildPlan() {
    if (!st.source || !st.pack) { tell('Выберите источник Stalker и набор EPG KIT', true); return; }
    try {
      st.map = await api(`${base}/${st.source}/plan?pack=${st.pack}&prefix=${encodeURIComponent(st.prefix)}`);
      st.pick.clear(); st.manual.clear();
      st.map.rows.forEach(r => { if (r.new_id && !r.same) st.pick.set(r.itv_id, true); });
      paint();
    } catch (e) { tell(e.message, true); }
  }

  const newId = r => st.manual.get(r.itv_id) ?? r.new_id;

  function mapTab() {
    const srcSel = el('select', {'aria-label': 'Источник в Stalker', onchange: e => { st.source = Number(e.target.value) || null; st.map = null; paint(); }},
      el('option', {value: ''}, 'Источник в Stalker…'),
      ...[...st.data.sources].sort((a, b) => (b.local - a.local) || a.uri.localeCompare(b.uri)).filter(s => !s.disabled).map(s => el('option', {value: s.id, selected: st.source === s.id}, `${s.local ? '' : '[внешний] '}${s.prefix || '—'} — ${s.uri.replace(/^https?:\/\/(localhost\/xmlt\/)?/, '')} (${s.channels})`)));
    const groups = [...new Set(st.data.packs.map(p => p.group))];
    const packSel = el('select', {'aria-label': 'Набор EPG KIT', onchange: e => { st.pack = Number(e.target.value) || null; const p = st.data.packs.find(x => x.id === st.pack); st.prefix = p?.prefix || ''; st.map = null; paint(); }},
      el('option', {value: ''}, 'Набор EPG KIT…'), ...groups.map(g => el('optgroup', {label: g || 'Без группы'}, ...st.data.packs.filter(p => p.group === g).map(p => el('option', {value: p.id, selected: st.pack === p.id}, `${p.title} (${p.channels})`)))));
    const prefix = el('input', {type: 'text', value: st.prefix, placeholder: 'Новый префикс', 'aria-label': 'Новый префикс', title: 'Префикс нового источника в Stalker: новый ID = префикс + ID канала из набора', onchange: e => { st.prefix = e.target.value.trim(); }});
    const head = el('div', {className: 'es-tools'}, srcSel, el('span', {className: 'es-arrow'}, '→'), packSel, prefix, el('button', {type: 'button', className: 'primary', onclick: buildPlan}, 'Показать соответствие'));
    const hint = el('p', {className: 'muted'}, 'Слева — каналы выбранного источника Stalker с их текущим ID, справа — какой ID получит канал из набора EPG KIT. Если подбор неверный, выберите нужный канал из списка. '
      + 'Перед сохранением в Stalker должен быть добавлен источник с адресом набора и этим префиксом (кнопка «Добавить источник»), иначе у каналов не будет программы.');
    if (!st.map) return el('div', {className: 'stack'}, head, hint);
    const m = st.map, q = st.planQ.trim().toLowerCase();
    const rows = m.rows.filter(r => !q || r.name.toLowerCase().includes(q) || (r.current || '').toLowerCase().includes(q) || newId(r).toLowerCase().includes(q));
    const table = el('table', {className: 'es-table'}, el('thead', {}, el('tr', {}, ...['', '№', 'Канал в Stalker', 'Сейчас', 'Станет (канал набора → ID)', 'Как найден'].map(h => el('th', {}, h)))),
      el('tbody', {}, rows.map(r => {
        const cb = el('input', {type: 'checkbox', checked: !!st.pick.get(r.itv_id), disabled: !newId(r), 'aria-label': 'Выбрать ' + r.name, onchange: e => { st.pick.set(r.itv_id, e.target.checked); drawFoot(); }});
        const sel = el('select', {'aria-label': 'Канал набора для ' + r.name, onchange: e => { const c = m.candidates.find(x => String(x.id) === e.target.value); st.manual.set(r.itv_id, c ? c.new_id : ''); if (c) st.pick.set(r.itv_id, true); paint(); }},
          el('option', {value: ''}, r.new_id ? `${r.kit_name} → ${r.new_id}` : '— не найден, выберите —'),
          ...m.candidates.filter(c => c.new_id !== r.new_id).map(c => el('option', {value: c.id, selected: st.manual.get(r.itv_id) === c.new_id}, `${c.name} → ${c.new_id}`)));
        if (st.manual.get(r.itv_id)) sel.value = (m.candidates.find(c => c.new_id === st.manual.get(r.itv_id)) || {}).id ?? '';
        const how = st.manual.has(r.itv_id) ? 'manual' : r.how;
        return el('tr', {className: r.same ? 'same' : !newId(r) ? 'miss' : ''}, el('td', {}, cb), el('td', {}, String(r.number ?? '')), el('td', {}, r.name),
          el('td', {}, el('code', {}, r.current || '—')), el('td', {}, r.same ? el('span', {className: 'es-badge ok'}, '✓ уже ' + r.new_id) : sel), el('td', {className: 'muted'}, HOW[how] ?? how));
      })));
    const foot = el('div', {className: 'es-foot'});
    function drawFoot() {
      const n = m.rows.filter(r => st.pick.get(r.itv_id) && newId(r)).length;
      foot.replaceChildren(el('span', {}, `Найдено пар: ${m.found} из ${m.total} · выбрано к сохранению: ${n}`),
        el('div', {className: 'bar'}, el('button', {type: 'button', onclick: () => { m.rows.forEach(r => st.pick.set(r.itv_id, !!newId(r) && !r.same)); paint(); }}, 'Выбрать все найденные'),
          el('button', {type: 'button', onclick: () => { st.pick.clear(); paint(); }}, 'Снять выбор'),
          el('button', {type: 'button', className: 'primary', disabled: !st.data.write || !n, title: st.data.write ? '' : 'Сначала включите «Запись в Stalker» вверху страницы',
            onclick: () => save(chosen())}, 'Сохранить в Stalker (' + n + ')')));
    }
    const chosen = () => m.rows.filter(r => st.pick.get(r.itv_id) && newId(r));
    async function save(list) {
      const sample = list.slice(0, 5).map(r => `${r.current} → ${newId(r)}`).join('\n');
      if (!confirm(`Записать в Stalker новые ID ЭПГ у ${list.length} каналов источника ${m.source.prefix}?\n\n${sample}${list.length > 5 ? '\n…' : ''}\n\nСтарые ID сохранятся в «Сталкер → Журнал и откат», изменение можно откатить одной кнопкой.`)) return;
      try { const r = await api(`${base}/${m.source.id}/apply`, 'POST', {confirm: true, items: list.map(x => ({itv_id: x.itv_id, new_id: newId(x)}))}); tell(`Сохранено в Stalker: ${r.changed}. Откат: Сталкер → Журнал и откат`); await buildPlan(); } catch (e) { tell(e.message, true); }
    }
    drawFoot();
    const filter = el('input', {type: 'search', value: st.planQ, placeholder: 'Фильтр по названию или ID', 'aria-label': 'Фильтр', oninput: e => { st.planQ = e.target.value; clearTimeout(filter.t); filter.t = setTimeout(() => { paint(); document.querySelector('.es input[type=search]')?.focus(); }, 300); }});
    return el('div', {className: 'stack'}, head, hint, el('div', {className: 'es-tools'}, filter), el('div', {className: 'es-wrap'}, table), foot);
  }

  function paint() {
    if (!st.data) return;
    root.replaceChildren(header(), tabs(), st.tab === 'sources' ? sources() : mapTab());
  }

  load().catch(e => root.replaceChildren(el('p', {className: 'bad'}, e.message)));
  return {node: root, dispose: () => {}};
}
