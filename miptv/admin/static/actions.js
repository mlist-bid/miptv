// Журнал → «Действия»: кто из админов что нажал в панели и когда. Мелкий шрифт, до 70 строк, фильтры.
import {action, api, bar, card, displayTime, el} from './common.js';

const PAGES = {epg: 'EPG', 'epg/kit': 'EPG KIT', 'epg/settings': 'Настройки EPG', 'epg/iptvx': 'IPTVX', 'epg/epgone': 'EPG.one', 'epg/epgx': 'EPG Player', 'epg/playerlist': 'EPG Player: каналы и сомнения',
  'epg/stalker': 'EPG для Сталкера', overview: 'Обзор', audit: 'Журнал', catalog: 'Каталог фильмов', series: 'Каналы из сериалов', settings: 'Настройки', server: 'Сервер'};
const where = page => {
  if (!page) return '—';
  const clean = decodeURIComponent(page.split('?')[0]);
  const key = Object.keys(PAGES).sort((a, b) => b.length - a.length).find(k => clean === k || clean.startsWith(k + '/'));
  return key ? PAGES[key] + (clean.length > key.length ? ' → ' + clean.slice(key.length + 1) : '') : clean;
};

export async function actionsView() {
  const state = {admin: '', q: '', failed: false, limit: 70};
  const listing = el('div', {className: 'nov-wrap'});
  const adminSel = el('select', {'aria-label': 'Админ'});
  const search = el('input', {type: 'search', placeholder: 'Поиск: набор, канал, действие…', 'aria-label': 'Поиск по журналу'});
  const failed = el('input', {type: 'checkbox', 'aria-label': 'Только неудачные'});
  async function load() {
    state.admin = adminSel.value; state.q = search.value.trim(); state.failed = failed.checked;
    const qs = new URLSearchParams({limit: state.limit, admin: state.admin, q: state.q, failed: state.failed});
    const data = await api('/actions?' + qs);
    const keep = adminSel.value;
    adminSel.replaceChildren(el('option', {value: ''}, 'Все админы'), ...data.admins.map(a => el('option', {value: a}, a)));
    adminSel.value = keep;
    listing.replaceChildren(data.items.length ? el('table', {className: 'nov-table'},
      el('thead', {}, el('tr', {}, ['Когда', 'Кто', 'Раздел панели', 'Что сделано', 'Результат'].map(t => el('th', {}, t)))),
      el('tbody', {}, data.items.map(r => el('tr', {},
        el('td', {className: 'nov-nw'}, displayTime(r.at)),
        el('td', {}, r.admin, r.ip ? el('div', {className: 'muted'}, r.ip) : null),
        el('td', {}, where(r.page)),
        el('td', {}, el('strong', {}, r.label), r.detail ? el('div', {className: 'muted'}, r.detail) : null),
        el('td', {className: r.status >= 400 ? 'bad' : 'ok'}, r.status >= 400 ? 'ошибка ' + r.status : 'выполнено'))))) : el('p', {className: 'empty'}, 'Действий пока нет'),
      el('p', {className: 'muted'}, 'Показаны последние ' + data.items.length + ' записей; журнал хранится ' + data.keep_days + ' дней. Записывается всё, что что-то меняет или запускает вручную; просмотр страниц не записывается.'));
  }
  adminSel.addEventListener('change', load);
  failed.addEventListener('change', load);
  search.addEventListener('keydown', e => { if (e.key === 'Enter') load(); });
  await load();
  return {node: el('div', {className: 'stack'},
    el('div', {className: 'bar spread'}, el('h1', {}, 'Журнал действий'), bar(action('Обновить', load))),
    card(bar(adminSel, search, el('label', {className: 'nov-nw'}, failed, ' только ошибки'), action('Найти', load)), listing))};
}
