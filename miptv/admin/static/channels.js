import {compositionBox, filmIntoSeriesBox, franchiseBox, seriesAddBox} from './series.js';
import {epgAutoCard, listChannelBox} from './epgimport.js';
import {action, api, bar, card, check, copy, displayTime, el, field, form, grid, select, states, submit, table, tell, upload} from './common.js';

const keysOfRules = ['min_year', 'max_year', 'min_minutes', 'max_minutes', 'min_rating', 'max_rating'];
export const channelPath = id => '/channels/' + encodeURIComponent(id);
const controlLabels = {start: 'Старт', stop: 'Стоп', restart: 'Перезапуск'};
const stateDot = state => state === 'playing' ? 'on' : state === 'starting' ? 'ready' : state === 'error' ? 'err' : '';
const put = (box, ...kids) => box.replaceChildren(...kids.flat(Infinity).filter(Boolean));
export const dot = state => el('span', {className: 'dot ' + stateDot(state)});

const LEGACY = 'Мировое кино';
const categoryNames = (info, rules) => [...new Set([LEGACY, ...(info.categories || []).map(c => c.name), ...(rules.categories || [])])];

// Список MAC для выбора в канале: занятые другими каналами не показываются, чтобы случайно не выбрать повторно.
// «MAC 2 · логин · 59:41:49:…» — номер, логин (если есть) и сам MAC-адрес.
export const macLabel = (devices, found) => ['MAC ' + (devices.indexOf(found) + 1), found.login || null, found.mac].filter(Boolean).join(' · ');

// Состояние служебных MAC с сервера: кто сейчас ими пользуется и какой отдан сканеру.
export const loadMacState = () => api('/settings/devices-status').catch(() => []);

export function deviceChoices(devices, channels, item = {}, statuses = []) {
  const same = (a, b) => a && b && String(a).toLowerCase() === String(b).toLowerCase();
  const keyOf = found => found.login || found.mac;
  const takenBy = found => channels.find(row => row.id !== item.id && row.rules?.device
    && (same(row.rules.device, found.login) || same(row.rules.device, found.mac)));
  const listed = devices.filter(found => found.mac);
  const stateOf = found => statuses.find(row => same(row.mac, found.mac)) || {};
  const scanReserved = found => listed.length > 1 && stateOf(found).scan;
  // кто сейчас реально берёт фильмы с этого MAC (в том числе канал с автовыбором), кроме самого редактируемого канала
  const runningBy = found => (stateOf(found).using || []).filter(name => name !== item.name && name !== 'сканирование каталога');
  const blocked = found => scanReserved(found) || takenBy(found) || runningBy(found).length;
  return {
    // занятые показываются, но выбрать их нельзя
    options: [['', 'Авто (любой свободный MAC, кроме сканера)'], ...listed.map(found => {
      const owner = takenBy(found), running = runningBy(found);
      if (scanReserved(found)) return [keyOf(found), macLabel(devices, found) + ' — занят сканером каталога', true];
      if (owner) return [keyOf(found), macLabel(devices, found) + ' — закреплён за каналом «' + owner.name + '»', true];
      if (running.length) return [keyOf(found), macLabel(devices, found) + ' — сейчас занят каналом «' + running.join('», «') + '»', true];
      if (same(item.rules?.device, found.login) || same(item.rules?.device, found.mac)) return [keyOf(found), macLabel(devices, found) + ' — закреплён за этим каналом'];
      return [keyOf(found), macLabel(devices, found) + ' — свободен'];
    })],
    busy: listed.filter(blocked).length,
  };
}

// Собирает поля формы канала в объект для API.
export function collectChannel(data, item = {}) {
  const fields = Object.fromEntries(data);
  fields.slug = (fields.slug || '').trim();
  fields.epg_id = (fields.epg_id || '').trim();
  fields.id = item.id || fields.slug || 'preview';
  fields.name = fields.name || 'preview';
  fields.mode = 'film_library';
  fields.position = Number(fields.position || 0);
  fields.genres = data.getAll('genres').map(Number);
  fields.shuffle = data.has('shuffle');
  fields.allow_adult = data.has('allow_adult');
  fields.manual_only = data.has('manual_only');
  fields.categories = data.getAll('categories');
  fields.no_repeat_days = Number(fields.no_repeat_days || 0);
  keysOfRules.forEach(key => { fields[key] = data.get(key) ? Number(data.get(key)) : null; });
  return fields;
}

// На каком сервере идёт тяжёлая часть эфира (чтение фильма и звук): «Оператор» или «Сталкер» — с текущей загрузкой.
const serverLine = (name, s) => s ? s.title + ' — процессор занят ' + (s.percent ?? '?') + '%' + (s.cores ? ' из ' + s.cores + ' ядер' : '')
  + ' · каналов идёт: ' + s.channels + (name === 'stalker' ? (s.ready ? ' · нашим можно до ' + (s.limit_cores || 6) + ' ядер' + (s.failing?.length ? ' · ' + s.failing.length + ' не запустились' : '') : ' · не подключён') : '') : name;

export function serverPick(current) {
  const pick = el('select', {name: 'server'}, el('option', {value: 'operator', selected: current === 'operator'}, 'Оператор'),
    el('option', {value: 'stalker', selected: current === 'stalker'}, 'Сталкер'));
  const note = el('p', {className: 'muted'}, 'Тяжёлая часть эфира (чтение фильма и звук) идёт на выбранном сервере; поток и ссылки для Flussonic не меняются. Смена сервера у идущего канала — без остановки: текущий фильм продолжится с того же места.');
  api('/servers').then(data => {
    for (const option of pick.options) {
      const info = data[option.value];
      option.textContent = serverLine(option.value, info);
      option.disabled = option.value === 'stalker' && !info?.ready && current !== 'stalker';
    }
  }).catch(() => {});
  return el('div', {className: 'device-pick'}, el('label', {}, 'Сервер эфира', pick), note);
}

// Форма настроек канала: название, идентификатор, жанры, годы, рейтинг, длительность, служебный вход
// и живой счётчик «подходит фильмов».
export function channelForm(item, {info, deviceOptions, busyMacs = 0, saved, closed, ownFilms = true}) {
  const rules = item.rules || {};
  const own = !!rules.franchise;   // канал со своим списком фильмов: без отбора по жанрам/рейтингу, только порядок и источники
  const counter = el('p', {className: 'match', role: 'status'}, 'Считаю подходящие фильмы…');
  let wait, request = 0;
  const node = form(async data => {
    const fields = collectChannel(data, item);
    await api(item.id ? channelPath(item.id) : '/channels', item.id ? 'PUT' : 'POST', fields);
    tell('Канал сохранён');
    await saved?.();
  },
  el('p', {className: 'muted'}, 'Как собрать канал: «все жанры с рейтингом 8+» — не выбирайте жанры и поставьте «Рейтинг от» 8. «Только свои фильмы» — канал из вручную добавленных фильмов (добавляются на странице «Расписание»).'),
  serverPick(rules.server || 'operator'),
  el('div', {className: 'device-pick'},
    select('Какой MAC (служебный вход в портал) берёт фильмы для этого канала', 'device', deviceOptions, rules.device || ''),
    el('p', {className: 'muted'}, '«Авто» — канал берёт любой свободный MAC на время фильма. Если выбрать конкретный, он закрепляется только за этим каналом: другим каналам он станет недоступен. Сменить MAC можно в любой момент без остановки канала — текущий фильм доиграет на старом, следующий возьмёт новый' +
      (busyMacs ? ' (MAC, занятых другими каналами, в списке серые: ' + busyMacs + ')' : '') + '.')),
  grid(
    field('Идентификатор (латиницей; из него адреса потока и EPG)', 'slug', item.slug || item.id, {required: true, pattern: '[a-z0-9][a-z0-9_-]*', maxlength: 64}),
    field('Короткий ID для EPG (tvg-id в плейлисте и EPG)', 'epg_id', item.epg_id || '', {pattern: '[a-z0-9][a-z0-9_-]*', maxlength: 64, placeholder: 'если пусто — равен идентификатору'}),
    field('Название канала', 'name', item.name, {required: true, maxlength: 120}),
    field('Место в плейлисте (чем меньше число, тем выше)', 'position', item.position ?? 0, {type: 'number', min: 0, max: 99999, required: true}),
    select('Режим', 'mode', [['film_library', 'Кинокаталог']], 'film_library'),
  ),
  el('p', {className: 'muted'}, item.id ? 'Идентификатор можно менять в любой момент — канал не останавливается, эфир идёт без обрыва; новые ссылки появятся на этой странице, а EPG пересоберётся сам. ' : '',
    'Место в плейлисте: каналы идут по возрастанию числа. Канал с числом 10 стоит выше канала с 70. Удобно ставить 10, 20, 30…: между ними потом легко вставить новый канал, а «1» — самый первый.'),
  el('details', {open: !own, className: 'filters'}, el('summary', {}, own ? 'Отбор фильмов по правилам (для канала со своим списком не нужен — раскройте, если хотите добавить и автоотбор)' : 'Отбор фильмов по правилам'),
  el('fieldset', {className: 'category-pick'}, el('legend', {}, 'Категория портала (откуда берутся фильмы)'),
    el('div', {className: 'category-list'}, categoryNames(info, rules).map(name => {
      const count = info.categories?.find(c => c.name === name)?.films;
      return el('label', {}, el('input', {type: 'checkbox', name: 'categories', value: name, checked: (rules.categories ?? [LEGACY]).includes(name)}),
        name + (count !== undefined ? ' · ' + count + ' фильмов' : name.startsWith('Сериал: ') ? ' · сериал (серии добавлены при создании канала)' : ' · не сканировалась'));
    })),
    el('p', {className: 'muted'}, 'Отметьте одну или несколько. Если не отмечено ничего — берутся все категории. Украинское кино и мировое — разные категории: жанры «Драма» и «Комедия» есть в обеих, поэтому категория задаёт, из какого именно кино собирается канал.')),
  select('Жанры (Ctrl — несколько; если не выбрать, берутся все)', 'genres', info.genres.map(genre => [String(genre.id), genre.name]), (rules.genres || []).map(String), true),
  grid(
    field('Рейтинг от (IMDb, 0–10)', 'min_rating', rules.min_rating, {type: 'number', min: 0, max: 10, step: '0.1', placeholder: 'например 8'}),
    field('Рейтинг до', 'max_rating', rules.max_rating, {type: 'number', min: 0, max: 10, step: '0.1', placeholder: '10'}),
    field('Год от', 'min_year', rules.min_year, {type: 'number', min: 1880}),
    field('Год до', 'max_year', rules.max_year, {type: 'number', min: 1880}),
    field('Длительность от, мин', 'min_minutes', rules.min_minutes, {type: 'number', min: 1}),
    field('Длительность до, мин', 'max_minutes', rules.max_minutes, {type: 'number', min: 1}),
  ),
  bar(el('span', {className: 'muted'}, 'Быстро по рейтингу:'), ...[['7+', 7], ['8+', 8], ['9+', 9], ['любой', '']].map(([title, value]) =>
    el('button', {type: 'button', onclick: () => {
      node.elements.min_rating.value = value;
      node.elements.max_rating.value = '';
      node.dispatchEvent(new Event('input'));
    }}, title)))),
  counter,
  bar(check(own ? 'Перемешивать (каждый фильм раз за круг; не отмечено — строго по порядку списка, по кругу)' : 'Перемешивать', 'shuffle', own ? !rules.sequential : (rules.shuffle ?? true)),
    check('Разрешить жанр «Эротика»', 'allow_adult', rules.allow_adult),
    check('Только свои фильмы (без отбора по жанрам)', 'manual_only', own || rules.manual_only)),
  bar(submit(), closed ? action('Закрыть', closed) : null));
  const recount = event => {
    if (event?.target && !event.target.name) return;   // поля блока EPG внутри формы пересчёт не запускают
    clearTimeout(wait);
    wait = setTimeout(async () => {
      const mine = ++request;
      try {
        const result = await api('/channels/matching', 'POST', collectChannel(new FormData(node), item));
        if (mine === request) counter.textContent = 'Подходит фильмов: ' + result.films + ' (≈ ' + result.hours + ' ч эфира)';
      } catch (error) { if (mine === request) counter.textContent = error.message; }
    }, 350);
  };
  node.addEventListener('keydown', event => { if (event.key === 'Enter' && event.target.tagName === 'INPUT' && !event.target.name) event.preventDefault(); });
  node.addEventListener('input', recount);
  node.addEventListener('change', recount);
  recount();
  const logoBox = item.id ? logoCard(item) : null;
  // Всё для канала — в одном месте: настройки, свои фильмы (добавить по названию/актёру/году) и источники EPG
  const own_films = item.id && own && ownFilms ? el('details', {open: true, className: 'filters'}, el('summary', {}, 'Свои фильмы: добавить в список канала'),
    franchiseBox({channel: item, onAdded: async () => { tell('Фильмы добавлены в канал'); recount(); }}).node) : null;
  // Добавить фильмы списком (от Claude, с сайта, из файла) в ЛЮБОЙ канал: в начало, в конец или вперемешку; и перемешать весь список
  const listPart = item.id ? listChannelBox({channel: item.id, onDone: async () => recount()}) : null;
  const listBlock = item.id ? el('details', {open: true, className: 'filters'}, el('summary', {}, 'Добавить фильмы списком (в начало, в конец или вперемешку)'),
    listPart.node,
    bar(action('Перемешать весь список', async () => {
      const done = await api('/channels/' + encodeURIComponent(item.id) + '/shuffle-list', 'POST');
      const note = done.manual ? 'Список перемешан: новый порядок сохранён.' : 'Канал теперь играет вперемешку (каждый круг в новом порядке).';
      tell(note + ' EPG пересоберётся через 2–3 минуты.');
      recount();
      await listPart.showOrder([], note);
    }))) : null;
  const sources = item.id ? epgAutoCard(item) : null;
  const composition = item.id ? compositionBox({channel: item, onChanged: async () => recount()}).node : null;
  // у канала из сериалов состав (сезоны по порядку) — сразу сверху: там чаще всего нужно убрать лишний сезон или сериал
  return isSeriesChannel(item)
    ? card(el('h2', {}, 'Настройки канала'), composition, node, logoBox, own_films, listBlock, sources)
    : card(el('h2', {}, item.id ? 'Настройки канала' : 'Новый канал'), node, logoBox, composition, own_films, listBlock, sources);
}

// Логотип канала для плейлиста: готовый ShowTime по названию или свой файл с компьютера (хранится на сервере).
function logoCard(item) {
  const picture = el('img', {className: 'logo-preview', alt: 'Логотип канала', width: 96, height: 96, hidden: true});
  const note = el('span', {className: 'muted', role: 'status'});
  const refresh = async () => {
    const info = await api('/channels/' + encodeURIComponent(item.id) + '/logo');
    picture.hidden = !info.url;
    if (info.url) picture.src = info.url + '?t=' + Date.now();
    note.textContent = info.url ? (info.own ? 'Свой логотип' : 'Готовый логотип по названию') : 'Логотипа нет — загрузите файл';
  };
  const file = el('input', {type: 'file', accept: 'image/png,image/jpeg,image/webp', hidden: true});
  file.addEventListener('change', async () => {
    if (!file.files[0]) return;
    try { await upload('/channels/' + encodeURIComponent(item.id) + '/logo', file.files[0]); tell('Логотип загружен и уже в плейлисте'); await refresh(); }
    catch (error) { tell(error.message, true); }
    file.value = '';
  });
  refresh().catch(() => {});
  return el('section', {className: 'stack'}, el('h3', {}, 'Логотип в плейлисте'),
    bar(picture, action('Загрузить с компьютера', () => file.click()),
      action('Вернуть готовый', async () => { await api('/channels/' + encodeURIComponent(item.id) + '/logo', 'DELETE'); tell('Возвращён готовый логотип'); await refresh(); }),
      note), file);
}

// Страница одного канала: плеер, что идёт сейчас, программа, какой служебный MAC используется, настройки.
const isSeriesChannel = item => !!item.rules?.sequential && !item.rules?.franchise && (item.rules.categories || []).length > 0 &&
  item.rules.categories.every(name => name.startsWith('Сериал: '));

export async function channelPage(id, reload) {
  const [channels, info, settings] = await Promise.all([api('/channels'), api('/catalog/info'), api('/settings')]);
  let item = channels.find(row => row.id === id);
  if (!item) throw new Error('Канал не найден');
  const devices = JSON.parse(settings.SERVICE_DEVICES || '[]');
  const deviceName = found => macLabel(devices, found);
  const choices = deviceChoices(devices, channels, item, await loadMacState());
  const macOwner = mac => devices.find(found => String(found.mac).toLowerCase() === String(mac).toLowerCase());

  const video = el('video', {controls: true, playsinline: true, preload: 'none'});
  const signal = el('p', {role: 'status', className: 'muted'}, 'Нажмите «Старт», если канал остановлен');
  const nowBox = el('div', {className: 'now'});
  const deviceBox = el('p', {className: 'muted'});
  const matchBox = el('p', {className: 'muted'});
  const guide = el('div', {});
  const logs = el('div', {});
  const head = el('div', {className: 'channel-head'});
  let player, retryTimer;
  const resetVideo = () => {
    player?.destroy();
    player = null;
    video.removeAttribute('src');
    video.load();
  };
  // Эфир идёт на сервере, а в панели «Подключение…» висело вечно: событие playing не приходило, если браузер не давал
  // включить звук сам (автозапуск), или вкладка была скрыта. Теперь пробуем без звука и честно пишем, что происходит.
  const startPlayback = () => video.play().catch(() => {
    video.muted = true;
    video.play().then(() => { signal.className = 'good'; signal.textContent = 'Идёт эфир (звук выключен — включите на плеере)'; })
      .catch(() => { signal.className = 'muted'; signal.textContent = 'Эфир идёт, нажмите ▶ на плеере (браузер не запускает видео сам)'; });
  });
  let lastTime = -1, frozenFor = 0;
  const watchProgress = setInterval(() => {
    if (!video.isConnected) { clearInterval(watchProgress); return; }
    if (video.paused || !video.src && !player) return;
    if (Math.abs(video.currentTime - lastTime) < 0.05) {
      frozenFor += 3;
      if (frozenFor >= 21) { frozenFor = 0; signal.className = 'bad'; signal.textContent = 'Картинка встала — подключаюсь заново…'; attach(); }
    } else { frozenFor = 0; if (signal.textContent.startsWith('Подключение') || signal.textContent.startsWith('Картинка')) { signal.className = 'good'; signal.textContent = 'Идёт эфир'; } }
    lastTime = video.currentTime;
  }, 3000);
  const attach = () => {
    resetVideo();
    const url = '/admin/stream/' + encodeURIComponent(id) + '/index.m3u8';
    signal.className = 'muted';
    signal.textContent = 'Подключение…';
    const retry = () => {
      signal.className = 'bad';
      signal.textContent = 'Нет сигнала (канал остановлен или ещё готовит фильм) — пробую снова…';
      clearTimeout(retryTimer);
      retryTimer = setTimeout(() => { if (item.state !== 'stopped') attach(); }, 5000);
    };
    if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.src = url;
      startPlayback();
    } else if (window.Hls?.isSupported()) {
      player = new window.Hls();
      player.on(window.Hls.Events.MANIFEST_PARSED, () => startPlayback());
      player.on(window.Hls.Events.ERROR, (_, event) => { if (event.fatal) retry(); });
      player.loadSource(url);
      player.attachMedia(video);
    } else { signal.className = 'bad'; signal.textContent = 'Браузер не поддерживает HLS'; }
  };
  video.addEventListener('playing', () => { signal.className = 'good'; signal.textContent = 'Идёт эфир'; clearTimeout(retryTimer); });
  video.addEventListener('error', () => { clearTimeout(retryTimer); retryTimer = setTimeout(attach, 5000); });

  function paintStatus() {
    const minutes = Math.ceil((item.seconds_left || 0) / 60);
    put(nowBox,
      el('h2', {}, el('span', {}, dot(item.state)), states[item.state] || item.state),
      item.current ? el('p', {}, el('strong', {}, 'Сейчас: '), item.current, ' · осталось ' + minutes + ' мин') : el('p', {className: 'muted'}, 'Сейчас ничего не идёт'),
      item.next ? el('p', {className: 'muted'}, 'Далее: ' + item.next) : null,
      item.error ? el('p', {className: 'bad'}, item.error) : null);
    const wanted = item.rules?.device;
    const used = item.device_mac ? macOwner(item.device_mac) : null;
    put(deviceBox,el('strong', {}, 'Какой MAC используется: '),
      item.device_mac ? (used ? deviceName(used) : item.device_mac) + (wanted ? ' (закреплён за каналом)' : ' (выбран автоматически)')
        : (wanted ? 'закреплён ' + (macOwner(wanted) || devices.find(found => found.login === wanted) ? deviceName(macOwner(wanted) || devices.find(found => found.login === wanted)) : wanted) + ' · сейчас не занят' : 'авто · сейчас не занят (MAC берётся на время фильма)'));
  }
  async function paintMatch() {
    try {
      const found = await api(channelPath(id) + '/matching');
      matchBox.textContent = 'Подходит фильмов: ' + found.films + ' (≈ ' + found.hours + ' ч эфира)';
    } catch { matchBox.textContent = ''; }
  }
  const times = value => new Date(value * 1000).toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'});
  async function paintGuide() {
    const {now, items} = await api(channelPath(id) + '/programme');
    const current = items.filter(row => row.state === 'playing' && row.starts <= now && row.ends > now);
    const future = items.filter(row => row.state === 'queued').slice(0, 40);
    const past = items.filter(row => row.state === 'played').slice(-6).reverse();
    const line = (row, mark) => el('article', {className: mark}, el('time', {className: 'muted'}, times(row.starts) + '–' + times(row.ends)),
      el('div', {}, el('strong', {}, row.title + (row.year ? ' (' + row.year + ')' : '')),
        row.genres ? el('div', {className: 'muted'}, row.genres) : null));
    put(guide,
      el('h3', {}, '▶ Сейчас'), current.length ? current.map(row => line(row, 'now')) : el('p', {className: 'muted'}, 'Нет данных'),
      el('h3', {}, 'Дальше по расписанию (' + future.length + ')'), future.length ? future.map(row => line(row)) : el('p', {className: 'muted'}, 'Очередь пуста — откройте «Расписание» и нажмите «Заполнить автоматически»'),
      past.length ? [el('h3', {}, 'Уже показали'), ...past.map(row => line(row, 'past'))] : null);
  }
  // --- Ссылки: поток и EPG ---
  const linkBox = el('div', {className: 'stack'});
  const row = (title, value, hint) => el('div', {className: 'link-row'}, el('strong', {}, title),
    el('input', {readOnly: true, value, onfocus: event => event.target.select()}), action('Копировать', () => copy(value)), hint ? el('span', {className: 'muted'}, hint) : null);
  async function paintLinks() {
    const [links, epg] = await Promise.all([api(channelPath(id) + '/links'), api('/epg/info')]);
    const abs = path => location.origin + path;
    const when = value => value ? new Date(value * 1000).toLocaleString('ru-RU', {weekday: 'long', day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit'}) : 'ещё не собирался';
    put(linkBox,
      links.stream ? row('Поток канала (для VLC и проверки)', abs(links.stream)) : el('p', {className: 'bad'}, 'Секрет выходного потока не задан: Настройки → «Секрет выходного HLS» → «Сменить секрет HLS».'),
      row('EPG этого канала (XML)', abs(links.epg_xml)), row('EPG этого канала (XML.GZ)', abs(links.epg_gz)),
      row('EPG всех запущенных каналов (XML)', abs(links.epg_all_xml)), row('EPG всех запущенных (XML.GZ)', abs(links.epg_all_gz)),
      el('p', {className: 'muted'}, 'EPG на 14 дней вперёд. Обновлён: ' + when(epg.built_at) + '. Следующее автоматическое обновление: ' + when(epg.next_at) +
        ' (' + epg.rule + '). Идентификатор в ссылках: ' + links.slug + ' · EPG-id: ' + links.epg_id + '. Плейлист со всеми запущенными каналами и токенами для зрителей — на странице «ТВ-каналы».'),
      bar(action('Обновить EPG сейчас', async () => { await api('/epg/rebuild', 'POST'); tell('EPG пересобран'); await paintLinks(); })));
  }
  // --- Фильмы канала (весь список), свои фильмы, перенос из другого канала ---
  const poolBox = el('div', {className: 'stack'});
  let poolOffset = 0, poolQuery = '';
  const poolSearch = el('input', {type: 'search', placeholder: 'Поиск по названию среди фильмов канала', style: 'min-width:18rem'});
  poolSearch.addEventListener('input', () => { poolQuery = poolSearch.value.trim(); poolOffset = 0; paintPool().catch(error => tell(error.message, true)); });
  async function paintPool() {
    const found = await api(channelPath(id) + '/pool?' + new URLSearchParams({q: poolQuery, offset: poolOffset, limit: 100}));
    const previous = action('Назад', async () => { poolOffset -= 100; await paintPool(); });
    const next = action('Дальше', async () => { poolOffset += 100; await paintPool(); });
    previous.disabled = poolOffset === 0;
    next.disabled = poolOffset + 100 >= found.total;
    put(poolBox, el('p', {className: 'muted'}, 'Фильмов в канале: ' + found.total + (poolQuery ? ' (по поиску)' : '') + (found.ordered
        ? '. Идут строго по порядку (№ — место в эфире), после последнего снова первый. Порядок меняется в «Расписание» → «Порядок эфира».'
        : '. Идут по очереди без повторов, пока не покажут все; потом новый круг (в списке — по алфавиту).')),
      found.items.length ? table([found.ordered ? '№ / Фильм' : 'Фильм', 'Год', 'Жанры', 'Рейтинг', 'Мин', ''], found.items.map(film => [
        (found.ordered ? film.n + '. ' : '') + film.title + (film.extra ? ' · свой' : ''), String(film.year ?? '—'), film.genres || '—',
        String(film.rating_imdb || film.rating_kp || '—'), film.minutes ? String(Math.round(film.minutes)) : '—',
        action('Убрать из канала', async () => removeFromChannel({film_ids: [film.id]}, `«${film.title}»`))])) : el('p', {className: 'muted'}, 'Фильмов нет'),
      bar(previous, el('span', {}, 'Страница ' + (poolOffset / 100 + 1)), next));
  }
  // --- Убрать из канала сразу: фильм, сезон или сериал целиком; идущий в эфире прерывается и эфир идёт дальше ---
  const seasonsBox = el('div', {className: 'stack'});
  async function removeFromChannel(body, what) {
    if (!window.confirm(`Убрать ${what} из канала «${id}»? Из очереди и EPG пропадёт сразу; если это идёт в эфире сейчас, эфир перейдёт к следующему. Вернуть можно ниже, в блоке «Убранные из канала».`)) return;
    const done = await api(channelPath(id) + '/remove', 'POST', body);
    tell(`Убрано из канала: ${done.removed}. EPG обновится через 2–3 минуты — потом обновите плейлист в плеере.`);
    await Promise.all([paintPool(), paintSeasons()]);
  }
  async function paintSeasons() {
    const [info, gone] = await Promise.all([api(channelPath(id) + '/seasons'), api(channelPath(id) + '/excluded')]);
    const groups = new Map();
    for (const row of info.seasons) {
      const key = row.series;
      if (!groups.has(key)) groups.set(key, {title: row.title, series: key, rows: []});
      groups.get(key).rows.push(row);
    }
    const shows = [...groups.values()].map(group => {
      const years = group.rows.map(row => row.year).filter(Boolean);
      const label = group.title + (years.length ? ' · ' + Math.min(...years) + (Math.max(...years) !== Math.min(...years) ? '–' + Math.max(...years) : '') : '');
      return el('div', {className: 'stack'},
        bar(el('strong', {}, label), action('Убрать сериал целиком', async () => removeFromChannel({series: group.series}, `сериал «${label}»`))),
        ...group.rows.map(row => bar(el('span', {}, `Сезон ${row.season ?? '—'} · ${row.episodes} серий${row.year ? ' · ' + row.year : ''}`),
          action('Убрать сезон', async () => removeFromChannel({series: group.series, season: row.season}, `«${group.title}», сезон ${row.season}`)))));
    });
    put(seasonsBox,
      shows.length ? el('div', {className: 'stack'}, el('h3', {}, 'Сериалы и сезоны в этом канале'), ...shows) : null,
      gone.length ? el('div', {className: 'stack'}, el('h3', {}, 'Убранные из канала'),
        el('p', {className: 'muted'}, 'Эти фильмы не вернутся сами, даже если подходят под правила. Нажмите «Вернуть», чтобы канал снова их брал.'),
        ...gone.map(film => bar(el('span', {}, film.title + (film.year ? ' (' + film.year + ')' : '')),
          action('Вернуть', async () => { await api(channelPath(id) + '/restore', 'POST', {film_ids: [film.id]}); tell('Возвращено'); await Promise.all([paintPool(), paintSeasons()]); })))) : null);
  }
  const importSelect = el('select', {}, el('option', {value: ''}, 'Выберите канал-источник'), ...channels.filter(row => row.id !== id).map(row => el('option', {value: row.id}, row.name)));
  const poolCard = card(el('h2', {}, 'Фильмы канала'),
    bar(el('a', {href: '#schedule/' + encodeURIComponent(id), className: 'button'}, 'Добавить свои фильмы по названию'), importSelect,
      action('Перенести фильмы из этого канала', async () => {
        if (!importSelect.value) throw new Error('Выберите канал-источник');
        const result = await api(channelPath(id) + '/pool', 'POST', {source: importSelect.value});
        tell('Добавлено фильмов: ' + result.added);
        await paintPool();
      }), poolSearch),
    listChannelBox({channel: id, onDone: paintPool}).node,
    bar(action('Перемешать весь список', async () => {
      const done = await api(channelPath(id) + '/shuffle-list', 'POST');
      tell(done.manual ? 'Список перемешан: новый порядок сохранён, EPG пересоберётся через 2–3 минуты.' : 'Канал теперь играет вперемешку (каждый круг в новом порядке).');
      await paintPool();
    })), poolBox, seasonsBox);
  const control = key => action(controlLabels[key], async () => {
    const result = await api(channelPath(id) + '/control/' + key, 'POST');
    item = {...item, ...result};
    paintStatus();
    if (key !== 'stop') setTimeout(attach, 2500); else resetVideo();
  }, key === 'start');
  head.append(el('a', {href: '#channels'}, '← Все каналы'), el('h1', {}, item.name),
    bar(control('start'), control('stop'), control('restart'), el('a', {href: '#schedule/' + encodeURIComponent(id)}, 'Расписание (очередь, добавить фильмы)'),
      action('Журнал', async () => {
        const rows = await api(channelPath(id) + '/logs');
        logs.replaceChildren(card(el('h2', {}, 'Журнал канала'), rows.length ? table(['Время', 'Событие'], rows.map(row => [displayTime(row.at), row.message])) : el('p', {}, 'Записей пока нет')));
        logs.scrollIntoView({behavior: 'smooth'});
      })));
  const settingsCard = channelForm(item, {info, deviceOptions: choices.options, busyMacs: choices.busy, saved: reload, ownFilms: false});
  paintStatus();
  await Promise.all([paintGuide(), paintMatch(), paintLinks(), paintPool(), paintSeasons()]);
  if (item.state !== 'stopped') attach();
  let tick = 0;
  const timer = setInterval(async () => {
    try {
      item = (await api('/channels')).find(row => row.id === id) || item;
      paintStatus();
      if (++tick % 3 === 0) { await paintGuide(); await paintMatch(); }
      if (item.state === 'playing' && !player && !video.src) attach();
    } catch (error) { tell(error.message, true); }
  }, 5000);
  return {node: el('div', {className: 'stack'}, head,
    el('div', {className: 'player channel-layout'},
      card(video, signal, nowBox, deviceBox, matchBox),
      el('aside', {className: 'card programme'}, el('h2', {}, 'Список фильмов (программа)'), guide)),
    card(el('h2', {}, 'Ссылки: поток и EPG'), linkBox), poolCard,
    item.rules?.franchise ? franchiseBox({channel: item, onAdded: async () => { await paintPool(); await paintSeasons(); await paintMatch(); }}).node : null,
    isSeriesChannel(item) ? seriesAddBox({channel: item, onAdded: async () => { await paintPool(); await paintSeasons(); await paintMatch(); }}).node : null,
    isSeriesChannel(item) ? filmIntoSeriesBox({channel: item, onAdded: async () => { await paintPool(); await paintSeasons(); await paintMatch(); }}).node : null, settingsCard, logs),
  dispose() { clearInterval(timer); clearInterval(watchProgress); clearTimeout(retryTimer); resetVideo(); }};
}
