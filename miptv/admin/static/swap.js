// EPG → «Замена EPG в Stalker» (черновик): каналы портала и какой ID из набора EPG KIT им подойдёт.
// Только просмотр и выбор: в Stalker ничего не записывается, пока оператор явно не разрешит.
import {api, bar, card, el} from './common.js';

const muted = text => el('p', {className: 'muted'}, text);
const MATCH = {id: 'по ID', exact: 'по названию', loose: 'почти (HD/SD)', pc: 'по файлу ПК', manual: 'выбрано вручную', other: 'в другой стране'};

export function swapView() {
  const out = el('div', {className: 'stack'});
  const state = {pack: null, q: '', diff: 'all', limit: 300, picked: new Map(), changed: new Map()};
  let data = {packs: [], rows: [], total: 0, candidates: []};

  const packSel = el('select', {'aria-label': 'Набор EPG KIT'});
  const search = el('input', {type: 'search', placeholder: 'Название, ID в Stalker или новый ID', 'aria-label': 'Поиск'});
  const diff = el('select', {'aria-label': 'Фильтр'},
    el('option', {value: 'all'}, 'Все'), el('option', {value: 'diff'}, 'Только где ID отличается'), el('option', {value: 'same'}, 'Уже совпадает'));

  async function load() {
    const query = new URLSearchParams({q: state.q, state: state.diff, limit: String(state.limit)});
    if (state.pack) query.set('pack', state.pack);
    data = await api('/kit/stalker-swap?' + query);
    if (!packSel.options.length) {
      packSel.replaceChildren(el('option', {value: ''}, 'Выберите набор…'), ...data.packs.map(p =>
        el('option', {value: p.id}, (p.group ? p.group + ' · ' : '') + p.title + ' (' + p.channels + ')')));
    }
    paint();
  }

  function key(row) { return row.itv_id + ':' + row.channel_id; }

  function paint() {
    const rows = data.rows;
    const chosen = rows.filter(r => state.picked.has(key(r)));
    const table = el('table', {className: 'swap-table'},
      el('thead', {}, el('tr', {}, ...['', '№', 'Канал в Stalker', 'Сейчас (xmltv_id)', 'Станет', 'Как найден'].map(h => el('th', {}, h)))),
      el('tbody', {}, rows.map(r => {
        const k = key(r);
        const now = state.changed.get(k) ?? r.proposal;
        const cb = el('input', {type: 'checkbox', checked: state.picked.has(k), 'aria-label': 'Выбрать ' + r.name,
          onchange: e => { e.target.checked ? state.picked.set(k, r) : state.picked.delete(k); paintHead(); }});
        const pick = el('select', {'aria-label': 'Новый ID для ' + r.name, onchange: e => { state.changed.set(k, e.target.value); }},
          el('option', {value: r.proposal}, r.proposal + ' — ' + r.channel_name),
          ...data.candidates.filter(c => c.id !== r.proposal).map(c => el('option', {value: c.id, selected: now === c.id}, c.id + ' — ' + c.name)));
        pick.value = now;
        return el('tr', {className: r.same ? 'swap-same' : ''}, el('td', {}, cb), el('td', {}, String(r.number ?? '')),
          el('td', {}, r.name, r.status === 0 ? el('small', {className: 'muted'}, ' · выключен') : null),
          el('td', {}, el('code', {}, r.current || '— нет —')),
          el('td', {}, r.same ? el('span', {className: 'ok'}, '✓ уже ' + r.proposal) : pick),
          el('td', {className: 'muted'}, MATCH[r.match] || r.match));
      })));
    const head = el('div', {className: 'bar spread', id: 'swap-head'});
    function paintHead() {
      const n = state.picked.size;
      head.replaceChildren(el('span', {}, 'Выбрано: ' + n + ' · показано ' + rows.length + ' из ' + data.total + ' · отличаются: ' + (data.different ?? 0)),
        bar(el('button', {type: 'button', onclick: () => { rows.filter(r => !r.same).forEach(r => state.picked.set(key(r), r)); paint(); }}, 'Выбрать все отличающиеся'),
          el('button', {type: 'button', onclick: () => { state.picked.clear(); paint(); }}, 'Снять выбор'),
          el('button', {type: 'button', disabled: true, title: 'Запись в Stalker включится после вашего разрешения. Сейчас это черновик.'}, 'Применить в Stalker (выключено)')));
    }
    paintHead();
    out.replaceChildren(card(head, rows.length ? el('div', {className: 'table-wrap'}, table) : muted(state.pack
      ? 'Нет каналов. Откройте EPG → EPG KIT → набор → «Проверить ID в Stalker», потом вернитесь сюда.' : 'Выберите набор EPG KIT — покажу, какие каналы портала ему соответствуют.'),
      data.total > rows.length ? bar(el('button', {type: 'button', onclick: async () => { state.limit += 300; await load(); }}, 'Показать ещё')) : null));
  }

  packSel.addEventListener('change', async () => { state.pack = packSel.value || null; state.picked.clear(); state.changed.clear(); await load(); });
  diff.addEventListener('change', async () => { state.diff = diff.value; await load(); });
  let timer = 0;
  search.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(async () => { state.q = search.value; await load(); }, 350); });

  load().catch(error => out.replaceChildren(card(el('p', {className: 'bad'}, error.message))));
  return {node: el('div', {className: 'stack'}, el('h1', {}, 'Замена EPG в Stalker (черновик)'),
    muted('Слева — каналы портала Stalker и их текущий ID ЭПГ (xmltv_id), справа — какой ID из выбранного набора EPG KIT им подойдёт. Если подбор неверный, выберите нужный из списка. '
      + 'Данные берутся из последней сверки («Проверить ID в Stalker»). Сейчас это только просмотр: в Stalker ничего не меняется, кнопка записи выключена до вашего разрешения.'),
    card(bar(packSel, search, diff)), out), dispose: () => clearTimeout(timer)};
}
