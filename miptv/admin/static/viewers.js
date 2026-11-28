import {action, api, bar, card, copy, el, field, form, grid, submit, table, tell} from './common.js';
import {dialog} from './playlists.js';

const when = value => value ? new Date(value * 1000).toLocaleString('ru-RU', {day: 'numeric', month: 'short', hour: '2-digit', hour12: false, minute: '2-digit'}) : 'ещё не заходил';

// Плейлист запущенных каналов и зрители: у каждого свой токен, его можно выключить, не трогая остальных.
export async function viewersCard() {
  const settings = await api('/settings');
  const base = (settings.PUBLIC_URL || location.origin).replace(/\/$/, '');
  const list = el('div', {className: 'stack'});
  const stats = el('p', {className: 'viewer-stats'});
  let query = '', timer, shown = 20;
  const search = el('input', {type: 'search', placeholder: 'Найти зрителя по имени', style: 'min-width:16rem'});
  search.addEventListener('input', () => { query = search.value.trim().toLowerCase(); shown = 20; paint(); });
  let data = {items: [], stats: {}};

  function paint() {
    const {stats: count} = data;
    stats.replaceChildren(
      el('span', {className: 'chip'}, 'Всего зрителей: ' + (count.total ?? 0)),
      el('span', {className: 'chip ok'}, el('span', {className: 'dot on'}), 'Смотрят сейчас: ' + (count.watching ?? 0)),
      el('span', {className: 'chip'}, 'Не смотрят (токен включён): ' + (count.idle ?? 0)));
    const rows = data.items.filter(row => !query || row.name.toLowerCase().includes(query))
      .sort((a, b) => Number(b.watching) - Number(a.watching) || a.name.localeCompare(b.name, 'ru'));
    const limitBox = row => {
      const input = el('input', {type: 'number', min: 1, max: 100, value: row.max_connections, style: 'width:5rem'});
      return el('div', {}, el('div', {className: 'muted'}, 'сейчас ' + row.connections + ' из'), el('div', {className: 'bar'}, input,
        action('OK', async () => { await api('/viewers/' + row.id, 'PUT', {max_connections: Math.max(1, Number(input.value) || 1)}); await load(); tell('Число подключений сохранено'); })));
    };
    const expiryBox = row => {
      const input = el('input', {type: 'date', value: row.expires || '', style: 'width:11rem'});
      return el('div', {}, el('div', {className: row.expired ? 'bad' : 'muted'}, row.expires ? (row.expired ? 'истёк ' : 'до ') + row.expires : 'без срока'),
        el('div', {className: 'bar'}, input, action('OK', async () => { await api('/viewers/' + row.id, 'PUT', {expires: input.value || ''}); await load(); tell(input.value ? 'Срок изменён' : 'Срок снят: без ограничения'); })),
        el('div', {className: 'muted'}, 'пусто — без срока'));
    };
    list.replaceChildren(rows.length ? table(['Зритель', 'Сейчас', 'Подключений', 'Действует до', 'Ссылка на плейлист', ''], rows.slice(0, shown).map(row => [
      [el('strong', {}, row.name), row.note ? el('div', {className: 'muted'}, row.note) : null],
      [el('span', {className: 'dot ' + (row.watching ? 'on' : '')}),
        row.watching ? 'смотрит' + (row.last_channel ? ': ' + row.last_channel : '') : 'не смотрит',
        el('div', {className: 'muted'}, 'был: ' + when(row.last_seen) + (row.last_ip ? ' · ' + row.last_ip : ''))],
      limitBox(row),
      expiryBox(row),
      row.active && !row.expired ? action('Копировать ссылку', () => copy(base + row.playlist)) : el('span', {className: 'bad'}, row.expired ? 'срок истёк' : 'выключен'),
      el('div', {className: 'bar'},
        action(row.active ? 'Выключить' : 'Включить', async () => { await api('/viewers/' + row.id, 'PUT', {active: !row.active}); await load(); }),
        action('Новая ссылка', () => dialog('Новая ссылка для «' + row.name + '»', close => [
          el('p', {}, 'Старая ссылка перестанет работать, зрителю нужно отправить новую.'),
          bar(action('Отмена', close), action('Выпустить новую', async () => { await api('/viewers/' + row.id + '/rotate', 'POST'); close(); await load(); tell('Новая ссылка выпущена'); }, true))])),
        action('Удалить', () => dialog('Удалить «' + row.name + '»?', close => [
          el('p', {}, 'Ссылка перестанет работать. Это нельзя отменить.'),
          bar(action('Отмена', close), action('Удалить', async () => { await api('/viewers/' + row.id, 'DELETE'); close(); await load(); }, true))])))])) :
      el('p', {className: 'muted'}, data.items.length ? 'Никого не найдено' : 'Зрителей пока нет. Создайте первого ниже: он получит свою ссылку на плейлист.'));
    if (rows.length > shown) list.append(more, el('span', {className: 'muted'}, ' показано ' + shown + ' из ' + rows.length));
  }
  async function load() { data = await api('/viewers'); paint(); }
  const more = action('Показать ещё 20', () => { shown += 20; paint(); });
  await load();
  timer = setInterval(() => load().catch(() => {}), 10000);

  const create = form(async (values, target) => {
    const name = String(values.get('name') || '').trim();
    if (!name) throw new Error('Укажите имя зрителя');
    const made = await api('/viewers', 'POST', {name, expires: values.get('expires') || null, note: String(values.get('note') || ''),
      max_connections: Math.max(1, Number(values.get('max_connections')) || 1)});
    target.reset();
    await load();
    await copy(base + '/playlist/' + made.token + '.m3u');
    tell('Зритель создан, ссылка на его плейлист скопирована');
  }, grid(field('Имя зрителя (для вас)', 'name', '', {maxlength: 120, required: true}),
    field('Сколько подключений одновременно', 'max_connections', 1, {type: 'number', min: 1, max: 100, required: true}),
    field('Действует до (необязательно)', 'expires', '', {type: 'date'}), field('Заметка', 'note', '', {maxlength: 1000})),
  bar(submit('Создать зрителя и скопировать ссылку')));

  const node = card(el('h2', {}, 'Плейлисты кинозалов'),
    el('p', {className: 'muted'}, 'В плейлист попадают только запущенные каналы, адрес общего EPG уже встроен. Новый канал или остановка канала попадают в плейлист и EPG сами — перекачивать ничего не нужно. ' +
      'Общей ссылки на плейлист нет — так его не смогут найти и запустить посторонние. Чтобы поделиться, создайте зрителя: у него своя ссылка и свой лимит подключений (подключением считается отдельный IP-адрес; лишний адрес получит отказ). Выключите ссылку — он перестанет смотреть, остальные не заметят.'),
    bar(action('Копировать ссылку на общий EPG (все запущенные каналы)', () => copy(base + '/epg.xml.gz'))),
    stats,
    el('details', {className: 'stack'}, el('summary', {}, 'Список зрителей (' + (data.items.length) + ') — нажмите, чтобы раскрыть'), search, list),
    el('details', {className: 'stack'}, el('summary', {}, 'Создать нового зрителя'), create));
  return {node, dispose: () => clearInterval(timer)};
}
