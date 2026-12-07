import {action, api, bar, card, check, copy, displayTime, el, field, form, grid, select, setCsrf, states, submit, table, tell} from './common.js';
import {playoutPlayer} from './player.js';

import {openGroup} from './shell.js';
import {channelForm, channelPage, deviceChoices, dot, loadMacState, macLabel} from './channels.js';
import {tvSettingsView} from './tvsettings.js';
import {filmIntoSeriesBox, franchiseBox, franchisesView, seriesAddBox, seriesView} from './series.js';
import {scheduleControls} from './epgimport.js';
import {orphanFilmsCard, recentFilmsCard} from './newfilms.js';
import {journalView} from './journal.js';
import {newsView} from './changelog.js';
import {viewersCard} from './viewers.js';
import {auditView, dialog, overview, playlistPicker, playlistView} from './playlists.js';
import {stalkerView} from './stalker.js';
import {fleetSection} from './fleet.js';
import {startPulse} from './pulse.js';
import {epgView} from './epg.js';
import {auditTabs, brokenView, collectView, healthView, incidentsView} from './health.js';

const main = document.querySelector('#main');
const keysOfRules = ['min_year', 'max_year', 'min_minutes', 'max_minutes', 'min_rating', 'max_rating'];
let cleanup = () => {};
let generation = 0;

function heading(name, ...extra) { return extra.length ? el('div', {className: 'bar spread'}, el('h1', {}, name), ...extra) : el('h1', {}, name); }

const channelPath = id => '/channels/' + encodeURIComponent(id);
const genreOptions = genres => genres.map(item => [String(item.id), item.name]);
const clock = seconds => { const s = Math.max(0, Number(seconds) || 0); const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60), r = s % 60;
  return (h ? h + ':' + String(m).padStart(2, '0') : String(m)) + ':' + String(r).padStart(2, '0'); };
const statusText = item => [states[item.state], item.current, item.current ? 'осталось ' + clock(item.seconds_left) : null,
  item.next ? 'далее ' + item.next : null, item.error].filter(Boolean).join(' · ');
const controlLabels = {start: 'Старт', stop: 'Стоп', restart: 'Перезапуск'};

async function channelView() {
  const [channels, info, cfgNow] = await Promise.all([api('/channels'), api('/catalog/info'), api('/settings')]);
  const serviceList = JSON.parse(cfgNow.SERVICE_DEVICES || '[]');
  const deviceName = item => macLabel(serviceList, item);
  const deviceLabel = key => { const found = serviceList.find(item => (item.login || item.mac) === key || String(item.mac).toLowerCase() === String(key).toLowerCase()); return found ? deviceName(found) : 'авто (любой свободный)'; };
  const editor = el('div', {className: 'stack'});
  const logs = el('div', {});
  const runningHead = el('h2', {}), stoppedHead = el('h2', {});
  const runningList = el('div', {className: 'channel-list'}), stoppedList = el('div', {className: 'channel-list'});
  const rows = new Map();
  let epg = {built_at: null, all_at: null, channels: {}, error: null};
  const epgTime = value => new Date(value * 1000).toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit'});
  const epgTotal = el('div', {className: 'epg-status'}, 'Общий EPG: …');
  epgTotal.dataset.state = 'wait';
  const paintEpg = () => {
    epgTotal.dataset.state = epg.error ? 'late' : epg.all_at ? 'done' : 'wait';
    epgTotal.textContent = epg.error ? '✗ Общий EPG: ошибка пересборки — ' + epg.error
      : epg.all_at ? '✓ EPG в панели обновлён ' + epgTime(epg.all_at) : 'Общий EPG: ещё не собран';
    rows.forEach(row => paintEpgRow(row));
  };
  function paintEpgRow(row) {
    const stamp = epg.channels[row.item.id];
    row.epg.dataset.state = epg.error ? 'late' : stamp ? 'done' : 'wait';
    row.epg.textContent = stamp ? '✓ EPG канала обновлён ' + epgTime(stamp) : 'EPG канала: ещё не собран';
  }
  const rebuildEpg = async () => {
    epgTotal.dataset.state = 'wait';
    epgTotal.textContent = 'Пересобираю EPG…';
    try {
      epg = await api('/epg/rebuild', 'POST');
      tell('EPG пересобран: общий и всех каналов (файлы собираются вместе)');
    } catch (error) { tell(error.message, true); }
    paintEpg();
  };
  const isOn = state => ['playing', 'starting'].includes(state);
  const categoryText = item => { const list = item.rules?.categories; return list === undefined ? 'Мировое кино' : list.length ? list.join(', ') : 'все категории'; };
  async function edit(id) {
    const item = rows.get(id).item;
    const choices = deviceChoices(serviceList, [...rows.values()].map(row => row.item), item, await loadMacState());
    editor.replaceChildren(channelForm(item, {info, deviceOptions: choices.options, busyMacs: choices.busy, saved: render, closed: () => editor.replaceChildren()}));
    editor.scrollIntoView({behavior: 'smooth'});
  }
  function heads() {
    runningHead.textContent = 'Запущенные каналы (' + runningList.children.length + ')';
    stoppedHead.textContent = 'Остановленные каналы (' + stoppedList.children.length + ')';
    runningHead.hidden = !runningList.children.length;
  }
  function paintRow(row) {
    const item = row.item;
    row.dot.replaceChildren(dot(item.state));
    const on = isOn(item.state);
    row.now.replaceChildren(...(item.current
      ? [el('span', {className: 'muted'}, (states[item.state] || '') + ': '), el('strong', {}, item.current)]
      : [el('strong', {}, states[item.state] || item.state || '—')]));
    row.status.textContent = [item.current ? 'осталось ' + clock(item.seconds_left) : null, item.next ? 'далее: ' + item.next : null, item.error]
      .filter(Boolean).join(' · ');
    const wanted = item.rules?.server === 'stalker' ? 'stalker' : 'operator';
    const fallback = on && wanted === 'stalker' && item.current && item.server !== 'stalker';
    const names = {operator: 'Оператор', stalker: 'Сталкер'};
    row.badge.dataset.state = !on ? 'off' : fallback ? 'warn' : 'on';
    row.badge.querySelector('span').textContent = fallback ? 'Сталкер → Оператор' : names[wanted];
    row.badge.title = !on ? 'Канал остановлен · сервер эфира: ' + names[wanted]
      : fallback ? 'Назначен на «Сталкер», но там не запустился (' + (item.server_note || 'нет связи') + '). Сейчас идёт с «Оператора», повтор при смене фильма.'
      : 'Эфир идёт с сервера «' + names[wanted] + '»';
    row.server.hidden = !fallback;
    row.server.textContent = fallback ? 'На «Сталкере» не запустился: ' + (item.server_note || 'нет связи') + '. Идёт с «Оператора», повтор при смене фильма.' : '';
    row.mac.textContent = item.device_mac ? 'MAC: ' + deviceLabel(item.device_mac) + (item.rules?.device ? ' · закреплён' : '')
      : 'MAC: ' + deviceLabel(item.rules?.device || '');
    const target = on ? runningList : stoppedList;
    if (row.node.parentElement !== target) { target.append(row.node); heads(); }
  }
  function makeRow(item) {
    const row = {item, dot: el('span'), now: el('div', {className: 'channel-now'}), status: el('div', {className: 'channel-meta'}),
      mac: el('div', {className: 'channel-mac'}), server: el('div', {className: 'channel-warn'}), epg: el('div', {className: 'epg-line epg-status'}),
      badge: el('span', {className: 'server-badge'}, el('i', {className: 'dot'}), el('span'))};
    const control = key => action(controlLabels[key], async () => {
      Object.assign(row.item, await api(channelPath(item.id) + '/control/' + key, 'POST'));
      paintRow(row);
    });
    row.node = el('article', {className: 'channel-row'},
      el('div', {className: 'channel-name'}, row.dot, el('div', {},
        el('a', {href: '#channel/' + encodeURIComponent(item.id)}, el('strong', {}, item.name)),
        el('div', {className: 'muted'}, categoryText(item)))),
      el('div', {className: 'channel-state'}, row.now, row.status, row.server, row.mac, row.epg), row.badge,
      el('div', {className: 'bar channel-actions'}, control('start'), control('stop'), control('restart'),
        el('a', {href: '#channel/' + encodeURIComponent(item.id), className: 'button'}, 'Открыть'),
        el('a', {href: '#schedule/' + encodeURIComponent(item.id), className: 'button'}, 'Расписание'),
        action('Пересобрать EPG', rebuildEpg), action('Изменить', () => edit(item.id)), action('Журнал', async () => {
          const records = await api(channelPath(item.id) + '/logs');
          logs.replaceChildren(card(el('h2', {}, 'Журнал · ' + item.name),
            records.length ? table(['Время', 'Событие'], records.map(record => [displayTime(record.at), record.message]))
              : el('p', {}, 'Записей пока нет')));
          logs.scrollIntoView({behavior: 'smooth'});
        })));
    rows.set(item.id, row);
    paintRow(row);
    paintEpgRow(row);
  }
  channels.forEach(makeRow);
  heads();
  const empty = !channels.length ? card(el('p', {}, 'Каналов пока нет. Нажмите «Создать канал» или «Создать каналы по жанрам».')) : null;
  const timer = setInterval(async () => {
    try {
      for (const item of await api('/channels')) {
        const row = rows.get(item.id);
        if (row) { row.item = item; paintRow(row); }
      }
      epg = await api('/epg/info');
      paintEpg();
    } catch (error) { tell(error.message, true); }
  }, 5000);
  const everyone = key => action(controlLabels[key] + ' все', async () => {
    const result = await api('/channels/control-all/' + key, 'POST');
    tell('Команда принята каналов: ' + result.changed);
    await render();
  });
  const categoryChoice = el('select', {}, ...[...new Set(['Мировое кино', ...info.categories.map(item => item.name)])].map(name => {
    const found = info.categories.find(item => item.name === name);
    return el('option', {value: name}, name + (found ? ' · ' + found.films : ' · не сканировалась'));
  }));
  const preset = (title, path) => action(title, async () => {
    const result = await api(path, 'POST', {category: categoryChoice.value});
    tell('Создано каналов: ' + result.created);
    await render();
  });
  api('/epg/info').then(value => { epg = value; paintEpg(); }).catch(() => {});
  const serversBox = card(el('h2', {}, 'Серверы эфира'), el('p', {className: 'muted'}, 'Загружаю…'));
  const paintServers = async () => {
    try {
      const data = await api('/servers');
      const line = (key, s) => [s.title, s.percent != null ? s.percent + '%' : '—', s.cores ? String(s.cores) : '—',
        (s.load || []).map(v => Number(v).toFixed(1)).join(' / ') || '—',
        String(s.channels) + (s.assigned !== s.channels ? ' (назначено ' + s.assigned + ')' : ''),
        s.ours_cpu != null ? (s.ours_cpu / 100).toFixed(1) + ' ядра' + (s.per_channel ? ' · ≈' + s.per_channel + '% ядра на канал' : '') : '—',
        key === 'stalker' ? (!s.ready ? 'не подключён' : !s.online ? 'нет связи' : 'подключён · можно до ' + s.limit_cores + ' ядер') : 'этот сервер'];
      serversBox.replaceChildren(...[el('h2', {}, 'Серверы эфира'),
        el('p', {className: 'muted'}, 'Тяжёлая часть эфира каждого канала (чтение фильма и звук) идёт на своём сервере. На «Сталкере» наши каналы работают в отдельном срезе с потолком ядер и низким приоритетом — портал всегда получает своё. Ссылки на потоки не меняются. «Каналов сейчас» — где каналы идут на самом деле.'),
        table(['Сервер', 'Загрузка процессора', 'Ядер', 'Нагрузка 1/5/15 мин', 'Каналов сейчас', 'Наши каналы берут', 'Состояние'],
          [line('operator', data.operator), line('stalker', data.stalker)]),
        data.tips.length ? el('ul', {className: 'stack'}, data.tips.map(tip => el('li', {}, tip))) : null,
        data.stalker.failing.length ? el('p', {className: 'bad'}, 'Не идут на «Сталкере»: ' + data.stalker.failing.map(f => (rows.get(f.id)?.item.name || f.id)).join(', ')) : null,
        el('p', {className: 'muted'}, 'Перенос — сразу: текущий фильм продолжается с того же места на новом сервере, пауза 1–3 секунды, как на стыке фильмов. Обновляется само раз в 15 секунд.'),
        bar(action('Перенести каналы…', () => moveDialog(data), true))].filter(Boolean));
    } catch (error) { serversBox.replaceChildren(el('h2', {}, 'Серверы эфира'), el('p', {className: 'bad'}, error.message)); }
  };
  const moveDialog = data => dialog('Перенести каналы на другой сервер', close => {
    const list = [...rows.values()].map(row => row.item);
    return [el('p', {className: 'muted'}, 'Отметьте каналы и выберите сервер. Идущие каналы не останавливаются: текущий фильм продолжится с того же места уже на новом сервере.'),
      form(async values => {
        const ids = values.getAll('ids');
        if (!ids.length) throw new Error('Отметьте хотя бы один канал');
        const result = await api('/channels/servers/move', 'POST', {ids, server: values.get('server')});
        close(); tell('Перенесено: ' + result.moved.length + ', переключились сразу: ' + result.switched_now.length);
        await paintServers(); await render();
      }, select('Куда', 'server', [['stalker', 'Сталкер' + (data.stalker.ready ? '' : ' (не подключён)')], ['operator', 'Оператор']], 'stalker'),
      el('div', {className: 'list-box stack'}, list.map(item => el('label', {}, el('input', {type: 'checkbox', name: 'ids', value: item.id}),
        item.name + ' · сейчас: ' + (item.rules?.server === 'stalker' ? 'Сталкер' : 'Оператор') + (isOn(item.state) ? ' · в эфире' : '')))),
      bar(action('Отмена', close), submit('Перенести')))];
  });
  paintServers();
  const serverTimer = setInterval(paintServers, 15000);
  return {node: el('div', {className: 'stack'}, heading('ТВ-кинозалы', epgTotal, action('Пересобрать весь EPG', rebuildEpg)), serversBox,
    card(el('p', {className: 'muted'}, 'ТВ-канал — круглосуточный эфир из фильмов каталога. Порядок: 1) «Каталог фильмов» → «Сканировать» (один раз; позже «Только новые»); 2) здесь выберите категорию портала и создайте каналы: по жанрам, смешанные («лучшее», десятилетия, новинки) или один канал на всю категорию; можно и «Создать канал» вручную — с нужными категориями, жанрами, годами, рейтингом; 3) «Старт». Каждый канал берёт фильмы только из отмеченных в нём категорий, поэтому «Украинское кино» не смешивается с «Мировым». EPG собирается сам: один файл на все запущенные каналы и по файлу на канал.'),
      bar(el('a', {href: '#tvsettings', className: 'button'}, 'Журнал за сутки'), action('Создать канал', async () => { const macState = await loadMacState(); editor.replaceChildren(channelForm({}, {info, deviceOptions: deviceChoices(serviceList, [...rows.values()].map(row => row.item), {}, macState).options, saved: render, closed: () => editor.replaceChildren()})); editor.scrollIntoView({behavior: 'smooth'}); }, true),
        everyone('start'), everyone('stop'), everyone('restart')),
      el('div', {className: 'bar'}, el('label', {}, 'Автосоздание для категории: ', categoryChoice),
        preset('Каналы по жанрам', '/channels/preset-genres'), preset('Смешанные каналы', '/channels/preset-mixes'),
        preset('Один канал на всю категорию', '/channels/preset-category'))),
    editor, empty, runningHead, runningList, stoppedHead, stoppedList, logs),
    dispose: () => { clearInterval(timer); clearInterval(serverTimer); }};
}

function catalogBrowser(genres, onSelect) {
  const content = el('div', {className: 'stack'});
  let offset = 0, filters = {}, queryGeneration = 0;
  const limit = 25;
  async function load() {
    const marker = ++queryGeneration;
    const query = new URLSearchParams({...filters, offset, limit});
    const result = await api('/catalog?' + query);
    if (marker !== queryGeneration) return;
    const cells = result.map(item => [
      el('div', {}, item.title, item.original_title ? el('div', {className: 'muted'}, item.original_title) : null),
      String(item.year ?? '—'), item.genres || '—', item.rating_imdb || item.rating_kp ? String(item.rating_imdb || item.rating_kp) : '—',
      item.minutes ? String(Math.round(item.minutes)) : '—',
      item.missing ? 'Пропал' : (item.suitable === 0 ? 'Несовместим' : item.suitable === 1 ? 'Проверен' : 'Не проверен'),
      ...(onSelect && !item.missing && item.suitable !== 0 ? [onSelect(item)] : []),
    ]);
    const previous = action('Назад', async () => { offset -= limit; await load(); });
    previous.disabled = offset === 0;
    const next = action('Дальше', async () => { offset += limit; await load(); });
    next.disabled = result.length < limit;
    content.replaceChildren(result.length ? table(['Фильм', 'Год', 'Жанры', 'Рейтинг', 'Мин', 'Статус', ...(onSelect ? ['Очередь'] : [])], cells)
      : el('p', {className: 'muted'}, 'Фильмов по этим условиям нет'),
    bar(previous, el('span', {}, 'Страница ' + (offset / limit + 1)), next));
  }
  const filter = form(async data => {
    filters = Object.fromEntries([...data.entries()].filter(([, value]) => value !== ''));
    offset = 0;
    await load();
  }, field('Поиск по названию', 'q', '', {type: 'search', maxlength: 200}),
  grid(select('Жанр', 'genre', [['', 'Все жанры'], ...genreOptions(genres)], ''),
    field('Год', 'year', '', {type: 'number', min: 1880, max: 2200}),
    field('От, мин', 'min_minutes', '', {type: 'number', min: 1}),
    field('До, мин', 'max_minutes', '', {type: 'number', min: 1}),
    field('Рейтинг от (IMDb)', 'min_rating', '', {type: 'number', min: 0, max: 10, step: '0.1'}),
    field('Рейтинг до', 'max_rating', '', {type: 'number', min: 0, max: 10, step: '0.1'})),
  !onSelect ? el('label', {}, el('input', {type: 'checkbox', name: 'include_missing', value: 'true'}), 'Включая пропавшие') : null,
  bar(submit('Найти')));
  return {node: el('div', {className: 'stack'}, filter, content), load,
    show: async extra => { filters = {...extra}; offset = 0; await load(); filter.scrollIntoView({behavior: 'smooth'}); }};
}

async function catalogView() {
  const info = await api('/catalog/info');
  const catalog = catalogBrowser(info.genres);
  const progress = el('p', {role: 'status'});
  const chip = el('p', {role: 'status', className: 'scan-chip'});
  const stats = el('p', {className: 'muted'});
  const live = el('div', {className: 'stack'});
  const summary = el('div', {className: 'stack'});
  const labels = {idle: 'Нет задачи', running: 'Выполняется', done: 'Завершено', cancelled: 'Остановлено', error: 'Ошибка'};
  const byCount = dict => Object.entries(dict || {}).sort((a, b) => b[1] - a[1]);
  let last;
  function update(info) {
    const scan = info.scan;
    stats.textContent = 'В базе фильмов: ' + info.stats.total + ' · пропало: ' + info.stats.missing +
      ' · проверено и пригодно: ' + info.stats.suitable + ' · несовместимо: ' + info.stats.unsuitable;
    progress.textContent = labels[scan.status] + ' · просмотрено ' + scan.visited + ', новых для базы ' + scan.found +
      ', страниц ' + scan.pages + (scan.rated ? ', с рейтингом ' + scan.rated : '') + (scan.message ? ' · ' + scan.message : '');
    if (scan.status === 'running' && scan.genres && Object.keys(scan.genres).length) {
      live.replaceChildren(el('h3', {}, 'Найдено по жанрам (идёт сканирование, в базу запишется в конце)'),
        table(['Жанр', 'Фильмов'], byCount(scan.genres).map(([name, count]) => [name, String(count)])));
    } else live.replaceChildren();
    const kinds = {running: ['run', 'Сканирование идёт'], done: ['done', 'Сканирование завершено'], error: ['err', 'Сканирование: ошибка'], cancelled: ['warn', 'Сканирование остановлено'], idle: ['', 'Сканирование не запущено']};
    const [kind, text] = kinds[scan.status] || ['', labels[scan.status]];
    chip.replaceChildren(el('span', {className: 'dot ' + kind}), text);
    last = scan.status;
  }
  async function refreshSummary() {
    const data = await api('/catalog/stats');
    if (!data.totals.films) { summary.replaceChildren(el('p', {className: 'muted'}, 'База каталога пуста. Нажмите «Только новые», чтобы сканировать портал.')); return; }
    const rows = data.genres.map(genre => {
      const box = el('details', {}, el('summary', {}, genre.name + ' — ' + genre.films + ' фильмов' +
        (genre.first_year ? ' (' + genre.first_year + '–' + genre.last_year + ')' : '')));
      let loaded = false;
      box.addEventListener('toggle', async () => {
        if (!box.open || loaded) return;
        loaded = true;
        const years = await api('/catalog/genre/' + genre.id + '/years');
        box.append(el('p', {className: 'muted'}, years.map(row => row.year + ': ' + row.films).join(' · ')),
          bar(action('Показать фильмы жанра', () => catalog.show({genre: genre.id}))));
      });
      return box;
    });
    summary.replaceChildren(
      el('p', {className: 'muted'}, 'Жанров: ' + data.genres.length + ' · лет: ' + data.years.length + ' · с рейтингом IMDb: ' +
        data.totals.imdb + ' · с рейтингом Кинопоиска: ' + data.totals.kp + ' · в HD: ' + data.totals.hd),
      el('details', {open: true}, el('summary', {}, 'Жанры (нажмите, чтобы развернуть годы)'), ...rows),
      el('details', {}, el('summary', {}, 'Фильмы по годам'),
        el('p', {className: 'muted'}, data.years.map(row => row.year + ': ' + row.films).join(' · '))));
  }
  update(info);
  await Promise.all([catalog.load(), refreshSummary()]);
  const timer = setInterval(async () => {
    try {
      const info = await api('/catalog/info');
      const refreshed = last !== info.scan.status && info.scan.status === 'done';
      update(info);
      if (refreshed) await Promise.all([catalog.load(), refreshSummary()]);
    } catch (error) { tell(error.message, true); }
  }, 3000);
  // Автоматическое пересканирование портала: чтобы новые фильмы оператора сами попадали в базу
  const autoBox = el('div', {className: 'stack'});
  const paintAuto = async () => {
    const auto = await api('/catalog/scan-schedule');
    const enabled = el('input', {type: 'checkbox', checked: auto.enabled});
    const mode = el('select', {}, el('option', {value: 'new'}, 'Только новые'), el('option', {value: 'full'}, 'Всё заново (долго и тяжело для портала)'));
    mode.value = auto.mode;
    const schedule = scheduleControls(auto.days, auto.hour);
    autoBox.replaceChildren(el('details', {className: 'filters', open: auto.enabled},
      el('summary', {}, 'Автоматическое пересканирование портала' + (auto.enabled ? ' · включено' : ' · выключено')),
      el('label', {}, enabled, ` Само пересканировать портал (время сервера: ${auto.timezone})`),
      el('div', {className: 'bar'}, el('span', {}, 'Что делать:'), mode), el('p', {className: 'muted'}, 'Дни недели и час:'), schedule.node,
      el('p', {className: 'muted'}, 'Например, понедельник 05:00 и «Только новые»: каталог сам пополняется свежими фильмами оператора. Если в этот момент уже идёт другая задача каталога, запуск подождёт и повторится через несколько минут.'),
      el('p', {}, auto.last_run ? `Последний автозапуск: ${new Date(auto.last_run * 1000).toLocaleString('ru-RU')} — ${auto.last_result}` : 'Автозапусков ещё не было.'),
      bar(action('Сохранить расписание', async () => {
        const chosen = schedule.read();
        if (enabled.checked && !chosen.days) throw new Error('Выберите хотя бы один день');
        await api('/catalog/scan-schedule', 'PUT', {enabled: enabled.checked, days: chosen.days || '1', hour: chosen.hour, mode: mode.value});
        tell('Расписание пересканирования сохранено');
        await paintAuto();
      }, true))));
  };
  await paintAuto();
  const actions = [['new', 'Только новые'], ['full', 'Всё заново'], ['probe', 'Проверить пригодность'], ['stop', 'Остановить']];
  return {node: el('div', {className: 'stack'}, heading('Каталог фильмов'), card(stats,
    bar(...actions.map(([key, title]) => action(title, async () => {
      await api('/catalog/scan/' + key, 'POST');
      update(await api('/catalog/info'));
    }, key === 'new'))), progress, live), card(autoBox), recentFilmsCard(), orphanFilmsCard(), card(summary), card(catalog.node)), dispose: () => clearInterval(timer)};
}

const isSeries = item => !!item?.rules?.sequential && !item.rules.franchise && (item.rules.categories || []).length > 0 &&
  item.rules.categories.every(name => name.startsWith('Сериал: '));

// Канал «по правилам» можно перевести на свой список фильмов (как франшизы): искать по названию, добавлять, расставлять порядок.
function manualCard(channel) {
  const keep = el('input', {type: 'checkbox', checked: true});
  return card(el('h2', {}, 'Свой список фильмов вместо правил'),
    el('p', {className: 'muted'}, 'Сейчас канал сам выбирает фильмы по правилам (жанры, категории, годы). Если нужны только ваши фильмы — переведите его на свой список: ' +
      'появится поиск по названию, добавление, порядок и закрепление, как у кинофраншиз. Фильмы идут по порядку и по кругу. Это можно сделать в любой момент.'),
    el('label', {}, keep, ' Оставить в списке фильмы, которые канал берёт по правилам сейчас (потом их можно убрать или переставить)'),
    bar(action('Перевести на свой список', async () => {
      const done = await api('/channels/' + encodeURIComponent(channel.id) + '/manual', 'POST', {keep: keep.checked});
      tell(`Готово: в списке канала ${done.kept} фильмов. Страница обновится.`);
      setTimeout(() => location.reload(), 800);
    }, true)));
}

async function scheduleView(id) {
  const path = channelPath(id) + '/schedule';
  const [items, info, channels] = await Promise.all([api(path), api('/catalog/info'), api('/channels')]);
  const thisChannel = channels.find(item => item.id === id);
  const channelName = thisChannel?.name || id;
  const list = el('div', {className: 'queue-table'});
  const counter = el('p', {className: 'muted'});
  const search = el('input', {type: 'search', placeholder: 'Поиск в очереди по названию', style: 'min-width:16rem'});
  let entries = items, shown = 150, dragged;
  const status = el('div', {className: 'epg-status', hidden: true});
  let watching = 0;
  const clockTime = value => new Date(value).toLocaleTimeString('ru-RU');
  // «Сохранено» + ожидание пересборки EPG (сервер делает её через ~3 с после изменения): показываем, когда общий EPG и EPG канала обновлены.
  const confirmSaved = async what => {
    const ticket = ++watching;
    let before = null;
    try { before = (await api('/epg/info')).built_at; } catch (error) { before = null; }
    status.hidden = false;
    status.dataset.state = 'wait';
    status.textContent = '✓ Сохранено в ' + clockTime(Date.now()) + (what ? ' (' + what + ')' : '') + '. EPG обновляется…';
    for (let attempt = 0; attempt < 20 && ticket === watching; attempt++) {
      await new Promise(resolve => setTimeout(resolve, 1000));
      try {
        const built = (await api('/epg/info')).built_at;
        if (built && built !== before) {
          if (ticket === watching) {
            status.dataset.state = 'done';
            status.textContent = '✓ Сохранено. EPG обновлён в ' + clockTime(built * 1000) + ': общий EPG и EPG канала «' + channelName + '» готовы — плееры подтянут его сами.';
          }
          return;
        }
      } catch (error) { /* повторим */ }
    }
    if (ticket === watching) {
      status.dataset.state = 'late';
      status.textContent = 'Сохранено, но EPG пока не обновился. Нажмите «Обновить EPG сейчас» справа вверху.';
    }
  };
  const apply = async (body, what) => {
    entries = await api(path, 'POST', body);
    refresh();
    confirmSaved(what);
  };
  const reorder = (from, to) => {
    const order = entries.map(row => row.id);
    order.splice(to, 0, order.splice(from, 1)[0]);
    return apply({action: 'reorder', order}, 'порядок изменён');
  };
  const clock = value => value ? new Date(value * 1000).toLocaleString('ru-RU', {weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}) : '—';
  function refresh() {
    const needle = search.value.trim().toLowerCase();
    const visible = entries.map((entry, i) => [entry, i]).filter(([entry]) => !needle || entry.title.toLowerCase().includes(needle));
    list.replaceChildren(...[el('div', {className: 'queue-row head'}, el('span', {}, '№'), el('span', {}, 'Начало'), el('span', {}, 'Фильм'), el('span', {}, 'Мин'), el('span', {}, 'Действия')),
      ...visible.slice(0, shown).map(([entry, i]) => el('div', {className: 'queue-row', draggable: 'true',
        ondragstart: event => { dragged = entry.id; event.dataTransfer.setData('text/plain', String(entry.id)); },
        ondragend: () => { dragged = null; },
        ondragover: event => { if (dragged != null) { event.preventDefault(); event.currentTarget.classList.add('over'); } },
        ondragleave: event => event.currentTarget.classList.remove('over'),
        ondrop: async event => {
          event.preventDefault();
          event.currentTarget.classList.remove('over');
          const from = entries.findIndex(row => row.id === dragged);
          if (from < 0 || from === i) return;
          try { await reorder(from, i); } catch (error) { tell(error.message, true); }
        }},
      el('span', {className: 'muted'}, String(i + 1)), el('span', {}, clock(entry.starts)),
      el('span', {}, el('strong', {}, entry.title + (entry.year ? ' (' + entry.year + ')' : '')) , entry.manual ? el('span', {className: 'muted'}, ' · вручную') : null,
        entry.genres ? el('div', {className: 'muted'}, entry.genres) : null),
      el('span', {}, String(Math.round(entry.seconds / 60))),
      bar(action('Следующим', () => apply({action: 'next', entry_id: entry.id}, 'фильм поставлен следующим')),
        action('Убрать', () => apply({action: 'remove', entry_id: entry.id}, 'фильм убран')),
        i > 0 ? action('↑', () => reorder(i, i - 1)) : null,
        i + 1 < entries.length ? action('↓', () => reorder(i, i + 1)) : null))),
      visible.length > shown ? bar(action('Показать ещё 150', async () => { shown += 150; refresh(); })) : null,
      !entries.length ? el('p', {className: 'muted'}, 'Очередь пуста — нажмите «Заполнить автоматически»') : null].filter(Boolean));
    const hours = Math.round(entries.reduce((sum, row) => sum + row.seconds, 0) / 3600);
    counter.textContent = 'В очереди: ' + entries.length + ' фильмов (≈ ' + hours + ' ч эфира вперёд). Очередь продлевается сама; фильмы не повторяются, пока не покажут все фильмы канала.' +
      (needle ? ' Найдено: ' + visible.length : '');
  }
  search.addEventListener('input', () => { shown = 150; refresh(); });
  refresh();
  const library = catalogBrowser(info.genres, film => bar(
    action('В очередь', () => apply({action: 'add', film_id: film.id}, 'фильм добавлен в конец очереди')),
    action('Следующим', () => apply({action: 'add_next', film_id: film.id}, 'фильм поставлен следующим')),
    action('В канал навсегда', async () => {
      await api(channelPath(id) + '/pool', 'POST', {film_ids: [film.id]});
      tell('Фильм добавлен в список канала: будет идти по кругу');
      confirmSaved('фильм добавлен в список канала');
    })));
  await library.load();
  return {node: el('div', {className: 'stack'}, heading('Расписание · ' + channelName),
    bar(el('a', {href: '#channel/' + encodeURIComponent(id), className: 'button'}, '← К каналу'), el('a', {href: '#channels'}, 'Все каналы'),
      action('Заполнить автоматически', () => apply({action: 'fill'}, 'очередь заполнена'), true),
      action('Обновить очередь', async () => { entries = await api(path); refresh(); }),
      action('Обновить EPG сейчас', async () => { await api('/epg/rebuild', 'POST'); confirmSaved('EPG пересобран вручную'); }), search),
    status, counter,
    thisChannel && !thisChannel.rules?.franchise && !isSeries(thisChannel) && !thisChannel.rules?.sequential ? manualCard(thisChannel) : null,
    thisChannel?.rules?.franchise ? franchiseBox({channel: thisChannel, onAdded: async () => { entries = await api(path); refresh(); confirmSaved('фильмы добавлены в канал'); }}).node : null,
    isSeries(thisChannel) ? seriesAddBox({channel: thisChannel, onAdded: async () => { entries = await api(path); refresh(); confirmSaved('сериал добавлен в канал'); }}).node : null,
    isSeries(thisChannel) ? filmIntoSeriesBox({channel: thisChannel, onAdded: async () => { entries = await api(path); refresh(); confirmSaved('фильм вставлен в сериал'); }}).node : null,
    el('div', {className: 'schedule wide'}, card(el('h2', {}, 'Очередь эфира'), el('div', {className: 'queue-wrap'}, list)),
      card(el('h2', {}, 'Добавить свои фильмы'), el('p', {className: 'muted'}, 'Найдите фильм по названию: «В очередь» — один раз в конец, «Следующим» — сразу после текущего, «В канал навсегда» — войдёт в список канала и будет идти по кругу.'), library.node)))};
}

const accessLabels = {portal: 'Stalker', playlist: 'Плейлист', both: 'Stalker и плейлист'};
const identityFields = [['Логин в Stalker', 'portal_login'], ['MAC', 'mac'], ['Серийный номер', 'serial'],
  ['Device ID', 'device_id'], ['Device ID 2', 'device_id2']];

// Абонент приложения → логины Stalker (по числу приставок) и плейлист. Срок абонента переносится на них при сохранении.
function subscriberLinks(item, draft, reopen) {
  const box = el('fieldset', {className: 'stack'}, el('legend', {}, 'Stalker и плейлист для MIP Player'));
  const tariffs = el('div', {});
  const status = el('div', {className: 'stack'});
  const options = grid(
    el('label', {}, 'Тариф Stalker', el('select', {name: 'link_tariff'}, el('option', {value: ''}, 'по умолчанию (Plan_1)'))),
    select('Сколько логинов Stalker (приставок)', 'link_count', [1, 2, 3, 4, 5].map(n => [String(n), String(n)]), '1'),
    field('Подключений у плейлиста', 'link_connections', String(draft.connections || 3), {type: 'number', min: 1, max: 10}));
  api('/stalker/tariffs').then(data => {
    const pick = options.querySelector('select[name=link_tariff]');
    const chosen = draft.tariff ? data.plans.find(p => p.id === draft.tariff) : null;
    pick.replaceChildren(...data.plans.map(p => el('option', {value: p.id, selected: chosen ? p.id === chosen.id : Boolean(p.user_default)},
      p.name + ((chosen ? p.id === chosen.id : p.user_default) ? ' (по умолчанию)' : ''))));
  }).catch(() => { tariffs.replaceChildren(el('p', {className: 'muted'}, 'Портал Stalker не подключён — логины Stalker пока не создать.')); });
  box.append(el('p', {className: 'muted'}, 'По умолчанию сразу создаются один логин Stalker (пароль = логин) и один плейлист. Срок и включение абонента приложения переносятся на его логины Stalker и плейлист при каждом сохранении; дата не указана — бессрочно.'),
    options, tariffs, status);
  if (!item.id) {
    box.append(bar(check('Сразу создать логин(ы) Stalker', 'make_stalker', draft.stalker_ready !== false),
      check('Сразу создать плейлист', 'make_playlist', draft.playlist_ready !== false)));
    return box;
  }
  const id = encodeURIComponent(item.id);
  const value = name => options.querySelector('[name=' + name + ']').value;
  const refresh = async () => {
    const info = await api('/subscribers/' + id + '/links');
    status.replaceChildren(
      info.stalker.length ? table(['Логин Stalker', 'MAC', 'Тариф', 'Срок', 'Состояние', ''], info.stalker.map(link => [
        link.login, link.mac, link.tariff || '—', link.expires ? link.expires.slice(0, 10) : 'без срока',
        link.exists === false ? 'нет в портале' : (link.online ? 'онлайн' : 'не в сети') + (link.blocked ? ' · заблокирован' : ''),
        action('Удалить', async () => {
          if (!confirm('Удалить логин Stalker «' + link.login + '» из портала?')) return;
          await api('/subscribers/' + id + '/stalker/' + link.stalker_id, 'DELETE'); tell('Логин Stalker удалён'); await refresh();
        })])) : el('p', {className: 'muted'}, 'Логинов Stalker пока нет.'),
      info.playlist ? el('p', {}, info.playlist.missing ? 'Плейлист #' + info.playlist.id + ' не найден в базе плейлистов'
        : 'Плейлист: ' + info.playlist.login + ' · ключ ' + info.playlist.key + ' · до ' + info.playlist.time + ' · подключений ' + info.playlist.device)
        : el('p', {className: 'muted'}, 'Плейлиста пока нет.'),
      bar(action('Создать логин Stalker', async () => {
        const made = await api('/subscribers/' + id + '/stalker', 'POST', {tariff: Number(value('link_tariff')) || null, count: Number(value('link_count'))});
        tell('Создано: ' + made.created.map(row => row.login + ' (MAC ' + row.mac + ')').join(', '));
        reopen();
      }, true), info.playlist ? null : action('Создать плейлист', async () => {
        const made = await api('/subscribers/' + id + '/playlist', 'POST', {connections: Number(value('link_connections'))});
        tell('Плейлист создан: ' + made.playlist.login + ', ключ ' + made.playlist.key);
        reopen();
      })));
  };
  refresh().catch(error => status.replaceChildren(el('p', {className: 'bad'}, error.message)));
  return box;
}

async function subscriberView() {
  let subscribers = await api('/subscribers');
  const playlistStatus = await api('/playlists/status');
  const editor = el('div', {});
  const listing = el('div', {});
  const issued = el('div', {});
  const output = data => Object.entries(data).filter(([, value]) => value != null && value !== '')
    .map(([name, value]) => name + ': ' + value).join('\n');

  function refreshTable() {
    listing.replaceChildren(table(['Логин', 'Доступ', 'Срок', 'MAC', 'Действия'], subscribers.map(item => [
      item.login, accessLabels[item.access] + (item.active ? '' : ' · отключён'), item.expires || 'Бессрочно', item.mac || '—',
      bar(action('Изменить', () => edit(item)), action('Копировать данные', () => copy(output({
        Логин: item.login, MAC: item.mac, 'Серийный номер': item.serial, 'Device ID': item.device_id, 'Device ID 2': item.device_id2,
      }))))])));
  }

  async function edit(item = {}) {
    issued.replaceChildren();
    // новый абонент: всё заполняется само (логин = пароль из 8 цифр, логин Stalker, MAC, адреса), остаётся проверить и сохранить
    const draft = item.id ? {} : await api('/subscribers/draft').catch(error => { tell(error.message, true); return {}; });
    const destination = item.id ? '/subscribers/' + encodeURIComponent(item.id) : '/subscribers';
    const save = async data => {
      const payload = Object.fromEntries(data);
      payload.active = data.has('active');
      payload.reset_password = data.has('reset_password');
      if (!payload.password) delete payload.password;
      delete payload.playlist_query;
      for (const key of ['link_tariff', 'link_count', 'link_connections', 'make_stalker', 'make_playlist', 'portal_password']) delete payload[key];
      for (const key of Object.keys(payload)) if (key.startsWith('dev_') || key.startsWith('playlist_')) delete payload[key];
      payload.mlist_user_id = payload.access !== 'portal' && payload.mlist_user_id ? Number(payload.mlist_user_id) : null;
      payload.create_playlist = !item.id && data.get('make_playlist') === 'on' && !payload.mlist_user_id;
      payload.expires = payload.expires || null;
      const saved = await api(destination, item.id ? 'PUT' : 'POST', payload);
      const extra = {};
      // новые абоненты: сразу логины Stalker и плейлист, если отмечено (кнопками это же можно сделать позже)
      if (!item.id && data.get('make_stalker') === 'on') {
        // все устройства Stalker из формы: первое — поля устройства абонента, остальные — добавленные кнопкой
        const devices = [{login: data.get('portal_login') || null, mac: data.get('mac') || null, tariff: Number(data.get('dev_tariff_0')) || null}];
        devicesBox.querySelectorAll('[data-device]').forEach(node => {
          const n = node.dataset.device;
          devices.push({login: data.get('dev_login_' + n) || null, mac: data.get('dev_mac_' + n) || null, tariff: Number(data.get('dev_tariff_' + n)) || null});
        });
        const made = await api('/subscribers/' + encodeURIComponent(saved.id) + '/stalker', 'POST', {devices});
        made.created.forEach((row, index) => { extra['Логин Stalker ' + (index + 1)] = row.login + ' (пароль = логин), MAC ' + row.mac; });
        if (draft.portal_url) extra['Адрес Stalker-портала'] = draft.portal_url;
      }
      if (payload.create_playlist) {
        const made = await api('/subscribers/' + encodeURIComponent(saved.id) + '/playlist', 'POST', {
          connections: Number(data.get('playlist_connections') || draft.connections || 3),
          login: data.get('playlist_login') || null, key: data.get('playlist_key') || null});
        extra['Абонент плейлиста'] = made.playlist.login + ', ключ ' + made.playlist.key + ', устройств ' + made.playlist.device +
          ', до ' + (String(made.playlist.time).startsWith('2099') ? 'бессрочно' : made.playlist.time);
        extra['Плейлист'] = (draft.playlist_base || '') + made.playlist.key + '.m3u';
      }
      if (saved.synced?.length) tell('Сохранено. ' + saved.synced.join(' · '));
      editor.replaceChildren();
      subscribers = await api('/subscribers');
      const fresh = subscribers.find(row => row.id === saved.id) || {};
      if (saved.password) {
        const text = output({Логин: saved.login, 'Пароль приложения': saved.password, 'Логин Stalker': fresh.portal_login, MAC: fresh.mac, ...extra});
        issued.replaceChildren(card(el('h2', {}, 'Данные для выдачи'), el('p', {className: 'muted'}, 'Человеку отдайте только логин и пароль приложения. Логин Stalker, MAC и плейлист приложение получает само — их видите только вы.'), el('pre', {}, text),
          bar(action('Копировать', () => copy(text), true), action('Скрыть', () => issued.replaceChildren()))));
      }
      refreshTable();
    };
    const generate = action('Подобрать случайный MAC', async () => {
      const result = await api('/subscribers/suggest-mac', 'POST');
      for (const key of ['mac', 'serial', 'device_id', 'device_id2']) {
        if (result[key]) editor.querySelector('[name=' + key + ']').value = result[key];
        else if (key !== 'mac') editor.querySelector('[name=' + key + ']').value = '';
      }
    });
    const picker = playlistPicker(item, playlistStatus.configured);
    const linksBox = subscriberLinks(item, draft, async () => {
      subscribers = await api('/subscribers');
      refreshTable();
      edit(subscribers.find(row => row.id === item.id) || item);
    });
    const expiry = field('Дата окончания. Пусто — бессрочно', 'expires', item.expires, {type: 'date'});
    const fresh = !item.id;
    const value = name => controls.elements[name];
    const regenLogin = action('Перегенерировать', async () => {
      const next = await api('/subscribers/draft');
      value('login').value = next.login; value('password').value = next.password;
    });
    const regenStalker = action('Перегенерировать логин Stalker', async () => {
      const next = await api('/subscribers/draft');
      value('portal_login').value = next.portal_login || ''; value('portal_password').value = next.portal_login || '';
    });
    const regenMac = action('Перегенерировать MAC', async () => {
      const next = await api('/subscribers/draft');
      for (const key of ['mac', 'serial', 'device_id', 'device_id2']) value(key).value = next[key] || '';
    });
    const addresses = fresh ? el('p', {className: 'muted'}, 'Адрес Stalker-портала: ', el('strong', {}, draft.portal_url || 'не задан'),
      '. Абонент его не видит — приложение получает адрес само. Поменять для всех: ', el('a', {href: '#settings'}, 'Настройки'), '.') : null;
    // тарифы Stalker для выбора у каждого устройства (по умолчанию — из «Настроек по умолчанию»)
    const tariffList = fresh && draft.stalker_ready ? await api('/stalker/tariffs').then(d => d.plans).catch(() => []) : [];
    const tariffSelect = name => select('Тариф Stalker', name, tariffList.map(p => [String(p.id), p.name]), String(draft.tariff || ''));
    // плейлист нового абонента: логин miptv…, ключ, устройства; срок = дата окончания абонента
    const playlistBox = fresh && draft.playlist_ready ? el('fieldset', {className: 'stack'}, el('legend', {}, 'Абонент плейлиста (создаётся автоматически)'),
      el('p', {className: 'muted'}, 'Логин miptv…, ключ из 7 цифр и больших латинских букв, лимит устройств. Срок — дата окончания абонента (пусто — бессрочно). Появится в «Плейлисты → Абоненты» с заметкой «MIP Player».'),
      grid(field('Логин плейлиста', 'playlist_login', draft.playlist_login || '', {maxlength: 29}),
        field('Ключ', 'playlist_key', draft.playlist_key || '', {maxlength: 20}),
        field('Лимит устройств', 'playlist_connections', String(draft.connections || 3), {type: 'number', min: 1, max: 10})),
      el('p', {className: 'muted'}, 'Ссылка плейлиста: ', el('strong', {className: 'playlist-link'}, (draft.playlist_base || '') + (draft.playlist_key || '') + '.m3u')),
      bar(action('Перегенерировать логин и ключ', async () => {
        const next = await api('/subscribers/draft');
        value('playlist_login').value = next.playlist_login || ''; value('playlist_key').value = next.playlist_key || '';
        playlistBox.querySelector('.playlist-link').textContent = (draft.playlist_base || '') + value('playlist_key').value + '.m3u';
      }), check('Создать плейлист', 'make_playlist', true)),
      el('details', {}, el('summary', {}, 'или привязать уже существующего абонента плейлиста'), picker)) : picker;
    // дополнительные устройства Stalker (приставки): каждое со своим логином mipplayer…, MAC и тарифом
    const devicesBox = el('div', {className: 'stack'});
    let deviceNumber = 0;
    const addDevice = action('+ Добавить ещё устройство Stalker', async () => {
      if (devicesBox.children.length >= 4) return tell('У абонента может быть до 5 устройств Stalker', true);
      const next = await api('/subscribers/draft');
      const n = ++deviceNumber;
      const node = el('fieldset', {className: 'stack', 'data-device': String(n)}, el('legend', {}, 'Ещё устройство Stalker'),
        grid(field('Логин в Stalker (= пароль)', 'dev_login_' + n, next.portal_login || '', {maxlength: 64}),
          field('MAC', 'dev_mac_' + n, next.mac || '', {maxlength: 17}),
          field('Серийный номер', 'dev_serial_' + n, next.serial || '', {readonly: true}),
          tariffList.length ? tariffSelect('dev_tariff_' + n) : null),
        bar(action('Убрать', () => node.remove())));
      devicesBox.append(node);
    });
    const controls = form(save, grid(field('Логин приложения (8 цифр)', 'login', item.login ?? draft.login, {required: true, maxlength: 128}),
      field(item.id ? 'Новый пароль (пусто — не менять)' : 'Пароль приложения (= логин, можно поменять)', 'password', fresh ? draft.password || '' : '', {type: 'text', autocomplete: 'off', maxlength: 128}),
      select('Доступ', 'access', Object.entries(accessLabels), item.access || 'both'),
      expiry), fresh ? bar(regenLogin) : null, fresh ? playlistBox : picker,
    el('fieldset', {className: 'stack'}, el('legend', {}, fresh ? 'Устройство Stalker (создано автоматически)' : 'Устройство Stalker'),
      fresh ? el('p', {className: 'muted'}, 'Логин Stalker mipplayer…, пароль = логин; MAC 4D:49:50 («MIP»), серийный номер и оба Device ID уже подобраны и попадут в портал при сохранении. Так в портале сразу видно, что абонент создан из этой панели.')
        : el('p', {className: 'muted'}, 'MAC, серийный номер и оба Device ID устройства абонента в приложении.'),
      addresses,
      grid(...identityFields.map(([title, key]) => field(title, key, item[key] ?? draft[key], {maxlength: key === 'mac' ? 17 : 128})),
        fresh ? field('Пароль Stalker (= логин)', 'portal_password', draft.portal_login || '', {readonly: true}) : null,
        fresh && tariffList.length ? tariffSelect('dev_tariff_0') : null),
      bar(fresh ? regenStalker : null, fresh ? regenMac : generate),
      fresh ? devicesBox : null,
      fresh && draft.stalker_ready ? bar(addDevice, check('Создать в портале Stalker', 'make_stalker', true)) : null),
    fresh ? null : linksBox,
    el('label', {}, 'Заметки', el('textarea', {name: 'notes', maxlength: 4000}, item.notes || '')),
    bar(check('Доступ включён', 'active', item.active ?? true), item.id ? check('Выдать новый пароль', 'reset_password', false) : null),
    bar(submit(item.id ? 'Сохранить' : 'Создать и показать пароль'), action('Закрыть', () => editor.replaceChildren())));
    editor.replaceChildren(card(el('h2', {}, item.id ? 'Редактирование абонента' : 'Новый абонент'), controls));
    if (fresh) {
      // пароль = логин, пока его не поменяли отдельно
      let last = value('login').value;
      value('login').addEventListener('input', () => {
        if (value('password').value === last) value('password').value = value('login').value;
        last = value('login').value;
      });
      value('portal_login').addEventListener('input', () => { value('portal_password').value = value('portal_login').value; });
    }
    editor.scrollIntoView({behavior: 'smooth'});
  }
  refreshTable();
  // по умолчанию для всех новых абонентов: тариф Stalker (портал не меняется) и подключения плейлиста
  const defaults = el('div', {});
  (async () => {
    const [current, plans] = await Promise.all([api('/settings'), api('/stalker/tariffs').catch(() => null)]);
    const tariffPick = plans ? select('Тариф Stalker по умолчанию для новых абонентов', 'APP_DEFAULT_TARIFF',
      plans.plans.map(p => [String(p.id), p.name + (p.user_default ? ' (по умолчанию в портале)' : '')]),
      current.APP_DEFAULT_TARIFF || String((plans.plans.find(p => p.user_default) || plans.plans[0] || {}).id || '')) : null;
    defaults.replaceChildren(card(el('details', {}, el('summary', {}, el('strong', {}, 'Настройки по умолчанию для новых абонентов')),
      form(async data => {
        await api('/settings', 'PUT', Object.fromEntries(data));
        tell('Сохранено: так будут создаваться новые абоненты');
      }, grid(tariffPick, field('Лимит устройств плейлиста', 'APP_PLAYLIST_CONNECTIONS', current.APP_PLAYLIST_CONNECTIONS || '3', {type: 'number', min: 1, max: 10})),
      el('p', {className: 'muted'}, 'В базе плейлистов тарифов нет — у абонента плейлиста есть только срок, лимит устройств, скрытые категории и геоблокировка.'),
      el('p', {className: 'muted'}, 'Адрес Stalker-портала: ', el('strong', {}, current.PORTAL_URL || '—'), ' · адрес плейлистов: ', el('strong', {}, (current.MLIST_PUBLIC_URL || '') + '/pl/…'),
        ' — меняются в ', el('a', {href: '#settings'}, 'Настройках'), ' (у всех абонентов сразу).'),
      bar(submit('Сохранить'))))));
  })().catch(error => defaults.replaceChildren(el('p', {className: 'bad'}, error.message)));
  // из «Сообщений от абонентов»: #subscribers?open=<id> сразу открывает карточку абонента
  const wanted = new URLSearchParams(location.hash.split('?')[1] || '').get('open');
  const opened = wanted && subscribers.find(row => row.id === wanted);
  return {node: el('div', {className: 'stack'}, heading('Абоненты приложения'), bar(action('Создать абонента', () => edit(), true)),
    defaults, editor, issued, card(listing)),
    mount: () => { if (opened) { edit(opened); editor.scrollIntoView(); } }};
}

async function settingsView() {
  const settings = await api('/settings');
  const settingsForm = form(async data => {
    const values = Object.fromEntries([...data].filter(([key]) => /^[A-Z_]+$/.test(key)));
    await api('/settings', 'PUT', values);
    tell('Настройки сохранены');
  }, el('h2', {}, 'Адреса для приложения miptv'),
  el('p', {className: 'muted'}, 'Приложение берёт эти адреса у панели при каждом запуске. Сменился домен — поменяйте здесь, и у всех абонентов всё поменяется само.'),
  grid(field('Адрес Stalker-портала', 'PORTAL_URL', settings.PORTAL_URL, {type: 'url'}),
    field('Адрес плейлистов (ссылка абонента: адрес/pl/ключ.m3u)', 'MLIST_PUBLIC_URL', settings.MLIST_PUBLIC_URL, {type: 'url'})),
  grid(field('Общий плейлист (если у абонента нет своего)', 'PLAYLIST_URL', settings.PLAYLIST_URL, {type: 'url'}),
    field('Постоянный адрес ЭПГ', 'EPG_URL', settings.EPG_URL, {type: 'url'}),
    field('Фильмов на один MAC', 'MAC_LIMIT', settings.MAC_LIMIT, {type: 'number', min: 1, max: 3})),
  el('p', {className: 'muted'}, 'Настройки ТВ-каналов (MAC-адреса, выходной поток, EPG каналов) вынесены в отдельный раздел: ',
    el('a', {href: '/admin/#tvsettings'}, 'Настройки ТВ-каналов'), '.'),
  grid(select('База плейлистов (старая админка mlist.bid)', 'MLIST_READONLY', [['0', 'Можно добавлять и менять абонентов и каналы'], ['1', 'Только просмотр']],
    settings.MLIST_READONLY === '1' ? '1' : '0')),
  grid(
    field('Часы действия токена', 'SESSION_HOURS', settings.SESSION_HOURS, {type: 'number', min: 1, max: 720})),
  grid(field('Telegram bot token', 'TELEGRAM_TOKEN', settings.TELEGRAM_TOKEN, {type: 'password', autocomplete: 'off'}),
    field('Telegram chat ID', 'TELEGRAM_CHAT_ID', settings.TELEGRAM_CHAT_ID)),
  grid(field('Версия приложения', 'UPDATE_VERSION', settings.UPDATE_VERSION),
    field('Адрес обновления', 'UPDATE_URL', settings.UPDATE_URL, {type: 'url'}),
    field('Уведомление об оплате', 'PAYMENT_MESSAGE', settings.PAYMENT_MESSAGE)),
  bar(submit()));
  const passwordForm = form(async data => {
    await api('/password', 'POST', Object.fromEntries(data));
    location.assign('/admin/');
  }, grid(field('Текущий пароль', 'current', '', {type: 'password', required: true, autocomplete: 'current-password'}),
    field('Новый пароль, от 12 символов', 'new', '',
      {type: 'password', required: true, minlength: 12, maxlength: 256, autocomplete: 'new-password'})), bar(submit('Сменить пароль')));
  return {node: el('div', {className: 'stack'}, heading('Настройки'), card(settingsForm),
    card(el('h2', {}, 'Пароль оператора'), passwordForm))};
}

// «Новости приложения»: текущие основная версия и бета (скачать для ТВ/телефона) и лента всех версий с «что нового»
async function appNewsView() {
  const data = await api('/app-news').catch(error => ({error: error.message, history: []}));
  const date = value => value ? value.split('-').reverse().join('.') : '';
  const links = item => bar(
    item.tv ? el('a', {className: 'button', href: item.tv, target: '_blank', rel: 'noopener'}, 'Скачать для ТВ') : null,
    item.phone ? el('a', {className: 'button', href: item.phone, target: '_blank', rel: 'noopener'}, 'Скачать для телефона') : null,
    item.tv ? action('Копировать ссылку ТВ', () => copy(item.tv)) : null,
    item.phone ? action('Копировать ссылку телефона', () => copy(item.phone)) : null);
  const now = (title, item, hint) => card(el('h2', {}, title),
    item ? [el('p', {}, item.version ? [el('strong', {}, 'Версия ' + item.version), item.date ? ' · ' + date(item.date) : '']
        : el('span', {className: 'muted'}, 'Сборка ещё не опубликована — ссылки заработают сразу после публикации')),
      el('p', {className: 'muted'}, hint), links(item)]
      : el('p', {className: 'muted'}, 'Нет данных'));
  const feed = data.history.length ? data.history.map(row => card(
    el('h3', {}, (row.channel === 'beta' ? 'Бета ' : 'Основная версия ') + row.version + (row.date ? ' · ' + date(row.date) : '')),
    el('pre', {className: 'notes'}, row.notes || 'Описание не указано')))
    : [card(el('p', {className: 'muted'}, 'Новостей пока нет'))];
  return {node: el('div', {className: 'stack'}, heading('Новости приложения'),
    data.error ? card(el('p', {className: 'bad'}, data.error)) : null,
    el('div', {className: 'grid'}, now('Основная версия', data.release, 'Для абонентов. Ссылки постоянные — всегда ведут на последнюю версию.'),
      now('Бета', data.beta, 'Для оператора и тестеров: новое появляется здесь раньше.')),
    el('h2', {}, 'Что нового — все версии'), ...feed)};
}

const noticeKinds = {maintenance: 'Технические работы', info: 'Информация', important: 'Важное', payment: 'Оплата подписки'};
const noticeTemplates = [
  ['Технические работы', 'maintenance', 'Технические работы', 'Проводятся технические работы. Просмотр может быть недоступен несколько минут. Ничего делать не нужно, скоро всё заработает.',
    'Технічні роботи', 'Проводяться технічні роботи. Перегляд може бути недоступний кілька хвилин. Нічого робити не потрібно, незабаром усе запрацює.'],
  ['Скоро оплата', 'payment', 'Срок подписки заканчивается', 'Срок вашей подписки скоро закончится. Обратитесь к оператору.',
    'Термін підписки закінчується', 'Термін вашої підписки скоро закінчиться. Зверніться до оператора.'],
  ['Новая версия', 'info', 'Доступна новая версия', 'Вышла новая версия приложения. Обновите его в разделе обновлений.',
    'Доступна нова версія', 'Вийшла нова версія застосунку. Оновіть його в розділі оновлень.'],
];
const audienceLabels = {active: 'Всем активным', all: 'Всем (включая отключённых)', selected: 'Выбранным логинам'};

async function noticesView() {
  const subscribers = await api('/subscribers');
  const history = el('div', {});
  const refresh = async () => {
    const rows = await api('/notices');
    history.replaceChildren(rows.length ? table(['Время', 'Тип', 'Заголовок', 'Кому', 'Получили', 'Действия'], rows.map(row => [
      displayTime(row.at), noticeKinds[row.kind] || row.kind, row.title,
      audienceLabels[row.audience] + (row.audience === 'selected' ? ': ' + row.logins.join(', ') : ''),
      row.seen + ' из ' + row.recipients + (row.revoked ? ' · отозвано' : ''),
      row.revoked ? '—' : action('Отозвать', async () => { await api('/notices/' + row.id, 'DELETE'); await refresh(); })]))
      : el('p', {className: 'muted'}, 'Сообщений пока не отправляли'));
  };
  await refresh();
  const logins = el('select', {name: 'logins', multiple: true, size: 8},
    subscribers.map(row => el('option', {value: row.login}, row.login + (row.active ? '' : ' (отключён)'))));
  const formNode = form(async (data, target) => {
    const body = Object.fromEntries(data);
    body.logins = [...logins.selectedOptions].map(option => option.value);
    body.hours = body.hours ? Number(body.hours) : null;
    await api('/notices', 'POST', body);
    tell('Сообщение отправлено');
    target.reset();
    await refresh();
  },
  select('Тип', 'kind', Object.entries(noticeKinds), 'maintenance'),
  field('Заголовок (русский)', 'title_ru', '', {required: true, maxlength: 120}),
  el('label', {}, 'Текст (русский)', el('textarea', {name: 'body_ru', required: true, maxlength: 1500})),
  field('Заголовок (украинский, по желанию)', 'title_uk', '', {maxlength: 120}),
  el('label', {}, 'Текст (украинский, по желанию)', el('textarea', {name: 'body_uk', maxlength: 1500})),
  grid(select('Кому', 'audience', Object.entries(audienceLabels), 'active'),
    field('Показывать, часов (пусто — без срока)', 'hours', '48', {type: 'number', min: 1, max: 2160})),
  el('label', {}, 'Логины (для «Выбранным логинам», можно несколько)', logins),
  bar(submit('Отправить')));
  const fillTemplate = item => {
    for (const [name, value] of [['kind', item[1]], ['title_ru', item[2]], ['body_ru', item[3]], ['title_uk', item[4]], ['body_uk', item[5]]])
      formNode.elements[name].value = value;
  };
  return {node: el('div', {className: 'stack'}, heading('Уведомления'),
    card(el('p', {className: 'muted'}, 'Сообщение появится в приложении у абонентов при следующем открытии или опросе. Адреса и пароли в сообщениях не пишите.'),
      bar(...noticeTemplates.map(item => action(item[0], () => fillTemplate(item)))), formNode),
    card(el('h2', {}, 'Отправленные'), history))};
}

async function feedbackView() {
  const list = el('div', {});
  const viewer = el('pre', {className: 'muted', style: 'white-space:pre-wrap;max-height:60vh;overflow:auto'});
  let status = 'new';
  const refresh = async () => {
    const data = await api('/feedback' + (status ? '?status=' + status : ''));
    list.replaceChildren(data.items.length ? table(['Время', 'Абонент', 'Что', 'Подробности', 'Устройство', 'Действия'], data.items.map(row => [
      displayTime(row.at),
      row.subscriber_exists ? el('a', {href: '#subscribers?open=' + encodeURIComponent(row.subscriber_id), title: 'Открыть карточку абонента'},
        row.login + (row.mac ? ' · ' + row.mac : '')) : row.login + ' (удалён)',
      row.kind_name + (row.target ? ': ' + row.target : ''),
      row.text || '—',
      (row.device || '—') + ' · IP ' + (row.ip || '—') + (row.version ? ' · v' + row.version : ''),
      bar(row.log_id ? action('Журнал', async () => { const one = await api('/logs/' + row.log_id); viewer.textContent = one.report; viewer.scrollIntoView(); }, true) : null,
        row.status === 'new' ? action('Готово', async () => { await api('/feedback/' + row.id + '/status', 'POST', {status: 'done'}); await refresh(); }, true)
        : action('Вернуть', async () => { await api('/feedback/' + row.id + '/status', 'POST', {status: 'new'}); await refresh(); }),
        action('Удалить', async () => { await api('/feedback/' + row.id, 'DELETE'); await refresh(); }))]))
      : el('p', {className: 'muted'}, 'Сообщений нет'));
  };
  await refresh();
  const tabs = bar(...[['new', 'Новые'], ['done', 'Готовые'], ['', 'Все']].map(([value, label]) =>
    action(label, async () => { status = value; await refresh(); })));
  return {node: el('div', {className: 'stack'}, heading('Сообщения от абонентов'),
    card(el('p', {className: 'muted'}, 'Сюда приходят сообщения из приложения: какой канал, фильм или сериал не работает, плохой звук, пожелания по каналам, фильмам и сериалам, просто сообщения. Нажмите на абонента — откроется его карточка. К сообщению о проблеме журнал устройства приходит сам (кнопка «Журнал»). Адрес (IP) показывает примерное расположение абонента.'), tabs, list, viewer))};
}

async function logsView() {
  const list = el('div', {});
  const viewer = el('pre', {className: 'muted', style: 'white-space:pre-wrap;max-height:60vh;overflow:auto'});
  let status = 'new';
  const refresh = async () => {
    const data = await api('/logs' + (status ? '?status=' + status : ''));
    list.replaceChildren(data.items.length ? table(['Время', 'Абонент', 'Устройство', 'Размер', 'Действия'], data.items.map(row => [
      displayTime(row.at),
      row.login,
      (row.device || '—') + ' · IP ' + (row.ip || '—') + (row.version ? ' · v' + row.version : ''),
      Math.max(1, Math.round(row.size / 1024)) + ' КБ',
      bar(action('Открыть', async () => { const one = await api('/logs/' + row.id); viewer.textContent = one.report; viewer.scrollIntoView(); }, true),
        row.status === 'new' ? action('Готово', async () => { await api('/logs/' + row.id + '/status', 'POST', {status: 'done'}); await refresh(); })
          : action('Вернуть', async () => { await api('/logs/' + row.id + '/status', 'POST', {status: 'new'}); await refresh(); }),
        action('Удалить', async () => { await api('/logs/' + row.id, 'DELETE'); await refresh(); }))]))
      : el('p', {className: 'muted'}, 'Журналов нет'));
  };
  await refresh();
  const tabs = bar(...[['new', 'Новые'], ['done', 'Готовые'], ['', 'Все']].map(([value, label]) =>
    action(label, async () => { status = value; await refresh(); })));
  return {node: el('div', {className: 'stack'}, heading('Журналы ошибок'),
    card(el('p', {className: 'muted'}, 'Сюда приходят журналы ошибок из приложения: абонент нажимает «Отправить оператору» в «Журнале ошибок». Пароли и адреса в журнале скрыты.'), tabs, list, viewer))};
}

async function speedCard() {
  let sp = await api('/system/speed');
  const body = el('div', {});
  const draw = () => {
    const label = sp.down_mbit ? `Скачивание ${sp.down_mbit} Мбит/с, отдача ${sp.up_mbit} Мбит/с (замер ${new Date(Number(sp.at) * 1000).toLocaleString('ru-RU')}).` : 'Замера ещё не было.';
    const pct = el('input', {type: 'number', min: '5', max: '100', value: sp.pct, 'aria-label': 'Процент канала под EPG', style: 'width:5em'});
    const status = el('p', {className: 'muted', role: 'status'}, '');
    body.replaceChildren(
      el('p', {}, label),
      el('p', {className: 'muted'}, sp.limit_mbit ? `Сбор EPG сейчас ограничен: не быстрее ${sp.limit_mbit.toFixed(1)} Мбит/с.` : 'Сбор EPG не ограничен.'),
      bar(action('Замерить скорость (около 10 секунд)', async () => { status.textContent = 'Идёт замер… каналы на сервере могут на секунды притормозить.'; try { sp = await api('/system/speed/test', 'POST', {}); draw(); } catch (e) { status.textContent = 'Замер не удался: ' + e.message; } }, true)),
      el('p', {}, 'Отдавать сбору EPG не больше ', pct, ' % канала (100 — без ограничения). ',
        action('Сохранить', async () => { try { sp = await api('/system/speed/percent', 'PUT', {pct: Number(pct.value)}); draw(); } catch (e) { status.textContent = e.message; } })),
      status);
  };
  draw();
  return card(el('h2', {}, 'Скорость канала в интернет'), body,
    el('p', {className: 'muted'}, 'Замер идёт через speed.cloudflare.com. Лимит считается от замеренной скорости скачивания: например, 1000 Мбит/с и 20 % — сбор EPG не быстрее 200 Мбит/с, остальное остаётся каналам.'));
}

async function proxyCard() {
  let px = await api('/system/proxy');
  const body = el('div', {});
  const draw = () => {
    const url = el('input', {type: 'text', placeholder: px.url_set ? px.url_masked + ' (сохранён; введите новый, чтобы заменить)' : 'http://логин:пароль@хост:порт', 'aria-label': 'Адрес прокси', style: 'width:100%'});
    const hosts = el('textarea', {rows: '4', 'aria-label': 'Сайты через прокси', style: 'width:100%', placeholder: 'bnt.bg\npinkx.eu'}, px.hosts);
    const status = el('pre', {className: 'muted', role: 'status', style: 'white-space:pre-wrap'}, '');
    body.replaceChildren(
      el('p', {}, px.url_set ? 'Прокси сохранён: ' + px.url_masked : 'Прокси не задан — все сайты качаются напрямую.'),
      el('label', {}, 'Адрес прокси', url),
      el('label', {}, 'Какие сайты качать через прокси (по одному в строке; «*» — все)', hosts),
      bar(
        action('Сохранить', async () => { try { px = await api('/system/proxy', 'PUT', {url: url.value, hosts: hosts.value}); draw(); } catch (e) { status.textContent = e.message; } }, true),
        action('Проверить', async () => { status.textContent = 'Проверяю…'; try { const r = await api('/system/proxy/test', 'POST', {}); status.textContent = 'Без прокси: ' + JSON.stringify(r.direct) + '\nЧерез прокси: ' + JSON.stringify(r.proxy) + '\n(должны быть разные IP-адреса)'; } catch (e) { status.textContent = e.message; } }),
        action('Убрать прокси', async () => { try { px = await api('/system/proxy', 'PUT', {url: '', clear: true, hosts: ''}); draw(); } catch (e) { status.textContent = e.message; } })),
      status);
  };
  draw();
  const ua = el('div', {});
  const drawUa = () => {
    const urls = el('textarea', {rows: '3', 'aria-label': 'Украинские прокси', style: 'width:100%', placeholder: px.ua_urls_masked?.length ? px.ua_urls_masked.join('\n') + '\n(сохранены; введите новые, чтобы заменить)' : 'http://логин:пароль@195.234.6.153:18888\nhttp://логин:пароль@195.234.6.155:18888'});
    const hosts = el('textarea', {rows: '3', 'aria-label': 'Сайты через украинские прокси', style: 'width:100%', placeholder: 'api-prosto-player.prosto.tv'}, px.ua_hosts || '');
    const status = el('pre', {className: 'muted', role: 'status', style: 'white-space:pre-wrap'}, '');
    const state = (px.ua_urls_masked || []).map((u, i) => u + (px.ua_alive?.[i] ? ' — отвечает' : ' — НЕ отвечает')).join('\n');
    ua.replaceChildren(el('h3', {}, 'Прокси с украинским IP (два сервера, запасной включается сам)'),
      el('pre', {className: 'muted', style: 'white-space:pre-wrap'}, state || 'Не заданы.'),
      el('label', {}, 'Адреса (по одному в строке: сначала основной, потом запасной)', urls),
      el('label', {}, 'Какие сайты качать через них (по одному в строке)', hosts),
      bar(
        action('Сохранить', async () => { try { px = await api('/system/proxy', 'PUT', {ua_urls: urls.value, ua_hosts: hosts.value}); drawUa(); } catch (e) { status.textContent = e.message; } }, true),
        action('Проверить оба', async () => { status.textContent = 'Проверяю…'; try { const r = await api('/system/proxy/test', 'POST', {ua: true}); status.textContent = Object.entries(r).map(([k, v]) => k + ': ' + JSON.stringify(v)).join('\n') + '\n(IP должны быть украинскими и разными)'; } catch (e) { status.textContent = e.message; } }),
        action('Убрать', async () => { try { px = await api('/system/proxy', 'PUT', {ua_urls: '', ua_hosts: '', ua_clear: true}); drawUa(); } catch (e) { status.textContent = e.message; } })),
      status);
  };
  drawUa();
  return card(el('h2', {}, 'Прокси для EPG'), body, ua,
    el('p', {className: 'muted'}, 'Для сайтов, которые не открываются с IP сервера (бан хостинга, «недоступно в вашей стране»): bnt.bg, pinkx.eu. Нужен HTTP-прокси на сервере в стране, где сайт открывается. Остальные сайты идут напрямую.'));
}

async function serverView() {
  const info = await api('/system');
  const used = info.disk.percent;
  const meter = el('div', {className: 'meter', role: 'img', 'aria-label': 'Диск занят на ' + used + '%'},
    el('span', {style: 'width:' + used + '%', className: used >= 85 ? 'full' : ''}));
  const size = item => item?.mb == null ? 'нет доступа' : item.mb >= 1024 ? (item.mb / 1024).toFixed(1) + ' ГБ' : item.mb + ' МБ';
  const dates = item => item?.dates?.files ? item.dates.files + (item.dates.capped ? '+' : '') + ' файлов в корне, самый старый ' + item.dates.oldest_days + ' дн., самый новый ' + item.dates.newest_days + ' дн.' : '';
  const own = Object.entries(info.own).map(([name, item]) => [name, size(item)]);
  const old = info.old_site ? Object.entries(info.old_site).map(([name, item]) => [name, size(item), dates(item)]) : [];
  const fleet = await fleetSection();
  const opCards = el('div', {className: 'stack'},
    card(el('h2', {}, 'Диск'), meter, el('p', {}, 'Занято ' + info.disk.used_gb + ' из ' + info.disk.total_gb + ' ГБ (' + used + '%), свободно ' + info.disk.free_gb + ' ГБ'),
      used >= 85 ? el('p', {className: 'bad', role: 'alert'}, 'Диск почти заполнен. Освободите место (см. ниже).') : null,
      el('p', {className: 'muted'}, 'Нагрузка: ' + info.load.join(' / ') + (info.memory_mb.MemTotal ? ' · Память свободна ' + info.memory_mb.MemAvailable + ' из ' + info.memory_mb.MemTotal + ' МБ' : ''))),
    card(el('h2', {}, 'Нагрузка и службы'), table(['Показатель', 'Значение'], [
      ['Процессор', info.cpus + ' ядер, нагрузка ' + info.load.join(' / ')],
      ['Память', info.memory_mb.MemAvailable + ' МБ свободно из ' + info.memory_mb.MemTotal + ' МБ'],
      ['Подкачка (swap)', info.swap_mb ? info.swap_mb.used + ' из ' + info.swap_mb.total + ' МБ' : 'нет'],
      ['Работает сервер', info.uptime_days + ' дн.'],
      ['Каналы в эфире', info.channels_playing + ' из ' + info.channels_total],
      ['Процессов ffmpeg', String(info.ffmpeg)],
      ['Inodes (файлов) диска', info.inodes_percent + '%'],
      ...Object.entries(info.services).map(([name, state]) => [name, state])]),
      info.live ? el('p', {className: 'muted'}, `Процессор прямо сейчас (замер за 1 с): программы ${info.live.user}%, система ${info.live.system}%, ожидание диска ${info.live.iowait}%, свободно ${info.live.idle}%. Ядро = 1,0 из ${info.cpus}.`) : null,
      info.live ? table(['Что грузит процессор', 'Процессов', 'Ядер'], info.live.groups.map(row => [row.name, String(row.count), String(row.cores)])) : null),
    await speedCard(),
    await proxyCard(),
    card(el('h2', {}, 'Папки miptv'), table(['Папка', 'Размер'], own)),
    card(el('h2', {}, 'Старый сайт mlist.bid (только просмотр)'), old.length ? table(['Папка', 'Размер', 'Файлы'], old) : el('p', {className: 'muted'}, 'Папка старого сайта недоступна'),
      el('p', {className: 'muted'}, 'temp и logs на старом сайте постоянно растут. Эта панель их не меняет и не удаляет. Чистка делается отдельно и безопасно: только файлы старше нескольких дней, сам сайт и база не затрагиваются. Напишите разработчику, он подготовит проверенную команду.'))
  );
  const fold = el('details', {className: 'srv op-fold', open: localStorage.getItem('miptv-fleet-op') === '1'},
    el('summary', {className: 'srv-head'}, el('strong', {}, 'Оператор: диск, прокси, скорость, папки, старый сайт'),
      el('small', {className: 'muted'}, ' — нажмите, чтобы развернуть; прежние настройки здесь, ничего не пропало')), el('div', {className: 'srv-body'}, opCards));
  fold.addEventListener('toggle', () => { try { localStorage.setItem('miptv-fleet-op', fold.open ? '1' : '0'); } catch { /* память браузера недоступна */ } });
  return {node: el('div', {className: 'stack'}, heading('Сервер'), fleet.node, fold), dispose: fleet.dispose};
}

async function render() {
  cleanup();
  for (const open of document.querySelectorAll('dialog[open]')) open.close();
  const marker = ++generation;
  const page = location.pathname.endsWith('/player') ? 'player' : location.hash.slice(1).split('?')[0] || 'overview';
  main.setAttribute('aria-busy', 'true');
  main.replaceChildren(el('div', {className: 'card skeleton', role: 'status', 'aria-label': 'Загрузка'}));
  for (const link of document.querySelectorAll('nav a')) {
    const active = link.hash === '#' + page || (page.startsWith('schedule/') && link.hash === '#schedule')
      || (page.startsWith('epg/kit') && link.hash === '#epg/kit')
      || (page === 'player' && link.pathname.endsWith('/player'));
    if (active) link.setAttribute('aria-current', 'page');
    else link.removeAttribute('aria-current');
  }
  // группа меню, в которой находится открытая страница, разворачивается сама (остальные — как оставил оператор)
  openGroup(document.querySelector('nav a[aria-current=page]')?.closest('details[data-fold]'));
  try {
    let view;
    if (page === 'player') {
      const preview = playoutPlayer(await api('/channels'));
      view = {node: el('div', {className: 'stack'}, heading('Плеер'), preview.node), dispose: preview.dispose};
    } else if (page.startsWith('channel/')) view = await channelPage(decodeURIComponent(page.slice(8)), render);
    else if (page.startsWith('schedule/')) view = await scheduleView(decodeURIComponent(page.slice(9)));
    else if (page === 'schedule') {
      const channels = await api('/channels');
      view = {node: el('div', {className: 'stack'}, heading('Расписание'),
        card(channels.length ? channels.map(channel => el('a', {href: '#schedule/' + encodeURIComponent(channel.id)}, channel.name))
          : el('p', {className: 'empty'}, 'ТВ-каналов пока нет')))};
    } else if (page === 'overview') view = await overview();
    else if (page === 'audit') { view = await auditView(); view.node.insertBefore(auditTabs('audit'), view.node.children[1]); }
    else if (page === 'audit/health' || page === 'health') view = await healthView();
    else if (page === 'audit/incidents') view = await incidentsView();
    else if (page === 'audit/broken') view = await brokenView();
    else if (page === 'audit/collect') view = await collectView();
    else if (page === 'stalker' || page.startsWith('stalker/')) view = await stalkerView(page);
    else if (page === 'epg' || page.startsWith('epg/')) view = await epgView(page);
    else if (['playlists/users', 'playlists/channels', 'playlists/portals', 'playlists/session'].includes(page))
      view = await playlistView(page.split('/')[1]);
    else if (page === 'catalog') view = await catalogView();
    else if (page === 'series') view = await seriesView();
    else if (page === 'franchises') view = await franchisesView();
    else if (page === 'journal') view = await journalView();
    else if (page === 'broken') view = await brokenView();
    else if (page === 'subscribers') view = await subscriberView();
    else if (page === 'settings') view = await settingsView();
    else if (page === 'news') view = await newsView();
    else if (page === 'cinemas') {
      const viewers = await viewersCard();
      view = {node: el('div', {className: 'stack'}, heading('Плейлист кинозалов'), viewers.node), dispose: viewers.dispose};
    } else if (page === 'tvsettings') view = await tvSettingsView();
    else if (page === 'server') view = await serverView();
    else if (page === 'notices') view = await noticesView();
    else if (page === 'appnews') view = await appNewsView();
    else if (page === 'feedback') view = await feedbackView();
    else if (page === 'logs') view = await logsView();
    else view = await channelView();
    if (marker !== generation) {
      view.dispose?.();
      return;
    }
    cleanup = view.dispose || (() => {});
    main.replaceChildren(view.node);
    view.mount?.();
  } catch (error) {
    if (marker === generation) main.replaceChildren(card(el('p', {className: 'bad', role: 'alert'}, error.message),
      bar(action('Обновить', render))));
  } finally {
    if (marker === generation) main.removeAttribute('aria-busy');
  }
}

async function refreshSidebar() {
  try {
    const [channels, info] = await Promise.all([api('/channels'), api('/catalog/info')]);
    const running = channels.filter(item => ['playing', 'starting'].includes(item.state));
    const box = document.querySelector('#running-list');
    box.replaceChildren(...running.map(item => {
      const link = el('a', {href: '/admin/#channel/' + encodeURIComponent(item.id)}, dot(item.state), item.name);
      if (location.hash === '#channel/' + encodeURIComponent(item.id)) link.setAttribute('aria-current', 'page');
      return link;
    }));
    document.querySelector('#running-nav').hidden = !running.length;
    document.querySelector('#running-title').textContent = 'Запущенные каналы (' + running.length + ')';
    if (box.querySelector('[aria-current]')) { document.querySelector('#running-nav').open = true; openGroup(document.querySelector('#cinema-nav')); }
    const scan = document.querySelector('#scan-dot');
    scan.className = 'dot ' + ({running: 'run', done: 'done', error: 'err', cancelled: 'warn'}[info.scan.status] || '');
    scan.title = {running: 'Сканирование идёт', done: 'Сканирование завершено', error: 'Ошибка сканирования', cancelled: 'Остановлено'}[info.scan.status] || 'Сканирование не запущено';
  } catch { /* панель сама покажет ошибку на странице */ }
}

api('/session').then(session => {
  setCsrf(session.csrf);
  window.addEventListener('hashchange', () => { window.scrollTo(0, 0); render(); refreshSidebar(); });
  refreshSidebar();
  setInterval(refreshSidebar, 8000);
  document.querySelector('#logout').addEventListener('click', async () => {
    try { await api('/logout', 'POST'); location.assign('/admin/'); }
    catch (error) { tell(error.message, true); }
  });
  return render();
}).catch(error => tell(error.message, true));

startPulse();
