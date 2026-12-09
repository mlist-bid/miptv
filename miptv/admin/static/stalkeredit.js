// Полный редактор портала Stalker: категории каналов и резервные копии базы. Всё, что здесь меняется, — в «Журнал и откат».
import {action, api, bar, card, el, tell} from './common.js';

const base = '/stalker';
const num = v => v == null ? '—' : Number(v).toLocaleString('ru-RU');
const heading = (title, ...actions) => el('div', {className: 'bar spread'}, el('h1', {}, title), bar(actions));
const reload = () => window.dispatchEvent(new HashChangeEvent('hashchange'));

export async function genresView() {
  const genres = await api(base + '/genres');
  const title = el('input', {type: 'text', placeholder: 'Название новой категории', 'aria-label': 'Название категории'});
  const rows = genres.map(g => {
    const name = el('input', {type: 'text', value: g.title, 'aria-label': 'Название', className: 'es-in'});
    const number = el('input', {type: 'number', value: g.number ?? '', 'aria-label': 'Порядок', className: 'es-in es-pre'});
    return el('tr', {}, el('td', {}, String(g.id)), el('td', {}, name), el('td', {}, number), el('td', {}, num(g.channels)),
      el('td', {}, bar(
        action('Сохранить', async () => {
          await api(base + '/genres/' + g.id, 'PUT', {title: name.value.trim(), number: number.value === '' ? null : Number(number.value)});
          tell('Категория сохранена (копия «до» — в журнале)'); reload();
        }, true),
        action('Удалить', async () => {
          if (!confirm('Удалить категорию «' + g.title + '»? Если в ней есть каналы, сначала перенесите их в другую.')) return;
          await api(base + '/genres/' + g.id, 'DELETE'); tell('Категория удалена'); reload();
        }))));
  });
  const node = el('div', {className: 'stack es'}, heading('Категории каналов'),
    el('p', {className: 'muted'}, 'Категории (жанры) каналов портала. Перед любым изменением панель снимает резервную копию базы Stalker, каждое действие — в «Журнал и откат». Каналы в категории переносятся в разделе «Каналы»: отметьте их галочками и выберите «Перенести в категорию».'),
    card(el('div', {className: 'es-tools'}, title, action('+ Добавить категорию', async () => {
      if (!title.value.trim()) throw new Error('Введите название');
      await api(base + '/genres', 'POST', {title: title.value.trim()}); tell('Категория добавлена'); reload();
    }, true))),
    card(el('div', {className: 'es-wrap'}, el('table', {className: 'es-table'}, el('thead', {}, el('tr', {}, ...['ID', 'Название', 'Порядок', 'Каналов', ''].map(h => el('th', {}, h)))), el('tbody', {}, rows)))));
  return {node};
}

export async function backupsBlock() {
  const {backups} = await api(base + '/backups');
  return card(el('div', {className: 'bar spread'}, el('h2', {}, 'Резервные копии базы Stalker'),
    action('Снять копию сейчас', async () => { await api(base + '/backups', 'POST'); tell('Копия снята'); reload(); })),
    el('p', {className: 'muted'}, 'Копия снимается автоматически перед первым изменением (и не чаще раза в 10 минут). Восстановление возвращает изменённые и удалённые строки каналов, ссылок, категорий и источников ЭПГ; чужие новые строки не трогает. Перед восстановлением снимается ещё одна копия. Хранится последних 60.'),
    backups.length ? el('div', {className: 'es-wrap'}, el('table', {className: 'es-table'}, el('thead', {}, el('tr', {}, ...['Когда', 'Размер', ''].map(h => el('th', {}, h)))),
      el('tbody', {}, backups.map(b => el('tr', {}, el('td', {}, b.at), el('td', {}, Math.round(b.size / 1024) + ' КБ'),
        el('td', {}, action('Восстановить', async () => {
          if (!confirm('Восстановить базу Stalker из копии от ' + b.at + '?\n\nИзменённые после неё каналы, ссылки, категории и источники ЭПГ вернутся как были. Перед этим будет снята новая копия.')) return;
          const r = await api(base + '/backups/' + encodeURIComponent(b.name) + '/restore', 'POST');
          tell('Восстановлено строк: ' + Object.entries(r.restored).map(([t, n]) => t + ' ' + n).join(', ')); reload();
        }))))))) : el('p', {className: 'muted'}, 'Копий пока нет — снимутся перед первым изменением.'));
}
