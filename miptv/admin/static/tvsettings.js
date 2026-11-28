import {action, api, bar, card, copy, displayTime, el, field, form, grid, select, submit, table, tell} from './common.js';
import {dialog} from './playlists.js';
import {macLabel} from './channels.js';

// Настройки только для ТВ-каналов: служебные MAC портала, выходной поток, EPG. Остальное — в общих «Настройках».
export async function tvSettingsView() {
  const settings = await api('/settings');
  const allDevices = JSON.parse(settings.SERVICE_DEVICES || '[]');
  // Проверка одного MAC на портале: пускает ли портал по MAC и ID сейчас (если логин на портале удалён — «Доступа нет»)
  const checkAccess = (identity, out) => action('Проверить доступ', async () => {
    out.className = 'muted'; out.textContent = 'Проверяю…';
    try {
      const result = await api('/settings/test-service-device', 'POST', {mac: identity.mac, serial: identity.serial, device_id: identity.device_id, device_id2: identity.device_id2});
      out.className = result.ok ? 'ok' : 'bad'; out.textContent = (result.ok ? '✔ ' : '✘ ') + result.message;
    } catch (error) { out.className = 'bad'; out.textContent = '✘ Доступа нет: ' + error.message; }
  });
  const list = el('div', {className: 'stack'});
  // Подключённые служебные входы из формы (пустые, без MAC, не сохраняем)
  const connectedDevices = () => [...list.children].map(box =>
    Object.fromEntries([...box.querySelectorAll('input')].filter(input => input.name !== 'password').map(input => [input.name, input.value.trim()])))
    .filter(item => item.mac);
  const addDevice = device => {
    const number = list.children.length + 1;
    const logins = field('Логин Stalker (выдал оператор)', 'login', device.login, {maxlength: 128, autocomplete: 'off'});
    const passwords = field('Пароль Stalker (нужен только для первого входа, не сохраняется)', 'password', '', {type: 'password', autocomplete: 'new-password', maxlength: 256});
    const ids = ['mac', 'serial', 'device_id', 'device_id2'].map(name => field(
      {mac: 'MAC', serial: 'Серийный номер', device_id: 'Device ID', device_id2: 'Device ID 2'}[name], name, device[name] || '',
      {readonly: true, placeholder: 'создаётся при подключении'}));
    const status = el('p', {className: 'muted'}, device.mac ? 'Подключено. Дальше портал принимает вход только по MAC и ID.' : 'Введите логин и пароль и нажмите «Подключить к порталу».');
    const title = () => 'MAC ' + number + (box.querySelector('input[name=login]')?.value ? ' · ' + box.querySelector('input[name=login]').value : '') + (box.querySelector('input[name=mac]')?.value ? ' · ' + box.querySelector('input[name=mac]').value : '');
    const summary = el('summary', {}, 'MAC ' + number + (device.login ? ' · ' + device.login : '') + (device.mac ? ' · ' + device.mac : ' · не подключён'));
    const box = el('details', {className: 'stack device-box', open: !device.mac}, summary,
      grid(logins, passwords), grid(...ids), status,
      el('p', {className: 'muted', 'data-check': ''}),
      bar(action('Подключить к порталу', async () => {
        const result = await api('/settings/connect-service-device', 'POST', {
          login: logins.querySelector('input').value.trim(), password: passwords.querySelector('input').value});
        for (const name of ['mac', 'serial', 'device_id', 'device_id2']) box.querySelector('input[name=' + name + ']').value = result[name];
        passwords.querySelector('input').value = '';
        status.textContent = result.message;
        summary.textContent = title();
        // сохраняем сразу: раньше MAC жил только в форме и пропадал, если не нажать «Сохранить» внизу страницы
        await api('/settings', 'PUT', {SERVICE_DEVICES: JSON.stringify(connectedDevices())});
        tell(result.message + ' Сохранено на сервере.');
      }, true), checkAccess({get mac() { return box.querySelector('input[name=mac]').value; }, get serial() { return box.querySelector('input[name=serial]').value; },
        get device_id() { return box.querySelector('input[name=device_id]').value; }, get device_id2() { return box.querySelector('input[name=device_id2]').value; }},
        { set className(v) { box.querySelector('[data-check]').className = v; }, set textContent(v) { box.querySelector('[data-check]').textContent = v; } }),
      action('Убрать', () => { box.remove(); tell('Убрано из формы. Нажмите «Сохранить» внизу страницы, чтобы убрать и на сервере.'); }),
      action('Удалить из Stalker', async () => {
        const login = box.querySelector('input[name=login]').value.trim();
        if (!login) throw new Error('У этого MAC нет логина Stalker');
        if (prompt('Удалить логин «' + login + '» из базы портала Stalker и убрать этот MAC из панели? Откат — в «Сталкер портал → Журнал и откат». Введите логин для подтверждения:') !== login) return;
        await api('/stalker/kino/' + encodeURIComponent(login), 'DELETE');
        box.remove();
        await api('/settings', 'PUT', {SERVICE_DEVICES: JSON.stringify(connectedDevices())});
        tell('Логин удалён из Stalker, MAC убран из панели');
      })));
    list.append(box);
  };
  allDevices.forEach(addDevice);
  const scanOptions = [['', 'Автоматически (первый MAC в списке; остальные остаются каналам)'], ...allDevices.filter(d => d.mac).map(d => [d.login || d.mac, macLabel(allDevices, d)])];
  const scanSelect = select('Какой MAC сканирует каталог (запускается вручную; если он занят каналом, берётся любой свободный)', 'SCAN_DEVICE', scanOptions, settings.SCAN_DEVICE || '');
  const statuses = await api('/settings/devices-status').catch(() => []);
  const channelRows = await api('/channels').catch(() => []);
  const refreshPage = () => window.dispatchEvent(new HashChangeEvent('hashchange'));
  const pin = (channelId, device) => action('Закрепить', async () => {
    await api('/channels/' + encodeURIComponent(channelId) + '/pin', 'POST', {device});
    tell('Канал закреплён за выбранным MAC');
    refreshPage();
  }, true);

  // Занятость MAC цветом: зелёный — работает прямо сейчас; оранжевый — закреплён за каналом или сканированием; серый — свободен.
  const rows = allDevices.map((d, index) => [d, index]).filter(([d]) => d.mac).map(([d, index]) => {
    const state = statuses.find(item => item.mac.toLowerCase() === d.mac.toLowerCase()) || {};
    const pinned = (state.channels || []).map(c => c.name);
    const using = state.using || [];
    const lines = [];
    if (using.length) lines.push('СЕЙЧАС использует: ' + using.join(', '));
    if (pinned.length) lines.push('закреплён за каналом: ' + pinned.join(', '));
    const reserved = state.scan && allDevices.filter(x => x.mac).length > 1;
    if (state.scan) lines.push(reserved ? 'ЗАРЕЗЕРВИРОВАН ДЛЯ СКАНЕРА каталога — каналы его не используют' : 'назначен для сканирования каталога');
    const checkOut = el('span', {className: 'muted'});
    // каналы без закрепления, которые прямо сейчас сидят на этом MAC: можно закрепить за ним одним нажатием
    const autoNow = (state.using_channels || []).filter(c => !pinned.includes(c.name));
    autoNow.forEach(c => lines.push('канал «' + c.name + '» сейчас на «Авто» (не закреплён)'));
    const kind = (using.length || reserved) ? 'busy' : (pinned.length || state.scan) ? 'assigned' : 'free';
    return el('div', {className: 'mac-row ' + kind},
      el('strong', {}, macLabel(allDevices, d)), el('span', {className: 'muted'}, kind === 'busy' ? (reserved && !using.length ? 'ЗАНЯТ СКАНЕРОМ' : 'ЗАНЯТ · ' + (pinned.length ? 'ЗАКРЕПЛЁН' : 'АВТО (не закреплён)')) : kind === 'assigned' ? 'ЗАКРЕПЛЁН · сейчас не играет' : 'свободен'),
      el('span', {}, lines.length ? lines.join(' · ') : 'не закреплён: каналы берут его, когда он свободен'),
      el('div', {className: 'mac-check'}, checkAccess(d, checkOut), checkOut, ...autoNow.map(c => {
        const button = pin(c.id, d.mac); button.textContent = 'Закрепить «' + c.name.replace(/^miptv\s+/, '') + '» за этим MAC'; return button; })));
  });
  const usage = card(el('h2', {}, 'Занятость MAC'), rows.length ? rows : el('p', {className: 'muted'}, 'Служебных MAC пока нет'),
    el('p', {className: 'muted'}, 'Зелёный — этим MAC прямо сейчас идёт канал или сканирование (написано, какой); MAC сканера всегда отмечен занятым и каналам недоступен. Оранжевый — закреплён за каналом. Серый — свободен. Каналы без выбранного MAC берут любой свободный, кроме MAC сканирования, если есть другие.'));

  const scanMac = allDevices.filter(d => d.mac).length > 1 ? (statuses.find(item => item.scan) || {}).mac : '';
  const pinnedMacs = new Set(channelRows.map(row => String(row.rules?.device || '').trim().toLowerCase()).filter(Boolean)
    .map(value => (allDevices.find(d => [d.login, d.mac].some(x => String(x || '').toLowerCase() === value)) || {mac: value}).mac.toLowerCase()));
  const freeDevices = allDevices.filter(d => d.mac && d.mac.toLowerCase() !== String(scanMac || '').toLowerCase() && !pinnedMacs.has(d.mac.toLowerCase()));
  const autoChannels = channelRows.filter(row => !String(row.rules?.device || '').trim());
  const autoRows = autoChannels.map(row => {
    const pick = el('select', {}, freeDevices.length ? freeDevices.map(d => el('option', {value: d.mac}, macLabel(allDevices, d))) : [el('option', {value: ''}, 'нет свободных MAC')]);
    const apply = action('Закрепить', async () => {
      if (!pick.value) throw new Error('Свободных MAC нет — нужен ещё один вход от оператора');
      await api('/channels/' + encodeURIComponent(row.id) + '/pin', 'POST', {device: pick.value});
      tell('Канал закреплён'); refreshPage();
    }, true);
    return el('div', {className: 'mac-row ' + (row.state === 'playing' ? 'busy' : 'free')},
      el('strong', {}, row.name), el('span', {className: 'muted'}, 'авто' + (row.state === 'playing' ? ' · в эфире' : '')), el('div', {className: 'mac-check'}, pick, apply));
  });
  const autoCard = card(el('h2', {}, 'Каналы без закрепления («Авто»)'),
    autoRows.length ? autoRows : el('p', {className: 'muted'}, 'Все каналы закреплены за своими MAC.'),
    el('p', {className: 'muted'}, 'Канал на «Авто» берёт любой свободный MAC на время фильма и может остаться без входа, если все заняты. Закрепите его за свободным MAC — тогда никто другой этот MAC не возьмёт. Свободных MAC для закрепления сейчас: ' + freeDevices.length + '.'));

  const textarea = el('textarea', {name: 'CATEGORIES', required: true}, JSON.parse(settings.CATEGORIES).join('\n'));
  const picker = el('div', {className: 'stack'});
  const categoriesBox = el('div', {className: 'stack'},
    el('label', {}, 'Категории портала, которые сканируются (по одной на строку)', textarea),
    bar(action('Показать все категории портала и выбрать', async () => {
      const found = await api('/settings/portal-categories');
      const chosen = new Set(textarea.value.split('\n').map(part => part.trim()).filter(Boolean));
      const boxes = found.map(item => el('label', {}, el('input', {type: 'checkbox', value: item.title, checked: chosen.has(item.title)}), item.title));
      picker.replaceChildren(el('p', {className: 'muted'}, 'Отметьте категории с фильмами. Категории сериалов лучше не отмечать: там серии, а не отдельные фильмы. После сохранения откройте «Каталог фильмов» и нажмите «Только новые»: уже собранное не пересканируется, каналы не останавливаются. Кнопка «Применить выбранные» сохраняет список сразу.'),
        el('div', {className: 'category-list'}, boxes),
        bar(action('Применить выбранные', async () => {
          const names = boxes.map(box => box.querySelector('input')).filter(input => input.checked).map(input => input.value);
          if (!names.length) throw new Error('Отметьте хотя бы одну категорию');
          // сохраняем сразу: раньше кнопка только меняла текст, и без «Сохранить» внизу сканер оставался на старых категориях
          await api('/settings', 'PUT', {CATEGORIES: JSON.stringify(names)});
          textarea.value = names.join('\n');
          picker.replaceChildren();
          tell('Категории сохранены. Теперь откройте «Каталог фильмов» и нажмите «Только новые»');
        }, true)));
    })), picker);
  const secret = field('Секрет выходного HLS (часть адреса потока)', 'LIVE_SECRET', settings.LIVE_SECRET, {type: 'password', autocomplete: 'off'});
  const rotate = action('Сменить секрет HLS', () => dialog('Сменить секрет HLS', close => [
    el('p', {}, 'Существующие ссылки с общим секретом перестанут работать. Ссылки зрителей не затрагиваются.'),
    bar(action('Отмена', close), action('Подтвердить', async () => {
      const result = await api('/settings/rotate-live-secret', 'POST');
      secret.querySelector('input').value = result.secret;
      close();
      tell('Секрет HLS изменён');
    }, true)),
  ]));
  const settingsForm = form(async data => {
    const values = Object.fromEntries([...data].filter(([key]) => /^[A-Z_]+$/.test(key)));
    values.CATEGORIES = JSON.stringify(values.CATEGORIES.split('\n').map(part => part.trim()).filter(Boolean));
    values.SERVICE_DEVICES = JSON.stringify([...list.children].map(box =>
      Object.fromEntries([...box.querySelectorAll('input')].filter(input => input.name !== 'password').map(input => [input.name, input.value.trim()])))
      .filter(item => item.login || item.mac));
    await api('/settings', 'PUT', values);
    tell('Настройки ТВ-каналов сохранены');
  },
  el('h2', {}, 'Вход в портал Stalker (служебные MAC)'),
  grid(field('Адрес Stalker', 'PORTAL_URL', settings.PORTAL_URL, {type: 'url'})),
  categoriesBox,
  el('p', {className: 'muted'}, 'Кнопка «Создать MAC и логин в Stalker (кинозал)» сама создаёт в портале логин «Кинозал N» (тариф VideoClub, пароль = логин, MAC/серийный/ID сразу) — вводить ничего не нужно. ',
    'Каждый MAC — отдельный служебный вход в портал для фильмов ТВ-каналов. Введите логин и пароль, созданные оператором в Stalker, и нажмите «Подключить к порталу»: MAC, серийный номер и Device ID создадутся сами, портал их запомнит, дальше вход идёт только по ним. Пароль не сохраняется.'),
  list, scanSelect,
  bar(action('Добавить MAC', () => addDevice({})), action('Создать MAC и логин в Stalker (кинозал)', async () => {
    if (!confirm('Создать в портале Stalker новый служебный логин кинозала (тариф VideoClub) и сразу добавить его MAC сюда?')) return;
    const created = await api('/stalker/kino', 'POST');
    addDevice({login: created.login, mac: created.mac, serial: created.serial, device_id: created.device_id, device_id2: created.device_id2});
    await api('/settings', 'PUT', {SERVICE_DEVICES: JSON.stringify(connectedDevices())});
    tell('Создан «Кинозал ' + created.number + '»: логин ' + created.login + ' (пароль = логин), MAC ' + created.mac + '. Сохранено.');
  }, true), action('Проверить все MAC на портале', async () => {
    const results = await api('/settings/test-service-devices', 'POST');
    tell(results.map(item => item.login + ': ' + item.message).join(' · '), results.some(item => !item.ok));
  })),
  el('h2', {}, 'Выходной поток и ссылки'),
  grid(secret, field('Публичный адрес для плейлиста (например https://panel.mlist.bid)', 'PUBLIC_URL', settings.PUBLIC_URL, {type: 'url', placeholder: 'пусто — берётся адрес, по которому открыта панель'})),
  bar(action('Показать или скрыть секрет', () => {
    const input = secret.querySelector('input');
    input.type = input.type === 'password' ? 'text' : 'password';
  }), action('Копировать секрет', () => copy(secret.querySelector('input').value)), rotate),
  grid(field('Главный токен каналов оператора (предпросмотр и проверка потоков)', 'PREVIEW_TOKEN', settings.PREVIEW_TOKEN, {type: 'password', autocomplete: 'off'}),
    field('IP или сети Flussonic через пробел (ограничивает только общий секрет)', 'LIVE_IPS', settings.LIVE_IPS),
    field('CORS origins через пробел', 'LIVE_CORS', settings.LIVE_CORS)),
  el('h2', {}, 'EPG'),
  grid(field('Часовой пояс для воскресного обновления EPG (21:00)', 'EPG_TIMEZONE', settings.EPG_TIMEZONE)),
  el('p', {className: 'muted'}, 'EPG публикуется на 14 дней вперёд и обновляется каждое воскресенье в 21:00, а также сразу при любом изменении канала: создании, смене настроек, запуске, остановке, сбое, добавлении или перестановке фильмов.'),
  bar(submit()));
  return {node: el('div', {className: 'stack'}, el('h1', {}, 'Настройки ТВ-каналов'),
    el('p', {className: 'muted'}, 'Здесь всё, что относится к ТВ-каналам: MAC-адреса портала, выходной поток, EPG. Остальные настройки (Telegram, приложение, пароль) — в разделе «Настройки».'),
    usage, autoCard, card(settingsForm), await dayLogs())};
}

// Журнал каналов за сутки: какой фильм шёл, с какими дорожками, когда и почему был пропущен. Хранится 24 часа, потом удаляется.
async function dayLogs() {
  const channels = await api('/channels');
  const choice = el('select', {}, el('option', {value: ''}, 'Все каналы'), ...channels.map(item => el('option', {value: item.id}, item.name)));
  const problems = el('input', {type: 'checkbox'});
  const output = el('div', {});
  const bad = /завис|Пропуск|мультиплексор|остановил|сбой|ошибк|Недоступ|лимит/i;
  async function load() {
    const rows = await api('/logs/day?channel_id=' + encodeURIComponent(choice.value));
    const shown = problems.checked ? rows.filter(row => bad.test(row.message)) : rows;
    output.replaceChildren(shown.length ? table(['Время', 'Канал', 'Событие'], shown.map(row => [displayTime(row.at), row.name || row.channel, row.message]))
      : el('p', {className: 'muted'}, problems.checked ? 'Проблем за сутки не было.' : 'Записей пока нет.'));
  }
  choice.addEventListener('change', load);
  problems.addEventListener('change', load);
  await load();
  return card(el('h2', {}, 'Журнал за сутки'),
    el('p', {className: 'muted'}, 'Что шло в эфире за последние 24 часа: фильм, разрешение, звуковые дорожки, пропуски и зависания (с текстом ошибки ffmpeg). Записи старше суток удаляются сами; журнал небольшой и систему не нагружает.'),
    bar(el('label', {}, 'Канал: ', choice), el('label', {}, problems, ' только проблемы'), action('Обновить', load)), output);
}
