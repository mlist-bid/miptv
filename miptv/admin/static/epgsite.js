// «Сайт ЭПГ портала» — в стиле общего EPG-центра: плитки-счётчики, таблица источников (клик по заголовку сортирует),
// клик по источнику сразу открывает его каналы; у каждого канала меняется только ID ЭПГ (префикс + остальная часть).
import {action, api, copy, el, tell} from './common.js';

const base = '/stalker/epgsite';
const num = v => v == null ? '—' : Number(v).toLocaleString('ru-RU');
const when = t => t ? new Date(t.replace(' ', 'T')).toLocaleString('ru-RU', {day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit'}) : '—';
const ago = s => s.age_hours == null || s.state === 'disabled' ? '' : s.age_hours < 48 ? ` · ${Math.max(1, Math.round(s.age_hours))} ч` : ` · ${Math.round(s.age_hours / 24)} дн`;
const STATE = {fresh: ['свежий', 'ok'], aging: ['пора обновить', 'warn'], stale: ['давно не обновлялся', 'bad'], disabled: ['выключен', 'off'], unknown: ['нет даты', 'off']};
const ORDER = {fresh: 0, aging: 1, stale: 2, unknown: 3, disabled: 4};
const HOW = {id: 'по сверке ID', name: 'по названию', loose: 'почти (HD/SD)', translit: 'по транслиту', words: 'по словам', fuzzy: 'похоже, проверьте', '': 'не найден — оставлен как был'};
const COLS = [['n', '№'], ['uri', 'Адрес'], ['prefix', 'Префикс'], ['channels', 'Каналов'], ['updated', 'Обновлён'], ['state', 'Состояние']];
const DAYS = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];

export function epgSiteView() {
  const st = {data: null, sort: 'n', desc: false, filter: 'all', hideSwapped: false, q: '', open: null, list: null, pack: null, plan: null, prefix: '', edit: new Map(), pick: new Set(), cq: '', fmt: 'gz', draft: null, mig: null};
  const root = el('div', {className: 'es stack'});
  let lower;

  async function load(refresh = false) { st.data = await api(base + (refresh ? '?refresh=true' : '')); paint(); }

  const sorted = () => {
    const q = st.q.trim().toLowerCase();
    const rows = st.data.sources.map((s, i) => ({...s, n: i + 1})).filter(s => (st.filter === 'all' || (st.filter === 'local' && s.local) || (st.filter === 'external' && !s.local) || (st.filter === 'on' && !s.disabled) || (st.filter === 'off' && s.disabled) || (st.filter === 'old' && (s.state === 'stale' || s.state === 'aging')))
      && !(st.hideSwapped && s.replaced_by)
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
      c(num(src.filter(s => s.state === 'stale' || s.state === 'aging').length), 'давно не обновлялись', st.filter === 'old', () => { st.filter = 'old'; paint(); }),
      c(num(src.filter(s => s.replaced_by).length), 'заменено на набор из панели', false, () => { st.hideSwapped = !st.hideSwapped; paint(); }));
  }

  function sourcesTable() {
    const rows = sorted();
    const head = el('tr', {}, ...COLS.map(([k, t]) => el('th', {}, el('button', {type: 'button', className: 'es-th' + (st.sort === k ? ' on' : ''), title: 'Сортировать',
      onclick: () => { if (st.sort === k) st.desc = !st.desc; else { st.sort = k; st.desc = false; } paint(); }}, t + (st.sort === k ? (st.desc ? ' ↓' : ' ↑') : '')))));
    return el('div', {className: 'es-wrap'}, el('table', {className: 'es-table'}, el('thead', {}, el('tr', {}, ...head.children, el('th', {}, 'Действия'))), el('tbody', {}, rows.map(s => {
      const [label, kind] = STATE[s.state];
      return el('tr', {className: (st.open === s.id ? 'open' : '') + (s.replaced_by ? ' swapped' : s.kit_slug ? ' kitsrc' : ''), tabindex: '0', onclick: () => openSource(s), onkeydown: e => { if (e.key === 'Enter') openSource(s); }},
        el('td', {className: 'muted'}, String(s.n)), el('td', {}, el('a', {href: '#stalker/epgsite', onclick: e => e.preventDefault()}, s.uri), s.local ? el('small', {className: 'es-tag'}, 'localhost') : null,
          s.replaced_by ? el('div', {className: 'es-swap'}, '✓ Заменён на набор из панели: ', el('code', {}, s.replaced_by)) : null,
          s.kit_slug ? el('small', {className: 'es-tag kit'}, 'набор EPG KIT') : null),
        el('td', {}, el('code', {}, s.prefix || '—')), el('td', {}, num(s.channels)), el('td', {}, when(s.updated)),
        el('td', {}, el('span', {className: 'es-badge ' + kind, title: 'Когда Stalker последний раз загрузил файл'}, label + ago(s)),
          s.schedule?.auto ? el('small', {className: 'muted'}, ' · по расписанию') : null),
        el('td', {}, el('div', {className: 'es-acts'},
          el('button', {type: 'button', title: s.disabled ? 'Включить источник в Stalker' : 'Выключить источник в Stalker (файл и каналы остаются)', className: s.disabled ? 'good' : 'stop', onclick: e => { e.stopPropagation(); toggle(s); }}, s.disabled ? 'Включить' : 'Выключить'),
          el('button', {type: 'button', title: 'Попросить Stalker скачать этот источник прямо сейчас (в течение 2–3 минут)', className: ['aging', 'stale', 'unknown'].includes(s.state) ? 'orange' : 'blue', onclick: e => { e.stopPropagation(); refreshSrc(s); }}, ['aging', 'stale', 'unknown'].includes(s.state) ? 'Обновить принудительно' : 'Обновить сейчас'),
          el('button', {type: 'button', title: 'Как часто просить Stalker обновлять', className: s.schedule?.auto ? 'violet on' : 'violet', onclick: e => { e.stopPropagation(); scheduleDialog(s); }}, s.schedule?.auto ? 'Расписание ✓' : 'Расписание'))));
    }))), rows.length ? null : el('p', {className: 'muted'}, 'Ничего не найдено'));
  }

  async function toggle(s) {
    if (!confirm((s.disabled ? 'Включить' : 'Выключить') + ' источник в Stalker?\n\n' + s.uri + '\n\nПеред изменением снимется копия базы, откат — в журнале.')) return;
    try { await api(`${base}/${s.id}/enabled`, 'PUT', {on: s.disabled}); tell(s.disabled ? 'Источник включён' : 'Источник выключен'); await load(true); } catch (e) { tell(e.message, true); }
  }

  async function refreshSrc(s) {
    try { const r = await api(`${base}/${s.id}/refresh`, 'POST'); tell('Запрошено ' + r.requested + ': Stalker скачает файл в течение 2–3 минут, потом обновите страницу'); } catch (e) { tell(e.message, true); }
  }

  function scheduleDialog(s) {
    const plan = s.schedule || {auto: false, days: [1, 2, 3, 4, 5, 6, 7], hours: [6]};
    const auto = el('input', {type: 'checkbox', checked: plan.auto});
    const days = DAYS.map((d, i) => ({i: i + 1, box: el('input', {type: 'checkbox', checked: plan.days.includes(i + 1)}), d}));
    const hours = el('input', {type: 'text', value: plan.hours.join(', '), placeholder: '6, 18', 'aria-label': 'Часы'});
    const box = el('dialog', {className: 'es-dialog'}, el('h2', {}, 'Расписание: ' + s.uri),
      el('p', {className: 'muted'}, 'В выбранные дни и часы (время Берлина) панель просит Stalker перечитать этот источник — сбрасывает у него метку загрузки, и Stalker скачивает файл заново при ближайшем собственном обновлении. Если источник — набор EPG KIT, то когда набор собирается, задаёт его «Расписание» в разделе EPG KIT.' + (plan.last ? ' Последний запрос: ' + new Date(plan.last * 1000).toLocaleString('ru-RU') + '.' : '')),
      el('label', {}, auto, ' Просить Stalker обновлять по расписанию'),
      el('div', {className: 'bar'}, ...days.map(x => el('label', {}, x.box, ' ' + x.d))),
      el('label', {}, 'Часы (0–23, можно несколько через запятую)', hours),
      el('div', {className: 'bar'}, el('button', {type: 'button', onclick: () => box.close()}, 'Отмена'),
        el('button', {type: 'button', className: 'primary', onclick: async () => {
          try {
            await api(`${base}/${s.id}/schedule`, 'PUT', {auto: auto.checked, days: days.filter(x => x.box.checked).map(x => x.i), hours: hours.value.split(/[ ,;]+/).filter(Boolean).map(Number).filter(n => Number.isInteger(n))});
            tell('Расписание сохранено'); box.close(); await load();
          } catch (e) { tell(e.message, true); }
        }}, 'Сохранить')));
    document.body.append(box); box.addEventListener('close', () => box.remove()); box.showModal();
  }

  async function openSource(s) {
    st.open = s.id; st.list = null; st.plan = null; st.pack = null; st.edit.clear(); st.pick.clear(); st.prefix = s.prefix; st.cq = ''; st.fmt = 'gz'; st.draft = null; st.mig = null;
    paint();
    try { st.list = (await api(`${base}/${s.id}/channels`)).channels; } catch (e) { tell(e.message, true); }
    try { st.draft = (await api(`${base}/${s.id}/draft`)).draft; } catch { /* черновика нет */ }
    if (st.draft) {
      st.prefix = st.draft.prefix || s.prefix; st.fmt = st.draft.fmt || 'gz';
      for (const [id, nid] of Object.entries(st.draft.ids || {})) {
        const p = st.prefix && nid.startsWith(st.prefix) ? st.prefix : '';
        st.edit.set(Number(id), {prefix: p, rest: nid.slice(p.length)});
      }
      if (st.draft.pack) await choosePack(st.draft.pack, true);
      st.pick = new Set(st.list.filter(changed).map(c => c.id));
    }
    drawLower();
    lower?.scrollIntoView({behavior: 'smooth', block: 'start'});
  }

  // что сейчас стоит в строке: {prefix, rest}
  const src = () => st.data.sources.find(x => x.id === st.open);
  const cur = c => { const p = src().prefix; return (c.xmltv_id || '').startsWith(p) ? c.xmltv_id.slice(p.length) : c.xmltv_id; };
  const planRow = c => st.plan?.rows.find(r => r.itv_id === c.id);
  const rest = c => st.edit.get(c.id)?.rest ?? (planRow(c)?.slug || cur(c));
  const prefixOf = c => st.edit.get(c.id)?.prefix ?? st.prefix;
  const newId = c => prefixOf(c) + rest(c);
  const changed = c => newId(c) !== c.xmltv_id;
  const pack = () => st.data.packs.find(p => p.id === st.pack);
  const kitUrl = () => pack() ? `${location.origin}/kit/${pack().slug}.${st.fmt === 'xml' ? 'xml' : 'xml.gz'}` : '';

  async function choosePack(id, keepEdits = false) {
    st.pack = id || null; st.plan = null;
    if (!keepEdits) st.edit.clear();
    if (st.pack) {
      try { st.plan = await api(`${base}/${st.open}/plan?pack=${st.pack}&prefix=${encodeURIComponent(st.prefix)}`); } catch (e) { tell(e.message, true); }
    }
    st.pick = new Set(st.list.filter(changed).map(c => c.id));
    if (!keepEdits) drawLower();
  }

  async function saveDraft(extra = {}) {
    const ids = {};
    st.list.filter(changed).forEach(c => { ids[c.id] = newId(c); });
    const r = await api(`${base}/${st.open}/draft`, 'PUT', {pack: st.pack, prefix: st.prefix, fmt: st.fmt, ids, migrated_at: st.draft?.migrated_at ?? null, ...extra});
    st.draft = r.draft;
    return r.draft;
  }

  // перенос: 1) добавить адрес набора в список источников Stalker (старый localhost остаётся), 2) переписать ID порциями, с процентами
  async function migrate() {
    const s = src(), items = st.list.filter(c => st.pick.has(c.id) && changed(c)).map(c => ({itv_id: c.id, new_id: newId(c)}));
    if (!pack()) { tell('Выберите набор EPG KIT', true); return; }
    if (!items.length) { tell('Нет каналов с изменённым ID', true); return; }
    if (!confirm(`Перенос в Stalker. Старый источник ${s.uri} НЕ удаляется.\n\n1) В список источников Stalker добавится ${kitUrl()} (префикс ${st.prefix}).\n2) У ${items.length} каналов поменяется ID ЭПГ, например ${items[0].new_id}.\n\nВсё пишется в «Журнал и откат» с копией «до». Начать?`)) return;
    const run = st.mig = {step: 'Подготовка', done: 0, total: items.length, error: '', finished: null};
    drawLower();
    try {
      run.step = 'Добавляю адрес набора в список источников Stalker';
      drawLower();
      const added = await api(base + '/source', 'POST', {uri: kitUrl(), prefix: st.prefix});
      run.source = added.existed ? 'уже был в списке' : 'добавлен';
      const size = 100;
      for (let i = 0; i < items.length; i += size) {
        run.step = 'Переписываю ID каналов';
        await api(`${base}/${s.id}/apply`, 'POST', {confirm: true, items: items.slice(i, i + size)});
        run.done = Math.min(items.length, i + size);
        drawLower();
      }
      run.finished = new Date().toLocaleString('ru-RU');
      run.step = 'Готово';
      await saveDraft({migrated_at: new Date().toISOString().slice(0, 19).replace('T', ' ')});
      tell('Перенос завершён: ' + items.length + ' каналов');
      await load(true);
    } catch (e) { run.error = e.message; tell(e.message, true); }
    drawLower();
  }

  function drawLower() {
    const s = src();
    if (!s) { lower.replaceChildren(); return; }
    if (!st.list) { lower.replaceChildren(el('h2', {}, 'Каналы источника ', el('code', {}, s.prefix)), el('p', {className: 'muted'}, 'Загружаю…')); return; }
    const q = st.cq.trim().toLowerCase();
    const list = st.list.filter(c => !q || c.name.toLowerCase().includes(q) || c.xmltv_id.toLowerCase().includes(q) || newId(c).toLowerCase().includes(q));
    const packSel = el('select', {'aria-label': 'Набор EPG KIT', onchange: e => choosePack(Number(e.target.value))},
      el('option', {value: ''}, 'Выберите набор EPG KIT…'),
      ...[...new Set(st.data.packs.map(p => p.group))].map(g => el('optgroup', {label: g || 'Без группы'}, ...st.data.packs.filter(p => p.group === g).map(p => el('option', {value: p.id, selected: st.pack === p.id}, `${p.title} (${p.channels})` + (p.used ? ' — уже используется' : ''))))));
    const fmt = el('select', {'aria-label': 'Формат файла', onchange: e => { st.fmt = e.target.value; drawLower(); }},
      el('option', {value: 'gz', selected: st.fmt !== 'xml'}, 'GZ (.xml.gz, меньше трафика)'), el('option', {value: 'xml', selected: st.fmt === 'xml'}, 'XML (.xml)'));
    const prefix = el('input', {type: 'text', value: st.prefix, 'aria-label': 'Префикс для всех каналов', title: 'Префикс у всех каналов источника сразу',
      onchange: e => { st.prefix = e.target.value.trim(); st.edit.forEach(v => delete v.prefix); st.pick = new Set(st.list.filter(changed).map(c => c.id)); drawLower(); }});
    const url = kitUrl();
    const cfg = el('div', {className: 'es-cfg'},
      el('div', {className: 'es-box'}, el('small', {}, 'Откуда сейчас берётся (источник в Stalker)'), el('code', {}, s.uri), el('label', {}, el('small', {}, 'Новый префикс ID'), prefix)),
      el('div', {className: 'es-box'}, el('small', {}, 'Куда переносим (набор EPG KIT)'), packSel,
        el('label', {}, el('small', {}, 'Какой файл прописать в Stalker'), fmt),
        el('div', {className: 'es-url'}, el('small', {}, 'Будущий адрес в Stalker'), url ? el('code', {}, url) : el('span', {className: 'muted'}, 'выберите набор'),
          url ? action('Копировать', () => copy(url)) : null)));
    const dl = el('datalist', {id: 'es-kit'}, ...(st.plan?.candidates || []).map(c => el('option', {value: c.slug}, c.name)));
    const filter = el('input', {type: 'search', value: st.cq, placeholder: 'Фильтр по названию или ID', 'aria-label': 'Фильтр', oninput: e => { st.cq = e.target.value; clearTimeout(filter.t); filter.t = setTimeout(() => { drawLower(); lower.querySelector('input[type=search]')?.focus(); }, 250); }});
    const rows = list.map(c => {
      const row = planRow(c);
      const cb = el('input', {type: 'checkbox', checked: st.pick.has(c.id), 'aria-label': 'Отметить ' + c.name, onchange: e => { e.target.checked ? st.pick.add(c.id) : st.pick.delete(c.id); foot(); }});
      const pi = el('input', {type: 'text', value: prefixOf(c), className: 'es-in es-pre', 'aria-label': 'Префикс', onchange: e => { const v = st.edit.get(c.id) || {}; v.prefix = e.target.value.trim(); st.edit.set(c.id, v); st.pick.add(c.id); drawLower(); }});
      const ri = el('input', {type: 'text', value: rest(c), list: 'es-kit', className: 'es-in', 'aria-label': 'ID канала', title: 'Впишите ID или выберите из набора (подсказка по названию)', onchange: e => { const v = st.edit.get(c.id) || {}; v.rest = e.target.value.trim(); st.edit.set(c.id, v); st.pick.add(c.id); drawLower(); }});
      const how = st.edit.has(c.id) && !(row && row.slug === st.edit.get(c.id).rest) ? 'вручную' : HOW[row?.how ?? ''];
      return el('tr', {className: changed(c) ? 'diff' : st.plan && !row?.slug ? 'miss' : ''}, el('td', {}, cb), el('td', {}, String(c.number ?? '')), el('td', {}, c.name), el('td', {}, el('code', {}, c.xmltv_id)), el('td', {}, pi), el('td', {}, ri),
        el('td', {}, el('code', {className: changed(c) ? 'new' : ''}, newId(c))), st.plan ? el('td', {className: 'muted'}, how) : null);
    });
    const table = el('table', {className: 'es-table'}, el('thead', {}, el('tr', {}, ...['', '№', 'Канал в Stalker (название не меняется)', 'ID ЭПГ сейчас', 'Префикс', 'Остальная часть ID', 'ID ЭПГ станет', st.plan ? 'Как найден' : null].filter(h => h != null).map(h => el('th', {}, h)))), el('tbody', {}, rows));
    const footer = el('div', {className: 'es-foot'});
    function foot() {
      const n = st.list.filter(c => st.pick.has(c.id) && changed(c)).length;
      footer.replaceChildren(el('span', {}, `Каналов: ${st.list.length} · изменится ID у: ${st.list.filter(changed).length} · отмечено: ${n}` + (st.plan ? ` · найдено в наборе: ${st.plan.found} из ${st.plan.total}` : '')),
        el('div', {className: 'bar'}, el('button', {type: 'button', onclick: () => { st.pick = new Set(st.list.filter(changed).map(c => c.id)); drawLower(); }}, 'Отметить все изменённые'),
          el('button', {type: 'button', onclick: () => { st.pick.clear(); drawLower(); }}, 'Снять отметки'),
          el('button', {type: 'button', onclick: async () => { try { const d = await saveDraft(); tell('Сохранено в панели: ' + d.saved_at); drawLower(); } catch (e) { tell(e.message, true); } }}, 'Сохранить'),
          el('button', {type: 'button', className: 'primary', disabled: !st.data.write || !n || !st.pack || !!st.mig && !st.mig.finished && !st.mig.error, title: st.data.write ? '' : 'Запись в Stalker выключена — сейчас только подготовка и «Сохранить»', onclick: migrate}, st.data.write ? `Перенести в Stalker (${n})` : 'Перенос выключен')));
    }
    foot();
    const m = st.mig;
    const mig = m ? el('div', {className: 'es-mig'}, el('strong', {}, m.error ? 'Остановлено: ' + m.error : m.step + (m.finished ? ' · ' + m.finished : '')),
      el('progress', {max: m.total, value: m.done}), el('span', {}, `${Math.round(m.done / m.total * 100)}% · ID переписано: ${m.done} из ${m.total}` + (m.source ? ` · адрес набора в Stalker: ${m.source}` : ''))) : null;
    const saved = st.draft ? el('p', {className: 'muted'}, `Сохранено в панели: ${st.draft.saved_at}` + (st.draft.migrated_at ? ` · перенесено в Stalker: ${st.draft.migrated_at}` : ' · в Stalker ещё не переносили')) : el('p', {className: 'muted'}, 'Черновик ещё не сохранялся.');
    const usedPack = st.data.packs.find(p => p.id === st.pack && p.used);
    lower.replaceChildren(...[el('h2', {}, 'Каналы источника ', el('code', {}, s.prefix), ' · ', num(st.list.length)), cfg, usedPack ? el('p', {className: 'es-used'}, '✓ Набор «' + usedPack.title + '» уже используется в Stalker как источник EPG') : null, saved, mig,
      el('p', {className: 'muted'}, 'Меняется только ID ЭПГ, названия каналов не трогаем. Префикс можно сменить сразу у всех (поле слева) или у одного канала; остальную часть ID впишите или выберите из набора. Незнакомый канал можно поправить вручную. «Сохранить» запоминает выбор в панели, в Stalker ничего не пишет.'),
      el('div', {className: 'es-tools'}, filter), dl,
      st.list.length ? el('div', {className: 'es-wrap tall'}, table) : el('p', {className: 'muted'}, 'К этому префиксу не привязано ни одного канала.'), footer].filter(Boolean));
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

  // единый файл «EPG сталкер портала отдельно»: все каналы, что уходят в Stalker, в одном xml.gz (его же берёт EPG-центр)
  function allCard() {
    const box = el('div', {className: 'es-all'});
    const fmt = t => t ? new Date(t * 1000).toLocaleString('ru-RU', {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}) : '—';
    const show = d => {
      const line = d.error ? el('span', {className: 'bad'}, '⚠ ' + d.error)
        : d.running ? el('span', {className: 'muted'}, '⏳ Собирается…')
          : !d.exists ? el('span', {className: 'muted'}, 'Файл ещё не собран — нажмите «Собрать сейчас».')
            : el('span', {}, `Собран ${fmt(d.built_at)} · каналов ${num(d.channels)} · передач ${num(d.programmes)} · ${(d.size / 1048576).toFixed(1)} МБ · адрес: /epgx/file/stalker-all.xml.gz`);
      const rows = d.exists && d.with_programme != null ? `Каналов с программой на портале: ${num(d.with_programme)} из ${num(d.channels)} · окно: ${d.window}` : '';
      box.replaceChildren(el('div', {className: 'es-all-head'}, el('strong', {}, 'EPG сталкер портала отдельно'),
        el('span', {className: 'muted'}, 'всё, что сейчас лежит в Stalker: каналы с ID как в портале (с префиксами) и их программа из базы портала; пересобирается раз в час')),
        line, rows ? el('div', {className: 'muted es-all-src'}, rows) : '',
        el('div', {className: 'bar'},
          el('a', {className: 'button blue', href: '/epgx/view/stalker-all/', target: '_blank', rel: 'noopener'}, 'Открыть в EPG-центре'),
          d.exists ? el('a', {className: 'button', href: '/api/admin/stalker/epgall/file'}, 'Скачать xml.gz') : '',
          d.exists ? el('button', {type: 'button', onclick: () => copy(location.origin + '/epgx/file/stalker-all.xml.gz')}, 'Копировать адрес') : '',
          el('button', {type: 'button', className: 'primary', disabled: !!d.running, onclick: async () => {
            try { show(await api('/stalker/epgall/rebuild', 'POST')); setTimeout(() => api('/stalker/epgall').then(show), 8000); } catch (e) { tell(e.message, true); }
          }}, '⟳ Собрать сейчас')));
    };
    api('/stalker/epgall').then(show).catch(e => box.replaceChildren(el('span', {className: 'muted'}, 'EPG Stalker отдельно: ' + e.message)));
    return box;
  }

  function dupsCard() {
    const box = el('div', {className: 'bar', title: 'Строки программы в базе Stalker, которых уже нет в EPG панели (фильм сдвинулся — на канале одна передача два-три раза)'}, el('span', {className: 'muted'}, 'Дубли программы в Stalker: проверяю…'));
    const show = (d, done) => {
      const bad = d.ok && d.extra > 0;
      box.replaceChildren(el('span', {className: bad ? 'bad' : 'muted'}, !d.ok ? '⚠ ' + (d.why || 'нет данных') : done ? `Удалено лишних строк: ${num(done)} (копия сохранена)` : bad ? `Лишних строк программы в Stalker: ${num(d.extra)}, каналов: ${num(d.channels.length)} (например ${d.channels[0].channel}: ${d.channels[0].sample.join(', ')})` : 'Дублей программы в Stalker нет ✓'),
        bad ? el('button', {type: 'button', className: 'blue', onclick: async () => { try { const r = await api('/stalker/epgdups/clean', 'POST'); show(r, r.deleted); } catch (e) { tell(e.message, true); } }}, 'Убрать дубли') : '',
        el('button', {type: 'button', onclick: async () => { try { show(await api('/stalker/epgdups')); } catch (e) { tell(e.message, true); } }}, 'Проверить снова'));
    };
    api('/stalker/epgdups').then(d => show(d)).catch(e => box.replaceChildren(el('span', {className: 'muted'}, 'Дубли: ' + e.message)));
    return box;
  }

  function paint() {
    if (!st.data) return;
    const d = st.data;
    const q = el('input', {type: 'search', value: st.q, placeholder: 'Поиск по адресу или префиксу', 'aria-label': 'Поиск', oninput: e => { st.q = e.target.value; clearTimeout(q.t); q.t = setTimeout(() => { paint(); root.querySelector('.es-src input[type=search]')?.focus(); }, 250); }});
    const sw = el('button', {type: 'button', className: 'es-switch' + (d.write ? ' on' : ''), role: 'switch', 'aria-checked': String(d.write), onclick: async () => {
      if (!d.write && !confirm('Включить запись в Stalker?\n\nКнопки «Сохранить в Stalker» и «Добавить источник» начнут менять базу портала (только ID ЭПГ каналов и список источников). Всё пишется в журнал с откатом.')) return;
      try { await api(base + '/write', 'PUT', {on: !d.write}); await load(); } catch (e) { tell(e.message, true); }
    }}, el('span', {}, ''), d.write ? 'Запись в Stalker: ВКЛ' : 'Запись в Stalker: выкл');
    const auto = d.auto || {on_build: true, auto_off: true};
    const autoBox = (label, key, hint) => el('label', {className: 'es-auto', title: hint}, el('input', {type: 'checkbox', checked: !!auto[key], onchange: async e => {
      try { await api(base + '/auto', 'PUT', {...auto, [key]: e.target.checked}); await load(); tell('Сохранено'); } catch (err) { tell(err.message, true); e.target.checked = !e.target.checked; }
    }}), ' ' + label);
    const autoBar = el('div', {className: 'bar'},
      autoBox('Сразу обновлять Stalker после сборки набора', 'on_build', 'Когда набор EPG KIT собран заново, панель включает его источник в Stalker (если выключен) и просит Stalker скачать файл. Перед любой записью панель сама делает резервную копию базы портала.'),
      autoBox('Выключать источник в Stalker после обновления', 'auto_off', 'Когда Stalker перечитал источник, панель выключает его в Stalker и ждёт следующего обновления набора.'));
    const keep = lower;
    lower = el('div', {className: 'es-lower'});
    root.replaceChildren(el('div', {className: 'es-hero'}, el('h1', {}, 'Сайт ЭПГ портала'), el('p', {className: 'muted'}, 'Все источники телепрограммы Stalker. Нажмите на заголовок колонки — сортировка, на источник — его каналы; меняется только ID ЭПГ.')),
      chips(), el('div', {className: 'es-src stack'}, el('div', {className: 'es-tools'}, q, action('⟳ Обновить список', async () => { await load(true); tell('Список перечитан из Stalker'); }),
        el('button', {type: 'button', className: 'primary', onclick: addSource}, '+ Добавить источник'), sw), allCard(), autoBar, dupsCard(), sourcesTable()), lower);
    void keep;
    if (st.open) drawLower();
  }

  load().catch(e => root.replaceChildren(el('p', {className: 'bad'}, e.message)));
  return {node: root, dispose: () => {}};
}
