import {COUNTRIES} from './countries.js';
import {action, api, bar, card, check, copy, displayTime, el, field, form, grid,
  select, states, submit, table, tell, upload} from './common.js';

const root = '/playlists/';
const titles = {users: 'Абоненты плейлиста', channels: 'Каналы плейлиста', portals: 'Сериалы', session: 'Подключения сейчас'};
const flags = new Set(['blocked', 'DelDeviceOne', 'hd', 'adult', 'enable_tv_archive', 'hide', 'hide_group']);
const numbers = new Set(['device', 'id_group', 's', 'e', 'catchup_days', 'arc_time']);
const labels = {
  login: 'Логин', fio: 'ФИО', key: 'Ключ', time: 'Срок окончания', device: 'Лимит устройств',
  email: 'E-mail', telegram: 'Telegram', note: 'Заметка', blocked: 'Заблокирован',
  geo_block: 'Геоблокировка', group_hide: 'Скрытая категория', DelDeviceOne: 'Автоотвязка устройства',
  name: 'Название', url: 'URL', group_name: 'Категория', id_group: 'Категория', hd: 'HD', adult: '18+',
  catchup: 'Тип архива', catchup_source: 'URL архива', catchup_days: 'Глубина, дней',
  arc_time: 'Глубина, часов', enable_tv_archive: 'Архив включён', tvg_id: 'ID ЭПГ',
  tvg_logo: 'Логотип канала', group_logo: 'Логотип группы', hide: 'Скрытый канал', hide_group: 'Скрытая группа',
  name_file: 'Имя файла', s: 'Сезон', e: 'Серия', request: 'Запросов', last_mod: 'Обновлён', id: 'ID', playlist: 'Как в плейлисте',
};
const keys = {
  users: ['login', 'fio', 'key', 'time', 'device', 'email', 'telegram', 'note', 'geo_block', 'group_hide', 'DelDeviceOne', 'blocked'],
  channels: ['name', 'url', 'id_group', 'tvg_id', 'tvg_logo', 'group_logo', 'geo_block', 'catchup',
    'catchup_source', 'catchup_days', 'arc_time', 'enable_tv_archive', 'hd', 'adult', 'hide', 'hide_group'],
  portals: ['name', 'name_file', 's', 'e', 'url'],
};
const statusLabels = {active: 'Активен', blocked: 'Заблокирован', expired: 'Истёк'};
const actionLabels = {
  extend: 'Продлить', block: 'Заблокировать', unblock: 'Разблокировать', device: 'Лимит устройств',
  csv: 'Экспорт CSV', hide: 'Скрыть', show: 'Показать', group: 'Сменить группу',
};
const empty = text => el('p', {className: 'empty'}, text);
const badge = (text, kind = '') => el('span', {className: 'badge ' + kind}, text);
const heading = (title, ...actions) => el('div', {className: 'bar spread'}, el('h1', {}, title), bar(actions));
const search = (tableName, data) => api(root + tableName + '/search', 'POST', data);
const dateText = value => value && Number(value) > 0 ? displayTime(value) : '—';
const pageSize = 75;
let dialogId = 0;

export function dialog(title, build) {
  const id = 'dialog-title-' + ++dialogId;
  const node = el('dialog', {'aria-labelledby': id, className: 'card'});
  const close = () => node.close();
  const content = el('section', {className: 'stack'}, build(close, node));
  node.append(headingDialog(title, id, close), content,
    el('p', {className: 'dialog-notice', role: 'status', hidden: true}));
  document.body.append(node);
  node.addEventListener('close', () => node.remove(), {once: true});
  node.showModal();
  return node;
}

function headingDialog(title, id, close) {
  const button = action('×', close);
  button.setAttribute('aria-label', 'Закрыть');
  return el('header', {className: 'bar spread'}, el('h2', {id}, title), button);
}

function confirmAction(title, message, name, save) {
  dialog(title, close => [
    el('p', {}, message),
    form(async data => {
      await save(data.get('confirm'));
      close();
      tell('Готово');
    }, field('Введите «' + name + '»', 'confirm', '', {required: true, autocomplete: 'off', autofocus: true}),
    bar(action('Отмена', close), submit(title))),
  ]);
}

let categoryOptions = [];

function recordField(key, row) {
  const value = row[key];
  if (key === 'id_group' && categoryOptions.length) return select(labels[key], key,
    categoryOptions.some(([id]) => id === String(value)) ? categoryOptions : [[String(value ?? 0), 'Без категории (' + (value ?? 0) + ')'], ...categoryOptions],
    String(value ?? categoryOptions[0][0]));
  if (flags.has(key)) return check(labels[key], key, value ?? key === 'DelDeviceOne');
  if (key === 'group_hide' && categoryList.length) return picker(key, labels[key], categoryList, value,
    {inverted: true, hint: 'Включено — абонент видит категорию. Выключите то, что не нужно показывать.'});
  if (key === 'geo_block') return picker(key, labels[key], COUNTRIES, value,
    {hint: 'Отметьте страны, где ' + (row.login !== undefined ? 'плейлист' : 'канал') + ' НЕ работает.'});
  if (key === 'catchup') return select(labels[key], key,
    [...new Set(['default', 'timeshift', 'flussonic', ...(value ? [value] : [])])].map(item => [item, item]), value || 'default');
  if (key === 'note') return el('label', {}, labels[key], el('textarea', {name: key}, value === 'None' ? '' : value));
  if (key === 'time') return field(labels[key] + ' (Берлин)', key, value?.replace(' ', 'T'),
    {type: 'datetime-local', required: true, step: 1});
  if (numbers.has(key)) return field(labels[key], key, value, {type: 'number', min: key === 'device' ? 1 : 0});
  const options = key === 'login' || key === 'key' ?
    {required: true, minlength: key === 'login' ? 2 : 6, maxlength: key === 'login' ? 29 : 20,
      pattern: '[0-9a-zA-Z_@\\-]+', autocomplete: 'off'} : {};
  if (key === 'key' && row.id) options.readonly = true;
  return field(labels[key], key, value === 'None' ? '' : value, options);
}

function download(csv) {
  const url = URL.createObjectURL(new Blob([csv], {type: 'text/csv;charset=utf-8'}));
  const link = el('a', {href: url, download: 'miptv-subscribers.csv'});
  link.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function bulkResult(title, changes, actionName, save) {
  const fields = values => Object.entries(values).map(([key, value]) => (labels[key] || key) + ' = ' + value).join(' · ');
  dialog(title, close => [
    el('p', {}, 'Выбрано записей: ' + changes.length),
    actionName === 'csv' ? el('p', {}, 'CSV содержит ключи доступа и контакты выбранных абонентов.') : null,
    table(['Запись', 'До', 'После'], changes.map(row => [row.name, fields(row.before) || '—', fields(row.after) || '—'])),
    bar(action('Отмена', close), action('Подтвердить', async () => {
      const result = await save();
      close();
      if (result.csv) download(result.csv);
      tell(result.csv ? 'CSV скачан' : 'Изменено записей: ' + result.changed);
    }, true)),
  ]);
}

function runBulk(tableName, ids, actionName, value, reload) {
  const spec = {ids, action: actionName, value};
  const send = token => api(root + tableName + '/bulk', 'POST', {...spec, token});
  return send('').then(preview => bulkResult(actionLabels[actionName], preview.changes, actionName, async () => {
    const result = await send(preview.token);
    if (!result.csv) await reload();
    return result;
  }));
}

async function browserCheck(row) {
  const {url} = await api(root + 'channels/' + row.id + '/stream-url');
  if (location.protocol === 'https:' && url.startsWith('http:')) {
    return {ok: false, message: 'страница открыта по https, а поток по http — браузер не даёт проверить. Откройте http://адрес-сервера:8950/admin/'};
  }
  const stop = new AbortController();
  const timer = setTimeout(() => stop.abort(), 6000);
  try {
    await fetch(url, {mode: 'no-cors', signal: stop.signal, cache: 'no-store'});
  } catch {
    return {ok: false, reachable: false, message: 'сервер потока не отвечает и вашему браузеру'};
  } finally {
    clearTimeout(timer);
  }
  // Хост отвечает. Узнаём статус через загрузку как стиль: load — ответ 2xx, error — код ошибки (404/403…).
  // Содержимое при этом не исполняется (это не скрипт), токен никуда не уходит кроме самого потока.
  const status = await new Promise(resolve => {
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    link.media = 'not all';
    const done = value => { clearTimeout(wait); link.remove(); resolve(value); };
    const wait = setTimeout(() => done('long'), 6000);
    link.onload = () => done('ok');
    link.onerror = () => done('error');
    link.href = url;
    document.head.append(link);
  });
  if (status === 'error') return {ok: false, reachable: true, message: 'хост отвечает, но поток не отдаётся (ошибка 404/403: канал не запущен или токен не принят)'};
  return {ok: true, reachable: true, message: 'поток отвечает вашему браузеру (живой, токен принят)'};
}

async function checkWholePlaylist(output) {
  const channels = await api(root + 'channels/overview');
  if (!channels.length) { output.replaceChildren(el('p', {className: 'muted'}, 'В базе нет каналов')); return; }
  const results = new Map();
  const order = [];
  const counters = {live: 0, dead: 0, unknown: 0};
  let halted = false, filter = 'dead', finished = false;
  const summary = el('p', {}, '');
  const listing = el('div', {});
  const stopButton = action('Стоп', () => { halted = true; stopButton.disabled = true; summary.textContent = 'Останавливаю…'; });
  const tab = (key, title) => action(title, () => { filter = key; redraw(); });
  const csvButton = action('Скачать CSV', () => {
    const quote = text => '"' + String(text ?? '').replaceAll('"', '""') + '"';
    const lines = ['id;канал;группа;хост;результат;пояснение', ...order.map(item => {
      const found = results.get(item.id);
      return [item.id, quote(item.name), quote(item.group), item.host, found.state === 'live' ? 'открыт' : found.state === 'dead' ? 'закрыт' : 'не проверен', quote(found.message)].join(';');
    })];
    const link = el('a', {href: URL.createObjectURL(new Blob(['\ufeff' + lines.join('\n')], {type: 'text/csv'})), download: 'proverka-kanalov.csv'});
    document.body.append(link);
    link.click();
    link.remove();
  });
  output.replaceChildren(bar(stopButton, tab('dead', 'Закрытые'), tab('live', 'Открытые'), tab('unknown', 'Не проверены'), csvButton), summary, listing);
  const mark = {live: '✅ открыт', dead: '❌ закрыт', unknown: '❔ не проверен'};
  function redraw() {
    const done = counters.live + counters.dead + counters.unknown;
    summary.textContent = (finished ? (halted ? 'Остановлено. ' : 'Готово. ') : 'Идёт проверка… ') + 'Проверено ' + done + ' из ' + channels.length +
      ' · ✅ открыто: ' + counters.live + ' · ❌ закрыто: ' + counters.dead + ' · ❔ не проверено: ' + counters.unknown;
    const shown = order.filter(item => results.get(item.id).state === filter).reverse();
    listing.replaceChildren(...[table(['Канал', 'Группа', 'Статус', 'Пояснение'], shown.slice(0, 200).map(item => [
      item.name, item.group, mark[filter], results.get(item.id).message])),
    shown.length > 200 ? el('p', {className: 'muted'}, 'Показаны последние 200 из ' + shown.length + ', полный список — в CSV.') : null].filter(Boolean));
  }
  const hostMode = new Map();      // хост → 'server' | 'browser' (узнаём на первом же канале хоста)
  const learning = new Map();
  let serverBusy = 0;
  const viaServer = async item => {
    while (serverBusy >= 2 && !halted) await new Promise(resolve => setTimeout(resolve, 100));
    serverBusy += 1;
    try {
      for (let attempt = 0; attempt < 40 && !halted; attempt += 1) {
        const result = await api(root + 'channels/' + item.id + '/probe', 'POST');
        if (/Уже выполняются/.test(result.message)) { await new Promise(resolve => setTimeout(resolve, 300)); continue; }
        return result;
      }
    } finally { serverBusy -= 1; }
    return {ok: false, busy: true, message: 'сервер занят, канал не проверен'};
  };
  async function checkOnce(item) {
    if (!item.host) return ['unknown', 'у канала нет адреса'];
    if (!hostMode.has(item.host)) {
      const mine = !learning.has(item.host);
      if (mine) learning.set(item.host, (async () => {
        const result = await viaServer(item);
        hostMode.set(item.host, result.ok || /HTTP \d/.test(result.message) ? 'server' : 'browser');
        return result;
      })());
      const first = await learning.get(item.host);
      if (mine && hostMode.get(item.host) === 'server') return [first.busy ? 'unknown' : first.ok ? 'live' : 'dead', first.message];
    }
    if (hostMode.get(item.host) === 'server') {
      const result = await viaServer(item);
      return [result.busy ? 'unknown' : result.ok ? 'live' : 'dead', result.message];
    }
    const mine = await browserCheck(item);
    return [mine.ok ? 'live' : 'dead', mine.message];
  }
  // Часть потоков стартует по запросу и отвечает не сразу: «закрыт» с первого раза — ждём 3 секунды и спрашиваем ещё раз.
  async function checkOne(item) {
    const first = await checkOnce(item);
    if (first[0] !== 'dead' || halted) return first;
    await new Promise(resolve => setTimeout(resolve, 3000));
    if (halted) return ['unknown', first[1]];
    const second = await checkOnce(item);
    return second[0] === 'dead' ? ['dead', second[1] + ' (проверено дважды с паузой 3 с)'] : second;
  }
  const queue = [...channels];
  const timer = setInterval(() => { if (!output.isConnected) halted = true; else redraw(); }, 700);
  const worker = async () => {
    while (queue.length && !halted) {
      const item = queue.shift();
      let state = 'unknown', message = '';
      try { [state, message] = await checkOne(item); } catch (error) { message = error.message; }
      if (halted && state === 'unknown') { queue.unshift(item); break; }
      results.set(item.id, {state, message});
      order.push(item);
      counters[state] += 1;
    }
  };
  await Promise.all(Array.from({length: 6}, worker));
  clearInterval(timer);
  finished = true;
  stopButton.disabled = true;
  redraw();
}

async function previewStream(row) {
  let url;
  const tokenized = await api(root + 'channels/' + row.id + '/stream-url');
  try {
    url = new URL(tokenized.url);
    if (!['https:', 'http:'].includes(url.protocol) || url.username || url.password) throw new Error();
  } catch {
    throw new Error('Для просмотра нужен адрес HTTP(S) без логина и пароля');
  }
  let playback;
  const video = el('video', {controls: true, playsinline: true, preload: 'none'});
  const status = el('p', {role: 'status', className: 'muted'}, 'Открываем поток…');
  const linkBox = el('input', {readOnly: true, value: tokenized.url, style: 'width:100%'});
  linkBox.addEventListener('focus', () => linkBox.select());
  const player = dialog(row.name, () => [el('div', {className: 'stream-preview'}, video), status,
    el('p', {className: 'muted'}, 'Если встроенный просмотр не идёт, скопируйте ссылку (с токеном) и откройте в VLC: Медиа → Открыть URL.'), linkBox]);
  const showError = () => {
    status.className = 'bad';
    status.textContent = 'Браузер не смог открыть поток. Проверьте главный токен в «Настройках», доступ к адресу и что адрес начинается с https (страница открыта по https, http-потоки браузер блокирует).';
  };
  video.addEventListener('playing', () => { status.textContent = 'Идёт эфир'; });
  player.addEventListener('close', () => {
    playback?.destroy();
    video.removeAttribute('src');
    video.load();
  }, {once: true});
  const viaServer = root + 'channels/' + row.id + '/hls';
  const direct = location.protocol === 'https:' && url.protocol === 'http:' ? null : url.href;
  const sources = direct ? [viaServer, direct] : [viaServer];
  const hlsUrl = !/\.[a-z0-9]+$/i.test(url.pathname) || url.pathname.toLowerCase().endsWith('.m3u8');
  const embed = (() => {
    // Плеер самого Flussonic: работает на его же адресе, поэтому запрет CORS не мешает.
    const page = new URL(url.href);
    page.pathname = page.pathname.replace(/\/[^/]*$/, '') + '/embed.html';
    return page.href;
  })();
  const showEmbed = () => {
    playback?.destroy();
    playback = null;
    video.replaceWith(el('iframe', {src: embed, allow: 'autoplay; fullscreen', className: 'stream-embed',
      style: 'width:100%;aspect-ratio:16/9;border:0;background:#000'}));
    status.className = 'muted';
    status.textContent = 'Играет встроенный плеер сервера потока (он открывается напрямую из вашего браузера).';
  };
  const failure = () => {
    if (direct) { showEmbed(); return; }
    status.className = 'bad';
    status.textContent = direct
      ? 'Не открылось ни через сервер, ни напрямую из браузера. Проверьте поток в VLC и главный токен в «Настройках».'
      : 'Сервер miptv не достаёт до этого потока (см. «Проверить поток»), а браузер не может открыть http-поток на странице https. Откройте панель по адресу http://адрес-сервера:8950/admin/ — там предпросмотр сможет идти напрямую из вашего браузера.';
  };
  function start(index) {
    playback?.destroy();
    playback = null;
    if (index >= sources.length) { failure(); return; }
    status.className = 'muted';
    status.textContent = index === 0 ? 'Открываем поток через сервер…' : 'Через сервер не вышло, пробуем напрямую из браузера…';
    if (window.Hls?.isSupported() && hlsUrl) {
      playback = new window.Hls();
      playback.on(window.Hls.Events.ERROR, (_, problem) => { if (problem.fatal) start(index + 1); });
      playback.loadSource(sources[index]);
      playback.attachMedia(video);
    } else video.src = sources[index];
    video.play().catch(() => { if (!video.error) status.textContent = 'Нажмите «Воспроизвести»'; });
  }
  video.addEventListener('error', () => { if (!playback) failure(); });
  start(0);
}

async function disconnect(row, reload) {
  const path = root + 'session/' + row.id;
  const detail = await api(path);
  confirmAction('Отключить устройство', 'Будет удалена текущая строка подключения.', detail.row.login, async confirm => {
    await api(path, 'DELETE', {confirm, revision: detail.revision});
    await reload();
  });
}

function sessionTable(items, reload) {
  return items.length ? table(['Логин', 'Страна', 'IP', 'Канал', 'Устройство', 'Давность', ''],
    items.map(row => [row.login, row.country, row.ip, row.channel, row.agent,
      Math.max(0, Math.floor((Date.now() / 1000 - row.session_id) / 60)) + ' мин',
      action('Отключить', () => disconnect(row, reload))])) : empty('Подключений нет');
}

// Список с галочками и поиском вместо строки «ru,ua». hidden-поле с именем key хранит значение для базы.
function picker(key, title, options, stored, {inverted = false, hint = ''} = {}) {
  const text = String(stored ?? '').trim();
  const known = new Set(options.map(([value]) => value));
  const raw = inverted && text === '*' ? options.map(([value]) => value) :
    text.split(/[,\s;|]+/).filter(Boolean).map(part => inverted ? part : part.toUpperCase());
  const stray = raw.filter(value => value !== '0' && !known.has(value));
  const all = [...options, ...stray.map(value => [value, 'Прочее (' + value + ')'])];
  const hidden = el('input', {type: 'hidden', name: key});
  const summary = el('span', {});
  const boxes = all.map(([value, label]) => {
    // inverted: галочка = «показывать», в базе хранятся ВЫКЛЮЧЕННЫЕ
    const on = inverted ? text !== '*' && !raw.includes(value) : raw.includes(value);
    const box = el('input', {type: 'checkbox', checked: on});
    box.dataset.value = value;
    return {value, label, box, row: el('label', {className: 'pick-row'}, box, el('span', {}, label))};
  });
  const sync = () => {
    const chosen = boxes.filter(item => item.box.checked).map(item => item.value);
    const stored_values = inverted ? boxes.filter(item => !item.box.checked).map(item => item.value) : chosen;
    hidden.value = inverted && stored_values.length === boxes.length && boxes.length ? '*' :
      stored_values.length ? stored_values.join(',') : '0';
    summary.textContent = inverted ? 'Показывается категорий: ' + chosen.length + ' из ' + boxes.length :
      chosen.length ? 'Заблокировано стран: ' + chosen.length : 'Страны не выбраны';
  };
  const find = el('input', {type: 'search', placeholder: 'Найти', 'aria-label': 'Поиск'});
  find.addEventListener('input', () => {
    const q = find.value.trim().toLowerCase();
    boxes.forEach(item => { item.row.hidden = q && !(item.label.toLowerCase().includes(q) || item.value.toLowerCase().includes(q)); });
  });
  const setAll = on => () => { boxes.forEach(item => { if (!item.row.hidden) item.box.checked = on; }); sync(); };
  boxes.forEach(item => item.box.addEventListener('change', sync));
  sync();
  return el('div', {className: 'field-wide'}, el('span', {className: 'muted'}, title), hidden,
    el('details', {className: 'picker'}, el('summary', {}, summary),
      el('div', {className: 'stack'}, hint ? el('p', {className: 'muted'}, hint) : null, find,
        bar(action(inverted ? 'Показывать все' : 'Выбрать видимые', setAll(true)),
          action(inverted ? 'Скрыть все' : 'Снять все', setAll(false))),
        el('div', {className: 'pick-list'}, boxes.map(item => item.row)))));
}

let categoryList = [];

async function moveChannel(row, direction, close, reload) {
  try {
    await api(root + 'channels/' + row.id + '/move', 'POST', {direction});
    close();
    tell(direction === 'up' ? 'Канал поднят выше' : 'Канал опущен ниже');
    await reload();
  } catch (error) { tell(error.message, true); }
}

function placeControls(row, close, reload) {
  const info = el('span', {className: 'muted', role: 'status'}, 'Загружаем место…');
  const number = el('input', {type: 'number', min: 1, step: 1, name: 'position', 'aria-label': 'Место в категории'});
  const go = action('Переставить', async () => {
    try {
      const result = await api(root + 'channels/' + row.id + '/move', 'POST', {position: Number(number.value)});
      info.textContent = 'Теперь канал на месте ' + result.position + ' из ' + result.total;
      tell('Порядок изменён — в плейлисте абонентов он уже новый');
      await reload();
    } catch (error) { tell(error.message, true); }
  });
  api(root + 'channels/' + row.id + '/position').then(result => {
    number.value = result.position;
    number.max = result.total;
    info.textContent = result.ready ? 'Место в категории «' + row.group_name + '»: ' + result.position + ' из ' + result.total +
      '. Порядок плейлиста: категории по очереди, внутри — как здесь.' :
      'Порядок каналов ещё не включён на сервере: запустите run-miptv-plsort.bat';
    go.disabled = !result.ready;
  }).catch(() => { info.textContent = ''; });
  return bar(el('strong', {}, 'Место в плейлисте'), number, go, info);
}

function logoControls(form, row) {
  const input = form.elements.tvg_logo;
  const picture = el('img', {className: 'logo-preview', alt: 'Логотип канала', width: 96, height: 96});
  const message = el('span', {className: 'muted', role: 'status'});
  const show = () => {
    const value = (input.value || '').trim();
    const local = value.includes('/logo/') ? '/logo/' + value.split('/logo/').pop() : '';
    picture.src = local;
    picture.hidden = !local;
    message.textContent = value && value !== 'None' && !local ? 'Логотип по внешней ссылке (картинка тут не показывается)' : '';
  };
  const file = el('input', {type: 'file', accept: 'image/png,image/jpeg,image/webp', hidden: true});
  file.addEventListener('change', async () => {
    if (!file.files[0]) return;
    try {
      const result = await upload('/playlists/logo', file.files[0]);
      input.value = result.url;
      show();
      tell('Картинка загружена на сервер. Нажмите «Сохранить», чтобы она попала в плейлист');
    } catch (error) { tell(error.message, true); }
    file.value = '';
  });
  input.addEventListener('input', show);
  show();
  return el('section', {className: 'stack'}, el('h3', {}, 'Логотип канала'),
    bar(picture, action('Загрузить с компьютера', () => file.click()),
      action('Подобрать по названию', async () => {
        const found = await api(root + 'logo-suggest?name=' + encodeURIComponent(row.name || ''));
        if (!found.url) { tell('Для этого названия готового логотипа нет — загрузите свой файл', true); return; }
        input.value = found.url;
        show();
        tell('Подставлен логотип ShowTime. Нажмите «Сохранить»');
      }), message), file);
}

async function record(tableName, item, reload) {
  try { categoryList = (await api(root + 'groups')).map(row => [String(row.id_group), row.group_name]); } catch { categoryList = []; }
  const entry = item ? await api(root + tableName + '/' + item.id) : {row: {}};
  const row = entry.row;
  const route = root + tableName + (row.id ? '/' + row.id : '');
  const extra = el('section', {className: 'stack'});
  const sessions = async () => {
    const result = await search('session', {user_id: row.id, limit: 25, offset: sessions.offset || 0});
    const previous = action('Назад', () => { sessions.offset -= 25; return sessions(); });
    const next = action('Дальше', () => { sessions.offset = (sessions.offset || 0) + 25; return sessions(); });
    previous.disabled = !sessions.offset;
    next.disabled = (sessions.offset || 0) + 25 >= result.total;
    extra.replaceChildren(...[el('h3', {}, 'Подключения'), sessionTable(result.items, sessions),
      result.total > 25 ? bar(previous, next) : null].filter(Boolean));
  };
  const saved = dialog(item ? (row.login || row.name) : 'Новая запись', close => {
    const controls = keys[tableName].map(key => recordField(key, row));
    const save = form(async (data, target) => {
      const proposed = {};
      for (const key of keys[tableName]) {
        if (row.id && key === 'key') continue;
        const fieldValue = flags.has(key) ? Number(data.has(key)) : data.get(key);
        const baseline = target.elements[key].dataset.baseline;
        if (!row.id || String(fieldValue) !== baseline) proposed[key] = fieldValue;
      }
      await api(route, row.id ? 'PUT' : 'POST', row.id ? {fields: proposed, revision: entry.revision} : proposed);
      close();
      tell('Запись сохранена');
      await reload();
    }, grid(controls),
    bar(submit(), !row.id && tableName === 'users' ? action('Сгенерировать ключ', async () => {
      save.elements.key.value = (await api(root + 'key', 'POST')).key;
    }) : null));
    const baseline = new FormData(save);
    for (const key of keys[tableName]) {
      save.elements[key].dataset.baseline = String(flags.has(key) ? Number(baseline.has(key)) : baseline.get(key));
    }
    const userActions = row.id && tableName === 'users' ? bar(
      action('Копировать ссылку', () => copy(row.playlist_url)),
      action('QR-код', async () => {
        const result = await api(route + '/qr');
        dialog('QR-код плейлиста', () => el('img', {className: 'qr', src: result.image, alt: 'QR-код ссылки на плейлист'}));
      }),
      action('Перевыпустить ключ', () => confirmAction('Перевыпустить ключ', 'Старая ссылка на плейлист перестанет работать.',
        row.login, async confirm => {
          await api(route + '/rotate', 'POST', {confirm, revision: entry.revision});
          close();
          await reload();
        })),
    ) : null;
    const probeStatus = el('span', {role: 'status'});
    const channelActions = row.id && tableName === 'channels' ? bar(
      action('Проверить поток', async () => {
        probeStatus.replaceChildren(badge('Проверяем…', 'alert'));
        const result = await api(route + '/probe', 'POST');
        probeStatus.replaceChildren(badge('С сервера miptv: ' + result.message, result.ok ? 'success' : 'alert'));
        if (!result.ok && !/HTTP \d/.test(result.message)) {
          const mine = await browserCheck(row);
          probeStatus.append(' ', badge('Из вашего браузера: ' + mine.message, mine.ok ? 'success' : 'alert'));
        }
      }),
      action('Предпросмотр', () => previewStream(row)),
      action('▲ Выше', () => moveChannel(row, 'up', close, reload)),
      action('▼ Ниже', () => moveChannel(row, 'down', close, reload)), probeStatus) : null;
    const logoBox = tableName === 'channels' ? logoControls(save, row) : null;
    const placeBox = row.id && tableName === 'channels' ? placeControls(row, close, reload) : null;
    const toggle = row.id && tableName !== 'portals' ? action(
      tableName === 'users' ? (row.blocked ? 'Разблокировать' : 'Заблокировать') : (row.hide ? 'Показать' : 'Скрыть'),
      async () => {
        const key = tableName === 'users' ? 'blocked' : 'hide';
        await api(route, 'PUT', {fields: {[key]: Number(!row[key])}, revision: entry.revision});
        close();
        tell('Статус изменён');
        await reload();
      }) : null;
    const deletion = row.id ? action('Удалить…', () => confirmAction('Удалить запись',
      'Запись будет удалена из общей базы и исчезнет в обеих админках.',
      row.login || row.name, async confirm => {
        await api(route, 'DELETE', {confirm, revision: entry.revision});
        close();
        await reload();
      })) : null;
    if (deletion) deletion.classList.add('danger');
    const meta = row.id && tableName !== 'portals' ? el('p', {className: 'muted'},
      'ID ' + row.id + ' · Добавлен: ' + dateText(row.data_reg ?? row.add_date) +
      (tableName === 'channels' ? ' · Обновлён: ' + dateText(row.last_mod) + ' · Запросов: ' + row.request : '')) : null;
    const extend = row.id && tableName === 'users' ? bar(el('strong', {}, 'Продлить'), ...[1, 3, 6, 12].map(months =>
      action('+' + months + ' мес.', () => runBulk('users', [row.id], 'extend', months, async () => {
        close();
        await reload();
      })))) : null;
    return [meta, bar(toggle, userActions, channelActions), placeBox, extend, save, logoBox, extra, deletion];
  });
  if (row.id && tableName === 'users') {
    try { await sessions(); }
    catch (error) { if (saved.open) extra.replaceChildren(empty(error.message)); }
  }
}

function groupsPanel(groups, choose, top, refresh, open) {
  const run = fn => async () => {
    try { await fn(); await refresh(); } catch (error) { tell(error.message, true); }
  };
  const swap = (index, step) => run(async () => {
    const order = groups.map(row => row.id_group);
    [order[index], order[index + step]] = [order[index + step], order[index]];
    await api(root + 'categories/reorder', 'POST', {order});
  });
  const rename = row => action('Переименовать', () => dialog('Переименовать категорию', close => form(async data => {
    await api(root + 'categories/' + row.id_group, 'PUT', {name: data.get('name')});
    close();
    tell('Категория переименована');
    await refresh();
  }, field('Название', 'name', row.group_name, {required: true, maxlength: 255, autofocus: true}),
  bar(action('Отмена', close), submit('Сохранить')))));
  const remove = row => action('Удалить', () => dialog('Удалить категорию', close => [
    el('p', {}, row.n ? 'В категории «' + row.group_name + '» ' + row.n + ' кан. Сначала перенесите их в другую категорию (выберите каналы → «Сменить группу»).' :
      'Категория «' + row.group_name + '» будет удалена. Это нельзя отменить, кроме отката из копии базы.'),
    bar(action('Отмена', close), row.n ? null : action('Удалить', async () => {
      try {
        await api(root + 'categories/' + row.id_group, 'DELETE');
        close();
        tell('Категория удалена');
        await refresh();
      } catch (error) { tell(error.message, true); }
    }))]));
  const add = form(async (data, target) => {
    await api(root + 'categories', 'POST', {name: data.get('name')});
    target.reset();
    tell('Категория создана');
    await refresh();
  }, bar(field('Новая категория', 'name', '', {required: true, maxlength: 255, placeholder: 'например, Кинозалы 4K'}), submit('Создать')));
  return el('details', {className: 'card', open},
    el('summary', {}, 'Категории и топ каналов'),
    el('p', {className: 'muted'}, 'Порядок категорий здесь — порядок в плейлисте у абонентов. Название нажмите, чтобы показать каналы категории.'),
    bar(action('Обновить', refresh)),
    add,
    el('div', {className: 'schedule'},
      table(['Порядок', 'Категория', 'ID', 'Каналов', 'Действия'], groups.map((row, index) => [
        bar(Object.assign(action('▲', swap(index, -1)), {disabled: index === 0}),
          Object.assign(action('▼', swap(index, 1)), {disabled: index === groups.length - 1})),
        action(row.group_name, () => choose(row.group_name)), row.id_group, row.n, bar(rename(row), remove(row))])),
      table(['Топ-10 каналов', 'Запросов'], top.map(row => [row.name, row.request]))));
}

export async function playlistView(tableName) {
  const configured = await api(root + 'status');
  if (!configured.configured) return {node: card(heading(titles[tableName]), empty('База плейлистов не подключена'))};
  const content = el('section', {className: 'stack playlist-list'});
  const controls = el('section', {className: 'stack'});
  const chosen = new Set();
  const selectable = ['users', 'channels'].includes(tableName);
  const groups = tableName === 'channels' ? await api(root + 'groups') : [];
  if (tableName === 'channels') categoryOptions = groups.map(row => [String(row.id_group), row.group_name]);
  const state = {offset: 0, limit: pageSize};
  const query = new URLSearchParams(location.hash.split('?')[1]);
  let generation = 0;

  const sortFields = {
    users: ['login', 'fio', 'time', 'device', 'id'],
    channels: ['playlist', 'name', 'id_group', 'request', 'last_mod', 'id'],
    portals: ['name', 'name_file', 's', 'e', 'id'],
    session: ['session_id', 'login', 'country', 'ip', 'channel'],
  };
  const flagOptions = [['', 'Любой'], ['true', 'Да'], ['false', 'Нет']];
  const filters = form(async data => {
    for (const key of ['q', 'sort', 'desc', 'status', 'group', 'hd', 'adult', 'enable_tv_archive', 'hide', 'geo', 'epg']) {
      delete state[key];
      if (data.get(key)) state[key] = data.get(key);
    }
    state.offset = 0;
    await load();
  }, grid(
    field('Поиск', 'q', '', {type: 'search', maxlength: 255, autocomplete: 'off'}),
    select('Сортировка', 'sort', sortFields[tableName].map(key =>
      [key, labels[key] || {session_id: 'Время', country: 'Страна', ip: 'IP', channel: 'Канал'}[key]]), sortFields[tableName][0]),
    select('Порядок', 'desc', [['false', 'По возрастанию'], ['true', 'По убыванию']], tableName === 'session' ? 'true' : 'false'),
    tableName === 'users' ? select('Статус', 'status', [['', 'Все'], ['active', 'Активные'], ['watching', 'Смотрят сейчас'], ['idle', 'Активные, но не смотрят'], ['3', 'Истекают за 3 дня'],
      ['7', 'Истекают за 7 дней'], ['30', 'Истекают за 30 дней'], ['expired', 'Истёкшие'], ['blocked', 'Заблокированные']],
      query.get('status') || '') : null,
    tableName === 'channels' ? [
      select('Группа', 'group', [['', 'Все'], ...[...new Set(groups.map(row => row.group_name))].map(name => [name, name])], ''),
      ...['hd', 'adult', 'enable_tv_archive', 'hide', 'geo'].map(key =>
        select(labels[key] || 'С геоблокировкой', key, flagOptions,
          key === 'hide' ? query.get('hide') || '' : '')),
      select('ID ЭПГ (программа передач)', 'epg', [['', 'Любой'], ['true', 'Прописан'], ['false', 'Не прописан']], query.get('epg') || ''),
    ] : null,
  ), bar(submit('Применить')));
  if (filters.elements.hide?.value) state.hide = filters.elements.hide.value;
  if (filters.elements.epg?.value) state.epg = filters.elements.epg.value;
  if (filters.elements.status?.value) state.status = filters.elements.status.value;

  function bulkControls() {
    if (!selectable) return;
    if (!chosen.size) {
      controls.replaceChildren(el('p', {className: 'muted'}, 'Выберите записи для массовых действий'));
      return;
    }
    const available = tableName === 'users' ? ['extend', 'block', 'unblock', 'device', 'csv'] : ['hide', 'show', 'group'];
    const input = el('div', {className: 'bar'});
    const operation = select('Действие', 'action', available.map(key => [key, actionLabels[key]]), available[0]);
    const update = () => {
      const value = operation.querySelector('select').value;
      input.replaceChildren(
        value === 'extend' ? select('Месяцев', 'value', [1, 3, 6, 12].map(n => [String(n), String(n)]), '1') : null,
        value === 'device' ? field('Лимит', 'value', 1, {type: 'number', min: 1, required: true}) : null,
        value === 'group' ? select('Категория', 'id_group', groups.map(row => [String(row.id_group), row.group_name]),
          String((groups[0] || {}).id_group || 0)) : null,
      );
    };
    operation.addEventListener('change', update);
    update();
    controls.replaceChildren(form(async data => {
      const name = data.get('action');
      const value = name === 'group' ? {id_group: Number(data.get('id_group'))} :
        data.has('value') ? Number(data.get('value')) : null;
      await runBulk(tableName, [...chosen], name, value, load);
    }, el('strong', {}, 'Выбрано: ' + chosen.size), bar(operation, input, submit('Предпросмотр'),
      action('Снять выбор', () => { chosen.clear(); return load(); })), tableName === 'channels' ? orderBar() : null));
  }

  function orderBar() {
    const mode = select('Порядок в категории', 'order_mode', [['start', 'В начало категории'], ['end', 'В конец категории'],
      ['at', 'На место №… (остальные сдвинутся)']], 'start');
    const place = el('input', {type: 'number', min: 1, step: 1, 'aria-label': 'Место в категории', placeholder: '№', hidden: true});
    mode.addEventListener('change', () => { place.hidden = mode.querySelector('select').value !== 'at'; });
    const go = action('Переставить выбранные', async () => {
      const kind = mode.querySelector('select').value;
      if (kind === 'at' && !Number(place.value)) { tell('Укажите номер места', true); return; }
      try {
        const result = await api(root + 'channels/move-many', 'POST',
          {ids: [...chosen], mode: kind, position: kind === 'at' ? Number(place.value) : null});
        tell('Переставлено каналов: ' + result.moved + ' — в плейлисте абонентов порядок уже новый');
        await load();
      } catch (error) { tell(error.message, true); }
    });
    return bar(mode, place, go);
  }

  async function load() {
    const marker = ++generation;
    const result = await search(tableName, state);
    if (marker !== generation) return;
    if (!result.items.length && state.offset > 0) {
      state.offset = Math.max(0, state.offset - pageSize);
      return load();
    }
    const rowChecks = [];
    const open = row => action('Карточка', () => record(tableName, row, load));
    const selectRow = row => {
      const input = el('input', {type: 'checkbox', checked: chosen.has(row.id),
        'aria-label': 'Выбрать ' + (row.login || row.name), onchange: () => {
          if (input.checked && chosen.size >= 50) {
            input.checked = false;
            tell('За одну операцию можно выбрать до 50 записей', true);
            return;
          }
          if (input.checked) chosen.add(row.id);
          else chosen.delete(row.id);
          all.checked = rowChecks.every(check => check.checked);
          all.indeterminate = !all.checked && rowChecks.some(check => check.checked);
          bulkControls();
        }});
      rowChecks.push(input);
      return input;
    };
    const all = el('input', {type: 'checkbox', 'aria-label': 'Выбрать страницу', onchange: () => {
      const outside = chosen.size - result.items.filter(row => chosen.has(row.id)).length;
      if (all.checked && outside + result.items.length > 50) {
        all.checked = false;
        all.indeterminate = rowChecks.some(check => check.checked);
        tell('За одну операцию можно выбрать до 50 записей', true);
        return;
      }
      result.items.forEach((row, i) => {
        if (all.checked) chosen.add(row.id);
        else chosen.delete(row.id);
        rowChecks[i].checked = all.checked;
      });
      bulkControls();
    }});
    const list = tableName === 'session' ? sessionTable(result.items, load) : result.items.length ? {
      users: () => table([all, 'Логин / ФИО', 'Срок', 'Устройств', 'Статус', 'Действия'],
        result.items.map(row => [selectRow(row), el('div', {}, el('strong', {}, row.login),
          row.fio !== 'None' ? el('div', {className: 'muted'}, row.fio) : null), row.time, row.device,
          badge(statusLabels[row.status], row.status === 'active' ? 'success' : 'alert'), open(row)])),
      channels: () => {
        const t = table([all, '№', 'Канал', 'Группа', 'Статус', 'EPG', 'Запросов', 'Действия'],
          result.items.map(row => {
            const epgId = row.tvg_id && row.tvg_id !== 'None' ? row.tvg_id : '';
            return [selectRow(row), row.position ?? '', el('strong', {}, row.name), row.group_name,
              bar(badge(row.hide ? 'Скрыт' : 'В плейлисте', row.hide ? 'alert' : 'success'),
                row.hd ? badge('HD') : null, row.adult ? badge('18+') : null, row.enable_tv_archive ? badge('Архив') : null),
              epgId ? el('span', {title: epgId}, badge('EPG ✓', 'success'), ' ', el('span', {className: 'muted'}, epgId)) : badge('нет EPG', 'alert'),
              row.request, bar(open(row),
                action('▲', () => moveChannel(row, 'up', () => {}, load)),
                action('▼', () => moveChannel(row, 'down', () => {}, load)))];
          }));
        t.classList.add('pl-compact');
        return t;
      },
      portals: () => table(['Сериал', 'Файл', 'Сезон', 'Серия', 'Действия'],
        result.items.map(row => [row.name, row.name_file, row.s, row.e, open(row)])),
    }[tableName]() : empty('По этим условиям ничего не найдено');
    if (rowChecks.length) {
      all.checked = rowChecks.every(check => check.checked);
      all.indeterminate = !all.checked && rowChecks.some(check => check.checked);
    }
    const back = action('Назад', () => { state.offset -= pageSize; return load(); });
    const next = action('Дальше', () => { state.offset += pageSize; return load(); });
    back.disabled = !state.offset;
    next.disabled = state.offset + pageSize >= result.total;
    content.replaceChildren(list, bar(back, el('span', {}, result.total ?
      (state.offset + 1) + '–' + Math.min(state.offset + pageSize, result.total) + ' из ' + result.total : '0 записей'), next));
    bulkControls();
  }
  await load();
  const byGroup = tableName === 'channels' ? el('section', {className: 'stack'}) : null;
  const hostReport = el('div', {className: 'stack'});
  async function showGroups(current, top, open = false) {
    categoryOptions = current.map(row => [String(row.id_group), row.group_name]);
    const groupField = filters.elements.group;
    const selected = groupField.value;
    const names = [...new Set(current.map(row => row.group_name))];
    if (selected && !names.includes(selected)) names.push(selected);
    groupField.replaceChildren(el('option', {value: ''}, 'Все'),
      ...names.map(name => el('option', {value: name, selected: name === selected}, name)));
    byGroup.replaceChildren(groupsPanel(current, group => {
      groupField.value = group;
      state.group = group;
      state.offset = 0;
      return load();
    }, top, async () => {
      const [updated, summary] = await Promise.all([api(root + 'groups'), api(root + 'summary')]);
      await showGroups(updated, summary.top, true);
    }, open));
  }
  if (byGroup) await showGroups(groups, (await api(root + 'summary')).top);
  const live = tableName === 'users' ? await api(root + 'summary').catch(() => null) : null;
  const liveBar = live ? el('div', {className: 'viewer-stats'},
    ...[['Смотрят сейчас', live.watching, 'watching', 'on'], ['Активные, но не смотрят', live.idle, 'idle', ''], ['Все активные', live.active, 'active', ''], ['Всего', live.users, '', '']].map(([title, count, status, mark]) =>
      el('a', {className: 'chip' + (mark ? ' ok' : ''), href: '/admin/#playlists/users' + (status ? '?status=' + status : '')}, mark ? el('span', {className: 'dot on'}) : null, title + ': ' + count))) : null;
  return {node: el('div', {className: 'stack'},
    liveBar ? card(liveBar) : null,
    tableName === 'channels' ? card(el('p', {className: 'muted'}, 'Проходит по каждому каналу плейлиста, как будто вы открываете его по очереди: токен из «Настроек» подставляется только на серверы оператора. Остановить можно кнопкой «Стоп».'),
      bar(action('Проверить весь плейлист (открыт / закрыт)', () => checkWholePlaylist(hostReport))), hostReport) : null,
    heading(titles[tableName], tableName === 'session' ? action('Обновить', load) :
      action({users: 'Добавить абонента', channels: 'Добавить канал', portals: 'Добавить серию'}[tableName],
        () => record(tableName, null, load), true)),
    byGroup, card(filters), card(selectable ? controls : null, content)),
    mount: () => {
      if (query.get('new') === '1' && tableName !== 'session') {
        record(tableName, null, load).catch(error => tell(error.message, true));
      }
    },
  };
}

export async function overview() {
  const soft = promise => promise.then(data => ({data}), error => ({error: error.message}));
  const [tv, pl, st, app, srv] = await Promise.all([
    api('/channels').catch(() => []), soft(api(root + 'summary')), soft(api('/stalker/overview')),
    soft(api('/summary/app')), soft(api('/servers')),
  ]);
  const n = value => value === null || value === undefined ? '—' : String(value);
  const tiles = list => el('div', {className: 'metrics'}, list.map(([title, value, url, note]) =>
    el('a', {className: 'card metric', href: '/admin/#' + url}, el('span', {}, title), el('strong', {}, n(value)),
      ...(note ? [el('small', {className: 'muted'}, note)] : []))));
  const block = (title, line, open, ...body) => el('details', {className: 'card overview-block', open},
    el('summary', {}, el('strong', {}, title), el('span', {className: 'muted'}, line)), ...body);
  const failed = result => empty(result.error || 'Нет данных');

  const v = pl.data;
  const playlist = block('Плейлисты', v ? `абонентов ${v.users} · смотрят ${v.watching} · подключений ${v.sessions}` : 'нет связи с базой', true,
    ...(v ? [tiles([
      ['Абоненты', v.users, 'playlists/users'], ['Активные', v.active, 'playlists/users?status=active'],
      ['Истекают за 7 дней', v.expiring, 'playlists/users?status=7'], ['Заблокированные', v.blocked, 'playlists/users?status=blocked'],
      ['Подключения', v.sessions, 'playlists/session'], ['Смотрят сейчас', v.watching, 'playlists/users?status=watching'],
      ['Активные, но не смотрят', v.idle, 'playlists/users?status=idle'], ['Каналы плейлиста', v.channels, 'playlists/channels'],
      ['Скрытые каналы', v.hidden, 'playlists/channels?hide=true'],
    ]), v.top?.length ? el('details', {}, el('summary', {}, 'Топ каналов плейлиста'),
      table(['Канал', 'Запросов'], v.top.map(row => [row.name, row.request]))) : el('span'),
    bar(el('a', {className: 'button', href: '/admin/#playlists/users?new=1'}, 'Добавить абонента'),
      el('a', {className: 'button', href: '/admin/#playlists/channels?new=1'}, 'Добавить канал плейлиста'))] : [failed(pl)]));

  const s = st.data, t = s?.totals || {};
  const stalker = block('Сталкер портал', s ? `абонентов ${n(t.total)} · онлайн ${n(t.online)} · MIP Player ${n(s.mip?.total)}` : 'нет связи с порталом', true,
    ...(s ? [tiles([
      ['Абоненты', t.total, 'stalker/users', 'все записи портала'], ['Действуют', t.valid, 'stalker/users', 'включены и срок не истёк'],
      ['Включены', t.active, 'stalker/users'], ['Отключены', t.blocked, 'stalker/users'],
      ['Онлайн сейчас', t.online, 'stalker/users', 'на связи за 4 мин — как главная админки портала'],
      ['Онлайн за 10 мин', t.online10, 'stalker', 'как график онлайн в портале'], ['Заходили за сутки', t.day, 'stalker/users'],
      ['Истекают за 7 дней', t.expiring7, 'stalker/users'], ['Срок истёк', t.expired, 'stalker/users'],
      ['Новые за 7 дней', t.new7, 'stalker/users'], ['MIP Player', s.mip?.total, 'stalker/mip', `онлайн ${n(s.mip?.online)}`],
      ['Кинозалы', s.kino?.total, 'stalker/kino', `онлайн ${n(s.kino?.online)}`],
      ['Каналы портала', s.content?.channels, 'stalker/channels', `включено ${n(s.content?.channels_on)}`],
      ['Видеоклуб', s.content?.video, 'stalker/vclub', `открыто ${n(s.content?.video_on)}`],
    ]), bar(el('a', {className: 'button', href: '/admin/#stalker'}, 'Подробная статистика'),
      el('a', {className: 'button', href: '/admin/#stalker/users'}, 'Абоненты Stalker'))] : [failed(st)]));

  const playing = tv.filter(row => row.state === 'playing').length;
  const op = srv.data?.operator, sk = srv.data?.stalker;
  const where = op ? [['На «Операторе»', op.channels, 'channels', op.percent !== null && op.percent !== undefined ? `процессор ${op.percent}%` : ''],
    ['На «Сталкере»', sk.channels, 'channels', sk.assigned > sk.channels ? `назначено ${sk.assigned}, идут с «Оператора»: ${sk.assigned - sk.channels}` : (sk.percent !== null && sk.percent !== undefined ? `процессор ${sk.percent}%` : '')]] : [];
  const channels = block('Наши каналы', `всего ${tv.length} · в эфире ${playing}`, false,
    tiles([['Каналов', tv.length, 'channels'], ['В эфире', playing, 'channels'],
      ['Остановлены', tv.filter(row => row.state === 'stopped').length, 'channels'],
      ['С ошибкой', tv.filter(row => row.state === 'error').length, 'channels'], ...where]),
    tv.length ? el('details', {}, el('summary', {}, 'Что сейчас в эфире'), table(['Канал', 'Состояние', 'В эфире'],
      tv.map(row => [el('a', {href: '#schedule/' + encodeURIComponent(row.id)}, row.name),
        badge(states[row.state] || row.state, row.state === 'playing' ? 'success' : row.state === 'error' ? 'alert' : ''),
        row.current || '—']))) : empty('ТВ-каналов пока нет'),
    bar(el('a', {className: 'button', href: '/admin/#channels'}, 'ТВ-каналы'), el('a', {className: 'button', href: '/admin/#catalog'}, 'Каталог фильмов'),
      el('a', {className: 'button', href: '/admin/#server'}, 'Сервер')));

  const a = app.data;
  const application = block('Приложение MIP Player', a ? `абонентов ${a.total} · в приложении сейчас ${a.online}` : 'нет данных', false,
    ...(a ? [tiles([
      ['Абоненты приложения', a.total, 'subscribers'], ['Действуют', a.active, 'subscribers'],
      ['Истекают за 7 дней', a.expiring, 'subscribers'], ['Срок истёк', a.expired, 'subscribers'],
      ['Отключены', a.blocked, 'subscribers'], ['Вошли в приложение', a.online, 'subscribers', 'активные сеансы входа'],
      ['Логины Stalker', a.stalker_logins, 'subscribers', `у ${a.with_stalker} абонентов`],
      ['С плейлистом', a.with_playlist, 'subscribers'],
    ]), bar(el('a', {className: 'button', href: '/admin/#subscribers'}, 'Абоненты приложения'))] : [failed(app)]));

  return {node: el('div', {className: 'stack'}, heading('Сводка'),
    el('p', {className: 'muted'}, 'Нажмите на раздел, чтобы развернуть или свернуть его.'),
    playlist, stalker, channels, application)};
}

export function playlistPicker(item, available) {
  const selected = field('ID связанного абонента', 'mlist_user_id', item.mlist_user_id ?? '', {type: 'hidden'});
  selected.hidden = true;
  const hint = el('p', {role: 'status', className: 'muted'}, item.mlist_user_id ?
    'Выбрана запись #' + item.mlist_user_id : 'Абонент плейлиста не выбран');
  const results = el('div', {className: 'stack'});
  const query = field('Поиск по логину или ключу', 'playlist_query', '', {type: 'search', autocomplete: 'off'});
  let marker = 0;
  query.querySelector('input').addEventListener('keydown', event => {
    if (event.key === 'Enter') {
      event.preventDefault();
      lookup().catch(error => tell(error.message, true));
    }
  });
  const lookup = async (offset = 0) => {
    const active = ++marker;
    const result = await search('users', {q: query.querySelector('input').value, limit: 10, offset});
    if (active !== marker) return;
    const previous = action('Назад', () => lookup(offset - 10));
    const next = action('Дальше', () => lookup(offset + 10));
    previous.disabled = offset === 0;
    next.disabled = offset + result.items.length >= result.total;
    results.replaceChildren(result.items.length ? table(['Логин', 'Срок', ''], result.items.map(row =>
      [row.login, row.time, action('Выбрать', () => {
        const input = selected.querySelector('input');
        input.value = row.id;
        input.dispatchEvent(new Event('change', {bubbles: true}));
        hint.textContent = row.login + ' · до ' + row.time;
        results.replaceChildren();
      })])) : empty('Абоненты не найдены'), bar(previous, next));
  };
  return el('fieldset', {className: 'stack'}, el('legend', {}, 'Абонент плейлиста'), selected, hint,
    available ? bar(query, action('Найти', () => lookup())) : empty('База плейлистов не подключена'), results);
}

export async function auditView() {
  const listing = el('div', {className: 'stack'});
  let offset = 0;
  const names = {create: 'Создание', update: 'Изменение', delete: 'Удаление', disconnect: 'Отключение',
    export: 'Экспорт', rotate: 'Перевыпуск ключа', ...actionLabels};
  const rowsText = value => value ? Object.entries(value).map(([key, val]) =>
    (labels[key] || key) + ' = ' + (val ?? '—')).join('\n') : '—';
  async function load() {
    const result = await api(root + 'audit?offset=' + offset);
    const previous = action('Назад', () => { offset -= 50; return load(); });
    const next = action('Дальше', () => { offset += 50; return load(); });
    previous.disabled = offset === 0;
    next.disabled = !result.more;
    listing.replaceChildren(result.items.length ? table(['Время', 'Админ', 'Запись', 'Действие', ''],
      result.items.map(row => [displayTime(row.at), row.admin, titles[row.table_name] + ' #' + row.row_id,
        names[row.action] || row.action,
        action('Детали', () => dialog('Изменения', () => grid(
          card(el('h3', {}, 'До'), el('pre', {}, rowsText(row.before))),
          card(el('h3', {}, 'После'), el('pre', {}, rowsText(row.after))))))])) : empty('Действий пока нет'),
    bar(previous, next));
  }
  await load();
  return {node: el('div', {className: 'stack'}, heading('Журнал действий', action('Обновить', load)), card(listing))};
}

