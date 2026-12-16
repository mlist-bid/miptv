// EPG Player: проверка сомнительных совпадений и правка единого списка каналов (ID, названия).
import {action, api, bar, card, el, tell} from './common.js';

const num = v => v == null ? '—' : Number(v).toLocaleString('ru-RU');
const muted = text => el('p', {className: 'muted'}, text);
const when = v => v ? new Date(v * 1000).toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}) : '—';
const SAVED = 'Сохранено. Список пересобирается в фоне (1–3 минуты), страница обновится сама';

export async function playerListView() {
  const holder = el('div', {className: 'stack'});
  let tab = 'doubts', status = await api('/epgx/player');
  let doubts = [], doubtPage = 0, query = '', only = '', page = 1, found = {rows: [], total: 0, pages: 1};
  const DPAGE = 12;

  async function loadDoubts() { doubts = (await api('/epgx/player/doubts')).doubts; }
  async function loadRows() { found = await api(`/epgx/player/channels?q=${encodeURIComponent(query)}&only=${only}&p=${page}`); }

  const tabs = () => el('div', {className: 'ptabs'},
    [['doubts', `Сомнения (${status.stats ? status.stats.doubts : 0})`], ['rows', 'Каналы и правки']].map(([id, title]) =>
      el('button', {type: 'button', className: tab === id ? 'on' : '', onclick: async () => { tab = id; if (id === 'rows') await loadRows(); paint(); }}, title)));

  function doubtCard(d) {
    const choose = async target => {
      await api('/epgx/player/decide', 'POST', {stalker: d.stalker, target});
      doubts = doubts.filter(x => x.stalker !== d.stalker);
      status.stats.doubts = doubts.length;
      tell(SAVED);
      paint();
    };
    return el('div', {className: 'pdoubt'},
      el('div', {className: 'pd-left'}, el('div', {className: 'pd-t'}, 'Stalker: ', el('b', {}, d.name)), el('code', {}, d.stalker), el('div', {className: 'muted'}, 'программа до ' + when(d.last))),
      el('div', {className: 'pd-mid'}, el('div', {className: 'muted'}, 'Это канал из IPTVX:'),
        d.cands.map(c => el('div', {className: 'pd-c'}, el('span', {}, c.name, ' ', el('code', {}, c.id)), action('Это он', () => choose(c.id), false, 'Добавить названия Stalker к этому каналу, программа — из Stalker')))),
      el('div', {className: 'pd-r'}, action('Отдельный канал', () => choose(''), false, 'Не склеивать: добавить как свой канал со своим ID')));
  }

  function rowCard(r) {
    const idInput = el('input', {className: 'pid', value: r.id, size: 26, title: 'EPG ID на выходе'});
    const save = action('Сохранить ID', async () => {
      await api('/epgx/player/edit', 'POST', {key: r.key, new_id: idInput.value.trim()});
      tell(SAVED);
    });
    const names = r.names.map(n => el('span', {className: 'pname'}, n, el('button', {type: 'button', title: 'Убрать это название',
      onclick: async () => { await api('/epgx/player/edit', 'POST', {key: r.key, drop: [n]}); r.names = r.names.filter(x => x !== n); tell(SAVED); paint(); }}, '✕')));
    const icon = r.icon && r.icon.startsWith('http') ? el('img', {className: 'pico', src: r.icon, loading: 'lazy', alt: ''}) : el('span', {className: 'pico'});
    const chips = [r.iptvx ? 'IPTVX' : 'нет в IPTVX', r.stalker.length ? 'Stalker' : 'нет в Stalker', r.panel ? 'кинозал' : null, r.edited ? 'правлен' : null].filter(Boolean)
      .map(t => el('span', {className: 'pchip' + (t.startsWith('нет') ? ' none' : '')}, t));
    return el('tr', {}, el('td', {}, icon), el('td', {}, el('div', {className: 'pnames'}, names)),
      el('td', {}, el('div', {className: 'pidrow'}, idInput, save), el('div', {className: 'muted'}, 'IPTVX: ' + (r.iptvx || '—') + (r.stalker.length ? ' · Stalker: ' + r.stalker.join(', ') : '')), el('div', {}, chips)),
      el('td', {className: 'pt'}, when(r.last)),
      el('td', {}, el('div', {className: 'icons'},
        action('+ название', async () => {
          const name = prompt('Добавить название канала:');
          if (!name || !name.trim()) return;
          await api('/epgx/player/edit', 'POST', {key: r.key, add: [name.trim()]});
          r.names.push(name.trim());
          tell(SAVED);
          paint();
        }),
        r.edited ? action('Сбросить', async () => { await api('/epgx/player/reset', 'POST', {key: r.key}); tell(SAVED); }, false, 'Вернуть ID и названия, как собрались сами') : null)));
  }

  function paint() {
    const body = [];
    if (tab === 'doubts') {
      const pages = Math.max(1, Math.ceil(doubts.length / DPAGE));
      doubtPage = Math.min(doubtPage, pages - 1);
      body.push(muted('Эти каналы Stalker по названию подходят сразу к нескольким каналам IPTVX, поэтому сами не склеены (пока они — отдельные строки). Выберите, к какому относится, или оставьте отдельным каналом.'));
      body.push(doubts.length ? el('div', {className: 'pdoubts'}, doubts.slice(doubtPage * DPAGE, (doubtPage + 1) * DPAGE).map(doubtCard)) : card(el('p', {}, '✓ Сомнений нет.')));
      if (pages > 1) body.push(el('div', {className: 'pager'}, Array.from({length: pages}, (_, i) => el('button', {type: 'button', className: i === doubtPage ? 'on' : '', onclick: () => { doubtPage = i; paint(); }}, String(i + 1)))));
    } else {
      const search = el('input', {className: 'psearch', value: query, placeholder: 'Поиск по любому названию или ID', size: 34});
      const filter = el('select', {}, [['', 'Все'], ['iptvx', 'Есть в IPTVX'], ['both', 'IPTVX и Stalker'], ['stalker', 'Только Stalker'], ['cinema', 'Кинозалы ShowTime'], ['edited', 'Правленные']]
        .map(([v, t]) => el('option', {value: v, selected: only === v}, t)));
      const go = async () => { query = search.value; only = filter.value; page = 1; await loadRows(); paint(); };
      search.addEventListener('keydown', e => { if (e.key === 'Enter') go(); });
      filter.addEventListener('change', go);
      body.push(bar(search, filter, action('Найти', go)));
      body.push(el('div', {className: 'muted'}, `Найдено ${num(found.total)} · страница ${found.page || page} из ${found.pages}`));
      body.push(el('div', {className: 'ptable'}, el('table', {className: 'table'},
        el('thead', {}, el('tr', {}, ['', 'Названия (✕ — убрать)', 'EPG ID и источники', 'Программа до', ''].map(t => el('th', {}, t)))),
        el('tbody', {}, found.rows.map(rowCard)))));
      body.push(el('div', {className: 'pager'},
        action('←', async () => { if (page > 1) { page--; await loadRows(); paint(); } }), el('span', {className: 'muted'}, ' ' + (found.page || page) + ' / ' + found.pages + ' '),
        action('→', async () => { if (page < found.pages) { page++; await loadRows(); paint(); } })));
    }
    holder.replaceChildren(tabs(), ...body);
  }
  await loadDoubts();
  paint();
  const timer = setInterval(async () => {
    try {
      const before = status.updated;
      status = await api('/epgx/player');
      if (status.updated !== before && !status.running) { await loadDoubts(); if (tab === 'rows') await loadRows(); paint(); }
    } catch { /* ignore */ }
  }, 5000);
  return {node: el('div', {className: 'stack'},
    el('div', {className: 'bar spread'}, el('h1', {}, 'EPG Player: каналы и сомнения'), el('a', {className: 'button', href: '#epg/epgx'}, '← К файлам и нарезке')),
    muted('Список собран: ' + when(status.updated) + (status.stats ? ` · каналов ${num(status.stats.total)}` : '')), holder), dispose: () => clearInterval(timer)};
}
