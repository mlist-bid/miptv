// Раздел «EPG KIT»: наборы каналов, импорт конфигурации KIT, сбор программы с сайтов и выдача XMLTV.
import {action, api, bar, card, check, copy, el, field, form, grid, select, submit, table, tell, upload} from './common.js';

const FULL = {day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit'};
const TIME_ONLY = {hour: '2-digit', minute: '2-digit'};
const stamp = v => v ? new Date(v * 1000).toLocaleString('ru-RU', FULL) : '—';
const num = v => v == null ? '—' : Number(v).toLocaleString('ru-RU');
const STATE_TEXT = {working: 'качает', pause: 'пауза между запросами', slow: 'сайт долго отвечает', stopping: 'останавливается…'};
// живой прогресс сбора: процент, этап, каналы, запросы, мегабайты и «жив ли сбор»
function liveLine(pr) {
  if (!pr) return null;
  const bits = [];
  if (pr.source_total > 1) bits.push('источник ' + pr.source_idx + ' из ' + pr.source_total);
  if (pr.channels_total) bits.push('каналов ' + pr.channels_done + ' из ' + pr.channels_total + (pr.channels_failed ? ' (с ошибкой ' + pr.channels_failed + ')' : ''));
  bits.push('запросов ' + pr.requests + ', скачано ' + pr.mb.toLocaleString('ru-RU') + ' МБ');
  bits.push('идёт ' + Math.floor(pr.elapsed_s / 60) + ' мин ' + (pr.elapsed_s % 60) + ' с');
  const alive = pr.state === 'slow' ? 'bad' : pr.state === 'stopping' ? 'muted' : 'ok';
  const stateTxt = (STATE_TEXT[pr.state] || '') + (pr.waiting_s >= 5 ? ' (ответа нет ' + pr.waiting_s + ' с)' : pr.state === 'pause' ? '' : '');
  return el('div', {className: 'kit-live'},
    el('div', {}, el('progress', {value: pr.percent, max: 100}), ' ' + pr.percent + '% · ' + (pr.what || ''), ' · ', el('span', {className: alive}, stateTxt)),
    el('div', {className: 'muted'}, bits.join(' · ')),
    pr.last_url ? el('div', {className: 'muted kit-liveurl'}, 'сейчас: ' + pr.last_url) : null);
}
const heading = (title, ...actions) => el('div', {className: 'bar spread'}, el('h1', {}, title), bar(...actions.filter(Boolean)));
const muted = text => el('p', {className: 'muted'}, text);
const bytes = v => {
  if (v == null) return '—';
  const u = ['Б', 'КБ', 'МБ', 'ГБ'];
  let n = Number(v), i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (n >= 100 || i === 0 ? n.toFixed(0) : n.toFixed(1)) + ' ' + u[i];
};

function ago(seconds) {
  if (seconds == null) return '';
  const s = Math.max(0, Math.round(Date.now() / 1000 - seconds));
  if (s < 90) return 'только что';
  if (s < 5400) return Math.round(s / 60) + ' мин назад';
  if (s < 172800) return Math.round(s / 3600) + ' ч назад';
  return Math.round(s / 86400) + ' дн. назад';
}

function freshnessBadge(pack) {
  if (pack.running) {
    const box = el('span', {className: 'epg-status'}, '⏳ Идёт сбор…');
    box.dataset.state = 'wait';
    return box;
  }
  if (!pack.last_build_at) {
    const box = el('span', {className: 'epg-status'}, 'Ещё не собирался');
    box.dataset.state = 'wait';
    return box;
  }
  const ageH = (Date.now() / 1000 - pack.last_build_at) / 3600;
  const text = 'обновлён ' + ago(pack.last_build_at) + ' (' + stamp(pack.last_build_at) + ')';
  // зелёная галочка — скачано без ошибок; жёлтый знак — скачано, но с ошибками; красный крестик — не скачано ничего
  const st = pack.status || (pack.last_build_ok === 0 ? 'fail' : 'ok');
  const mark = st === 'fail' ? '✗ Не скачано · ' : st === 'warn' ? '⚠ Скачано с ошибками · ' : ageH < 26 ? '✓ ' : '⚠ ';
  const box = el('span', {className: 'epg-status'}, mark + text);
  if (st === 'fail' || ageH >= 72) box.dataset.state = 'late';
  else if (st === 'warn' || ageH >= 26) box.dataset.state = 'wait';
  else box.dataset.state = 'done';
  return box;
}

// Часовые пояса цифрами, как в КИТ (+1, +2 …); переход на летнее время учитывается автоматически
const TZ_OPTIONS = [
  ['Atlantic/Reykjavik', 'UTC+0 · Лондон, Лиссабон, Рейкьявик'],
  ['Europe/London', 'UTC+0/+1 · Великобритания, Ирландия (лето +1)'],
  ['Europe/Berlin', 'UTC+1 · Центральная Европа: Берлин, Рим, Париж, Варшава, Белград'],
  ['Europe/Kyiv', 'UTC+2 · Киев, Бухарест, София, Афины, Рига, Вильнюс, Хельсинки'],
  ['Europe/Moscow', 'UTC+3 · Москва, Минск, Стамбул, Эр-Рияд'],
  ['Asia/Dubai', 'UTC+4 · Дубай, Баку, Ереван, Тбилиси, Самара'],
  ['Asia/Tashkent', 'UTC+5 · Ташкент, Алма-Ата, Екатеринбург'],
  ['Asia/Bishkek', 'UTC+6 · Бишкек, Омск, Дакка'],
  ['Asia/Bangkok', 'UTC+7 · Бангкок, Новосибирск, Джакарта'],
  ['Asia/Shanghai', 'UTC+8 · Пекин, Сингапур, Иркутск'],
  ['Asia/Tokyo', 'UTC+9 · Токио, Сеул'],
  ['Australia/Brisbane', 'UTC+10 · Брисбен, Владивосток'],
  ['Asia/Kolkata', 'UTC+5:30 · Индия'],
  ['America/Sao_Paulo', 'UTC−3 · Бразилия (Сан-Паулу)'],
  ['America/Halifax', 'UTC−4 · Канада (Атлантика)'],
  ['America/New_York', 'UTC−5/−4 · США, Канада: Нью-Йорк, Торонто'],
  ['America/Chicago', 'UTC−6/−5 · Чикаго, Мехико'],
  ['America/Denver', 'UTC−7/−6 · Денвер'],
  ['America/Los_Angeles', 'UTC−8/−7 · Лос-Анджелес, Ванкувер'],
];
function tzOptions(current) {
  const list = TZ_OPTIONS.slice();
  if (current && !list.some(([v]) => v === current)) list.push([current, current + ' (особый пояс)']);
  return list;
}
function utcOffsetLabel(tz) {
  if (!tz) return 'пояс не задан';
  try {
    const part = new Intl.DateTimeFormat('en', {timeZone: tz, timeZoneName: 'shortOffset'}).formatToParts(new Date()).find(x => x.type === 'timeZoneName');
    return String(part?.value || tz).replace('GMT', 'UTC');
  } catch { return tz || 'пояс не задан'; }
}

const DAY_NAMES = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];
// «1=9:30|2+5=10:30» — своё время на каждый день недели (1=пн … 7=вс)
function parseDayTimes(hours) {
  const out = {};
  const text = String(hours || '');
  if (!text.includes('=')) return null;
  text.split('|').forEach(g => {
    const [d, t] = g.split('=');
    String(d || '').split(/[+,;\s]+/).map(Number).filter(x => x >= 1 && x <= 7).forEach(x => { out[x] = (t || '').trim(); });
  });
  return out;
}
const fmtTimes = hours => String(hours || '9').split(/[,;]/).map(x => x.trim()).filter(Boolean).map(x => {
  const m = x.match(/^(\d{1,2})(?:\s*[:.]\s*(\d{1,2}))?$/);
  return m ? m[1] + ':' + String(m[2] || 0).padStart(2, '0') : x;
}).join(', ');
function scheduleText(days, hours) {
  const per = parseDayTimes(hours);
  if (per) {
    return Object.keys(per).map(Number).sort((a, b) => a - b).map(d => DAY_NAMES[d - 1] + ' в ' + fmtTimes(per[d])).join(', ');
  }
  const set = String(days || '').split(',').map(x => Number(x)).filter(x => x >= 1 && x <= 7);
  const d = set.length && set.length < 7 ? set.map(x => DAY_NAMES[x - 1]).join(', ') : 'ежедневно';
  return d + ' в ' + fmtTimes(hours);
}

// Окно выбора дней недели и часов (общее для набора и источника). onSave получает {schedule_days, schedule_hours}.
// Два режима: одно время для всех выбранных дней или своё время у каждого дня (Пн 9:30, Вт/Пт 10:30).
function scheduleDialog(host, title, days, hours, onSave, allowEmptyHours = false) {
  const perInit = parseDayTimes(hours);
  const chosen = new Set(perInit ? Object.keys(perInit).map(Number) : String(days || '').split(',').map(x => Number(x)).filter(Boolean));
  const boxes = DAY_NAMES.map((n, i) => {
    const input = el('input', {type: 'checkbox', checked: perInit ? chosen.has(i + 1) : (!chosen.size || chosen.has(i + 1))});
    const time = el('input', {value: perInit ? (perInit[i + 1] || '') : '', placeholder: 'напр. 9:30', size: 9, style: 'width:90px'});
    return {i: i + 1, input, time, node: el('label', {className: 'kit-day'}, input, n), row: el('div', {className: 'bar'}, el('b', {style: 'min-width:34px'}, n), time)};
  });
  const hoursInput = el('input', {value: perInit ? '' : (hours || ''), placeholder: allowEmptyHours ? 'как у набора' : '9 или 7:30'});
  const perBox = el('input', {type: 'checkbox', checked: !!perInit});
  const simple = el('div', {}, el('div', {className: 'bar'}, boxes.map(b => b.node)), el('label', {}, 'Время (часы:минуты)', hoursInput));
  const perDay = el('div', {}, muted('У каждого дня своё время. Пустое время = в этот день не обновлять.'), ...boxes.map(b => b.row));
  const sync = () => { simple.hidden = perBox.checked; perDay.hidden = !perBox.checked; };
  perBox.addEventListener('change', sync); sync();
  setTimeout(() => host.scrollIntoView({block: 'center', behavior: 'smooth'}), 30);
  host.replaceChildren(card(
    el('h2', {}, title),
    muted('Отметьте дни недели, когда обновлять, и время: часы и минуты (например 9 или 7:30; можно несколько через запятую: 4:15, 16:30). Все дни отмечены = каждый день. Время — по часовому поясу набора.'),
    el('label', {className: 'kit-day'}, perBox, 'Своё время для каждого дня недели (например Пн 9:30, Вт и Пт 10:30)'),
    simple, perDay,
    bar(
      action('Сохранить', async () => {
        if (perBox.checked) {
          const groups = new Map();
          boxes.forEach(b => { const t = b.time.value.trim(); if (t) groups.set(t, [...(groups.get(t) || []), b.i]); });
          if (!groups.size) throw new Error('Впишите время хотя бы для одного дня');
          const picked = [...groups.values()].flat().sort((a, b) => a - b);
          await onSave({schedule_days: picked.length === 7 ? '' : picked.join(','), schedule_hours: [...groups].map(([t, ds]) => ds.join('+') + '=' + t).join('|')});
        } else {
          const picked = boxes.filter(b => b.input.checked).map(b => b.i);
          if (!picked.length) throw new Error('Отметьте хотя бы один день');
          await onSave({schedule_days: picked.length === 7 ? '' : picked.join(','), schedule_hours: hoursInput.value.trim()});
        }
        host.replaceChildren();
      }, true),
      action('Отмена', () => host.replaceChildren()))));
}

let usedSlugs = new Set();   // наборы, чей адрес уже прописан в Stalker (страница «ЭПГ для Сталкер портала»)
async function loadUsed() {
  try { usedSlugs = new Set((await api('/stalker/epgsite/used')).slugs); } catch { /* Stalker недоступен — без отметки */ }
}
const ZONES = [
  ['', 'Нет — сдвиг только вручную'],
  ['Asia/Yerevan', 'Ереван (UTC+4, без перехода на летнее время)'], ['Asia/Tbilisi', 'Тбилиси (UTC+4, без перехода)'], ['Asia/Baku', 'Баку (UTC+4, без перехода)'],
  ['Europe/Moscow', 'Москва, Минск (UTC+3, без перехода)'], ['Europe/Istanbul', 'Стамбул (UTC+3, без перехода)'], ['Asia/Dubai', 'Дубай (UTC+4, без перехода)'],
  ['Asia/Tashkent', 'Ташкент (UTC+5, без перехода)'], ['Asia/Almaty', 'Алма-Ата (UTC+5, без перехода)'], ['Asia/Bishkek', 'Бишкек (UTC+6, без перехода)'],
  ['Asia/Kolkata', 'Индия (UTC+5:30, без перехода)'], ['Asia/Ulaanbaatar', 'Монголия (UTC+8, без перехода)'],
  ['Europe/Berlin', 'Берлин, Рим, Париж (ЕС: переход последнее воскр. марта и октября)'], ['Europe/Kyiv', 'Киев, Бухарест, Афины (ЕС-переход)'], ['Europe/London', 'Лондон, Лиссабон (ЕС-переход)'],
  ['Asia/Jerusalem', 'Израиль (переход: пятница перед последним воскр. марта → последнее воскр. октября)'], ['America/New_York', 'США, Канада восток (2-е воскр. марта → 1-е воскр. ноября)'],
];
const DST_HELP = [
  ['Не переходят на летнее время', 'Россия, Беларусь, Турция, Армения, Грузия, Азербайджан, Казахстан, Узбекистан, Киргизия, Индия, Китай, Япония, ОАЭ, Монголия'],
  ['ЕС и соседи (последнее воскресенье марта → последнее воскресенье октября)', 'Германия, Франция, Италия, Испания, Польша, Скандинавия, Украина, Молдова, Румыния, Болгария, Греция, Великобритания'],
  ['Израиль', 'пятница перед последним воскресеньем марта → последнее воскресенье октября'],
  ['США и Канада', 'второе воскресенье марта → первое воскресенье ноября'],
];
const shiftText = v => !Number(v) ? '' : 'сдвиг ' + (v > 0 ? '+' : '−') + String(Math.abs(v)).replace('.', ',') + ' ч';

// Сдвиг времени передач в часах (минус — раньше, плюс — позже). Применяется при выпуске файла, заново собирать с сайтов не нужно.
function shiftDialog(host, title, hint, value, onSave) {
  const input = el('input', {type: 'number', step: '0.25', min: '-24', max: '24', value: String(value || 0), 'aria-label': 'Сдвиг в часах'});
  setTimeout(() => host.scrollIntoView({block: 'center', behavior: 'smooth'}), 30);
  host.replaceChildren(card(
    el('h2', {}, title),
    muted(hint),
    el('div', {className: 'bar'}, [-5, -4, -3, -2, -1, 0, 1, 2, 3, 4, 5].map(n => action((n > 0 ? '+' : n < 0 ? '−' : '') + Math.abs(n), () => { input.value = String(n); }))),
    el('label', {}, 'Часов (можно 0,5; 0,25)', input),
    bar(
      action('Сохранить', async () => {
        const hours = Number(String(input.value).replace(',', '.'));
        if (!Number.isFinite(hours) || hours < -24 || hours > 24) throw new Error('Сдвиг: число часов от −24 до +24');
        await onSave(hours);
        host.replaceChildren();
      }, true),
      action('Отмена', () => host.replaceChildren()))));
}

const urlCell = url => el('div', {className: 'bar'}, el('code', {}, url), action('Копировать', () => copy(url)));

// Легенда отметок каналов (одна на все вкладки)
function legend() {
  const item = (cls, text, hint) => el('span', {className: 'kit-legend-item'}, el('span', {className: 'badge kit-chip ' + cls}, text), ' ' + hint);
  return el('div', {className: 'bar kit-legend'},
    item('success', 'Ok', 'программа есть минимум на 3 дня'),
    item('warn', 'мало', 'программа есть, но кончается раньше 3 дней'),
    item('alert', 'Er', 'программы нет совсем (канал на сайте пропал или не открылся)'),
    item('', 'выкл', 'канал отключён, в файл не попадает'),
    item('new', 'NEW', 'новый канал на сайте, его вы ещё не смотрели'));
}

// ---------- список наборов (#epg/kit) ----------
async function packsListView() {
  // страница рисуется сразу по наборам и настройкам; «используется в Stalker» и счётчик новинок догружаются потом и не задерживают её
  let [data, opts] = await Promise.all([api('/kit/packs'), api('/kit/options')]);
  let noveltyCount = 0;
  const holder = el('div', {className: 'stack'});
  const modalHost = el('div', {className: 'stack'});
  let timer = null;

  async function openOptions() {
    const o = await api('/kit/options');
    const chosen = new Set(String(o.default_days || '').split(',').map(x => Number(x)).filter(Boolean));
    const dayBoxes = DAY_NAMES.map((n, i) => ({i: i + 1, input: el('input', {type: 'checkbox', checked: !chosen.size || chosen.has(i + 1)}), name: n}));
    const val = (name, v, attrs = {}) => field(name, 'f_' + name, v, attrs);
    setTimeout(() => modalHost.scrollIntoView({block: 'start', behavior: 'smooth'}), 30);
    modalHost.replaceChildren(card(
      el('h2', {}, 'Параметры EPG KIT'),
      muted('Общие настройки, как в окне «Параметры» программы КИТ. Часы, дни и пояс ниже подставляются в НОВЫЕ наборы; у существующих наборов своё расписание (кнопка «Расписание»).'),
      form(async fd => {
        const picked = dayBoxes.filter(b => b.input.checked).map(b => b.i);
        if (!picked.length) throw new Error('Отметьте хотя бы один день недели');
        await api('/kit/options', 'PUT', {
          default_tz: String(fd.get('default_tz') || '').trim(),
          default_hours: String(fd.get('default_hours') || '').trim(),
          default_days: picked.length === 7 ? '' : picked.join(','),
          days_ahead: Number(fd.get('days_ahead') || 7),
          request_pause: Number(String(fd.get('request_pause') || '0.4').replace(',', '.')),
          channel_workers: Number(fd.get('channel_workers') || 3),
          desc_mode: String(fd.get('desc_mode') || 'full'),
          desc_chars: Number(fd.get('desc_chars') || 0),
          desc_dot: fd.get('desc_dot') === 'on',
        });
        tell('Параметры сохранены. Описания и точка применятся при следующей сборке файла.');
        modalHost.replaceChildren();
      },
      el('h3', {}, 'Для новых наборов'),
      grid(
        select('Часовой пояс (по умолчанию)', 'default_tz', tzOptions(o.default_tz), o.default_tz),
        field('Время автосбора (часы:минуты, например 9 или 7:30; несколько через запятую)', 'default_hours', o.default_hours),
      ),
      el('div', {className: 'bar'}, el('span', {}, 'Дни автосбора:'), dayBoxes.map(b => el('label', {className: 'kit-day'}, b.input, b.name))),
      el('h3', {}, 'Сбор'),
      grid(
        field('На сколько дней вперёд собирать (1–21; 14 = «на следующую неделю»)', 'days_ahead', String(o.days_ahead), {type: 'number', min: '1', max: '21'}),
        field('Пауза между запросами к сайту, секунд (больше — бережнее к сайтам, дольше сбор)', 'request_pause', String(o.request_pause)),
        field('Сколько каналов одного сайта качать одновременно (1–6; больше — быстрее, но нагрузка на сайт и сервер выше)', 'channel_workers', String(o.channel_workers || 3)),
      ),
      el('h3', {}, 'Описание передач в файле'),
      grid(
        select('Описание', 'desc_mode', [['full', 'Писать описание'], ['none', 'Без описаний (файл легче)']], o.desc_mode),
        field('Обрезать описание до N символов (0 — не обрезать)', 'desc_chars', String(o.desc_chars), {type: 'number', min: '0'}),
      ),
      check('Добавлять точку в конце описания', 'desc_dot', o.desc_dot),
      bar(submit('Сохранить'), action('Отмена', () => modalHost.replaceChildren()))),
    ));
  }

  async function openNewPack() {
    const o = await api('/kit/options');
    modalHost.replaceChildren(card(
      el('h2', {}, 'Новый набор каналов'),
      form(async fd => {
        const title = String(fd.get('title') || '').trim();
        const slug = String(fd.get('slug') || '').trim() || null;
        const tz = String(fd.get('tz') || 'Europe/Kyiv').trim();
        const schedule_hours = String(fd.get('schedule_hours') || '9').trim();
        const stalker_prefix = String(fd.get('stalker_prefix') || '').trim();
        const group_name = String(fd.get('group_name') || '').trim();
        const created = await api('/kit/packs', 'POST', {title, slug, tz, schedule_hours, stalker_prefix, group_name});
        if (o.default_days) await api('/kit/packs/' + created.id, 'PATCH', {schedule_days: o.default_days});
        tell('Набор «' + created.title + '» создан');
        location.hash = '#epg/kit/' + created.id;
      },
      grid(
        field('Название набора (например, Украина или Италия)', 'title', '', {required: true, placeholder: 'Украина'}),
        field('Короткое имя файла (латиницей, можно пусто)', 'slug', '', {placeholder: 'ukraine'}),
        select('Часовой пояс', 'tz', tzOptions(o.default_tz || 'Europe/Kyiv'), o.default_tz || 'Europe/Kyiv'),
        field('Час ежедневного сбора (0–23, можно несколько через запятую)', 'schedule_hours', o.default_hours || '9', {placeholder: '9'}),
        field('Префикс ID каналов на выходе (добавится к каждому каналу в XML, например UA_)', 'stalker_prefix', '', {placeholder: 'UA_'}),
        field('Группа (папка) на главной, можно пусто', 'group_name', '', {placeholder: 'Балканы'}),
      ),
      bar(submit('Создать набор'), action('Отмена', () => modalHost.replaceChildren()))),
    ));
  }

  // ZIP без сжатия, собранный прямо в браузере: из выбранной папки берутся только нужные файлы
  const CRC = (() => { const t = new Uint32Array(256); for (let n = 0; n < 256; n++) { let c = n; for (let k = 0; k < 8; k++) c = c & 1 ? 0xEDB88320 ^ (c >>> 1) : c >>> 1; t[n] = c >>> 0; } return t; })();
  const crc32 = u8 => { let c = 0xFFFFFFFF; for (let i = 0; i < u8.length; i++) c = CRC[(c ^ u8[i]) & 255] ^ (c >>> 8); return (c ^ 0xFFFFFFFF) >>> 0; };
  async function zipFiles(items) {   // items: [{name, file}]
    const enc = new TextEncoder(), parts = [], central = [];
    let offset = 0;
    for (const {name, file} of items) {
      const data = new Uint8Array(await file.arrayBuffer()), nm = enc.encode(name), crc = crc32(data);
      const local = new DataView(new ArrayBuffer(30));
      local.setUint32(0, 0x04034b50, true); local.setUint16(4, 20, true); local.setUint16(6, 0x0800, true); local.setUint16(8, 0, true);
      local.setUint32(14, crc, true); local.setUint32(18, data.length, true); local.setUint32(22, data.length, true); local.setUint16(26, nm.length, true);
      parts.push(local.buffer, nm, data);
      const cen = new DataView(new ArrayBuffer(46));
      cen.setUint32(0, 0x02014b50, true); cen.setUint16(4, 20, true); cen.setUint16(6, 20, true); cen.setUint16(8, 0x0800, true);
      cen.setUint32(16, crc, true); cen.setUint32(20, data.length, true); cen.setUint32(24, data.length, true); cen.setUint16(28, nm.length, true); cen.setUint32(42, offset, true);
      central.push(cen.buffer, nm);
      offset += 30 + nm.length + data.length;
    }
    const csize = central.reduce((n, x) => n + (x.byteLength ?? x.length), 0);
    const end = new DataView(new ArrayBuffer(22));
    end.setUint32(0, 0x06054b50, true); end.setUint16(8, items.length, true); end.setUint16(10, items.length, true); end.setUint32(12, csize, true); end.setUint32(16, offset, true);
    return new Blob([...parts, ...central, end.buffer], {type: 'application/zip'});
  }
  // из папки KIT нужны только settings.xml, epg.db и текстовые скрипты (.ini/.txt) + provider.db внутри Providers; Chromium и exe пропускаем
  const wanted = path => {
    const low = path.toLowerCase();
    if (low.includes('chromium')) return false;
    return /(^|\/)(settings\.xml|epg\.db)$/.test(low) || /\.(ini|txt)$/.test(low) || /(^|\/)providers\/[^/]+\/provider\.db$/.test(low);
  };

  function openImport() {
    const dirInput = el('input', {type: 'file', webkitdirectory: true, multiple: true});
    const fileInput = el('input', {type: 'file', name: 'zip', accept: '.zip'});
    const info = el('p', {className: 'muted'}, 'Папка не выбрана.');
    dirInput.addEventListener('change', () => {
      const list = [...dirInput.files].filter(f => wanted(f.webkitRelativePath));
      const root = dirInput.files[0]?.webkitRelativePath.split('/')[0] || '';
      const mb = list.reduce((n, f) => n + f.size, 0) / 1048576;
      info.textContent = dirInput.files.length ? `Папка «${root}»: найдено нужных файлов ${list.length} (${mb.toFixed(1)} МБ) из ${dirInput.files.length}. Остальное (Chromium, exe) загружаться не будет.` : 'Папка не выбрана.';
    });
    const packOptions = [['', 'Создать новый набор'], ...data.packs.map(p => [String(p.id), 'Дополнить: ' + p.title])];
    modalHost.replaceChildren(card(
      el('h2', {}, 'Импорт из «КИТ Интернет телепрограмма»'),
      el('ol', {className: 'kit-steps'}, [
        'Нажмите «Выбрать папку KIT» и укажите на своём компьютере папку программы KIT (где лежат settings.xml, epg.db и папка Providers). Браузер спросит «Загрузить файлы?» — согласитесь: сами файлы никуда не уходят, кроме нужных.',
        'Выберите, куда добавить: «Создать новый набор» (впишите название, например Украина) или «Дополнить: …» уже существующий.',
        'Нажмите «Импортировать». Откроется страница набора с источниками и каналами. Затем нажмите «Собрать» у набора.'].map(t => el('li', {}, t))),
      muted('Нет папки целиком, а есть только скрипт одного сайта (папка с schedule.ini и channels.ini, например из облака mail.ru)? Выберите её так же или упакуйте в ZIP и выберите архив ниже; название набора тогда оставьте пустым — скрипт появится в «Скрипты сайтов», а подключить его можно в наборе: «Источники» → «Тип источника: Сайт по скрипту KIT» → «Скрипт KIT».'),
      form(async fd => {
        const title = String(fd.get('title') || '').trim();
        const slug = String(fd.get('slug') || '').trim();
        const packId = String(fd.get('pack_id') || '').trim();
        const grp = String(fd.get('group') || '').trim();
        let file = fileInput.files?.[0];
        if (!file && dirInput.files.length) {
          const items = [...dirInput.files].filter(f => wanted(f.webkitRelativePath)).map(f => ({name: f.webkitRelativePath.split('/').slice(1).join('/'), file: f}));
          if (!items.length) throw new Error('В выбранной папке нет settings.xml, epg.db и скриптов (.ini) — выберите папку программы KIT');
          tell('Упаковываю нужные файлы…');
          file = await zipFiles(items);
        }
        if (!file) throw new Error('Сначала выберите папку KIT (или ZIP-архив)');
        const qs = new URLSearchParams();
        if (title) qs.set('title', title);
        if (slug) qs.set('slug', slug);
        if (packId) qs.set('pack_id', packId);
        if (grp) qs.set('group', grp);
        const res = await upload('/kit/import' + (qs.toString() ? '?' + qs : ''), file);
        modalHost.replaceChildren();
        if (!res.pack) {
          tell(`Добавлено скриптов сайтов: ${res.providers_imported} (${res.providers.join(', ')}). Набор не создан — подключите скрипт в источнике набора.`);
          location.hash = '#epg/kit/scripts';
          return;
        }
        tell(`Импортировано: скриптов ${res.providers_imported}, каналов ${res.channels_processed}`);
        location.hash = '#epg/kit/' + res.pack.id;
      },
      el('h3', {}, 'Шаг 1. Что импортировать'),
      el('label', {}, 'Папка KIT на вашем компьютере', dirInput), info,
      el('details', {}, el('summary', {}, 'Или выбрать готовый ZIP-архив вместо папки'), el('label', {}, 'ZIP-архив', fileInput)),
      el('h3', {}, 'Шаг 2. Куда добавить'),
      grid(
        select('Набор', 'pack_id', packOptions, ''),
        field('Название нового набора', 'title', '', {placeholder: 'Украина'}),
        field('Короткое имя файла (латиницей, необязательно)', 'slug', '', {placeholder: 'ukraine'}),
        field('Группа (папка), необязательно', 'group', '', {placeholder: 'Балканы'}),
      ),
      bar(submit('Импортировать'), action('Отмена', () => modalHost.replaceChildren()))),
    ));
  }

  const refresh = async () => { [data, opts] = await Promise.all([api('/kit/packs'), api('/kit/options')]); paint(); };
  const knownGroups = packs => [...new Set([...(opts.groups || []), ...packs.map(p => p.group_name || '').filter(Boolean)])].sort((x, y) => x.localeCompare(y, 'ru'));

  async function setGroups(list) { opts = await api('/kit/options', 'PUT', {groups: list}); }
  async function newGroup() {
    const name = (prompt('Название новой группы (например: Русские каналы, Фильмы):') || '').trim();
    if (!name) return;
    await setGroups([...(opts.groups || []), name]);
    tell('Группа «' + name + '» создана. Переносите наборы в неё списком «Группа» у набора.');
    await refresh();
  }

  const selected = new Set();
  const CARD_TIPS = {
    'Удалить': 'Удалить набор целиком: каналы, источники, программу и файл XML. Перед удалением спросит подтверждение.',
    '⏹ Стоп': 'Остановить сбор этого набора. Уже собранное сохранится.',
    'Собрать': 'Скачать телепрограмму всех источников набора и пересобрать XML-файл.',
    'Стереть передачи': 'Удалить собранные передачи набора (каналы и настройки остаются). Потом нажмите «Собрать».',
    'Открыть': 'Открыть набор: источники, каналы, программа, сборы.',
    'Сверить со Stalker': 'Прочитать из Stalker ID каналов (только чтение, на портале ничего не меняется) и найти пару каждому каналу набора по названию.',
    'Показать ошибки': 'Снова показывать ошибки набора красным.',
    'Скрыть ошибки': 'Ошибки набора станут жёлтыми «известные проблемы», набор продолжит собираться.',
    'Новые каналы': 'Проверить сайты-источники: появились ли новые или переименованные каналы.',
    'Расписание': 'Когда набор собирается сам: дни недели и час.',
    'Выключить': 'Выключенный набор не собирается сам и не проверяется.',
    'Включить': 'Включить набор: автосбор и проверка снова идут.',
    'Переименовать': 'Изменить название набора (адрес файла не меняется).',
    'Причина ошибки': 'Показать, какие каналы не скачались и почему.',
    'Копировать': 'Скопировать адрес XML-файла набора.',
  };
  function packCard(p, groups) {
    const node = packCardRaw(p, groups);
    node.querySelectorAll('button, a.button').forEach(b => { if (!b.title && CARD_TIPS[b.textContent.trim()]) b.title = CARD_TIPS[b.textContent.trim()]; });
    return node;
  }
  function packCardRaw(p, groups) {
    const groupSel = el('select', {className: 'kit-groupsel', title: 'Переместить набор в группу'},
      el('option', {value: ''}, 'Без группы'),
      groups.map(g => el('option', {value: g}, g)),
      el('option', {value: '__new'}, '➕ Новая группа…'));
    groupSel.value = p.group_name || '';
    groupSel.addEventListener('change', async () => {
      let g = groupSel.value;
      if (g === '__new') {
        g = (prompt('Название новой группы:') || '').trim();
        if (!g) { groupSel.value = p.group_name || ''; return; }
        await setGroups([...(opts.groups || []), g]);
      }
      try { await api('/kit/packs/' + p.id, 'PATCH', {group_name: g}); tell('Набор «' + p.title + '» перенесён' + (g ? ' в «' + g + '»' : ' из группы')); }
      catch (e) { tell(e.message, true); }
      await refresh();
    });
    const lr = p.last_run;
    return el('article', {className: 'kit-pack' + (p.enabled ? '' : ' off')},
      el('div', {className: 'kit-pack-main'},
        el('label', {className: 'kit-pick'}, el('input', {type: 'checkbox', checked: selected.has(p.id),
          onchange: e => { e.target.checked ? selected.add(p.id) : selected.delete(p.id); paintSel(); }}), ' отметить'),
        el('div', {className: 'bar'}, el('a', {href: '#epg/kit/' + p.id, className: 'kit-pack-title'}, p.title),
          usedSlugs.has(p.slug) ? el('span', {className: 'kit-used', title: 'Адрес этого набора уже прописан в Stalker как источник ЭПГ'}, '✓ ЭПГ используется в Stalker портале') : null,
          (p.time_shift || p.shift_zone) ? el('span', {className: 'kit-shift', title: p.shift_zone ? 'Авто-сдвиг по зоне источника ' + p.shift_zone + ' (сам учитывает летнее/зимнее время)' : 'Ручной сдвиг времени'}, (shiftText(p.time_shift) || 'сдвиг') + (p.shift_zone ? ' · авто ' + p.shift_zone.split('/').pop() : '')) : null),
        p.running && p.progress ? liveLine(p.progress) : p.running ? el('div', {className: 'muted'}, 'сбор идёт…') : null,
        el('div', {className: 'muted'}, (p.enabled ? '' : 'ВЫКЛЮЧЕН · ') + scheduleText(p.schedule_days, p.schedule_hours) + ' · время набора ' + utcOffsetLabel(p.tz)),
        p.file?.gz_exists || p.file?.xml_exists ? urlCell(p.file.gz_exists ? p.file.gz_url : p.file.xml_url) : el('span', {className: 'muted'}, 'файл ещё не собран')),
      el('div', {className: 'kit-pack-stat'},
        el('div', {}, el('strong', {}, num(p.channels_count)), ' каналов · ', el('strong', {}, num(p.programmes_count)), ' передач'),
        freshnessBadge(p),
        lr ? el('div', {className: lr.errors ? 'bad' : 'ok'},
          `Обновлено: ${lr.scope} · каналов ${num(lr.channels)}, передач ${num(lr.programmes)}` + (lr.errors ? `, ошибок ${lr.errors}` : lr.hidden_errors ? ', известные проблемы скрыты' : ', без ошибок')) : null,
        lr?.hidden_errors ? el('div', {className: 'warn'}, '⚠ Известные проблемы (скрыты из красного): ' + lr.hidden_errors) : null,
        p.stalker ? el('div', {className: p.stalker.missing ? 'warn' : 'ok'},
          `Stalker (${p.stalker.prefix || 'префикс не найден'}): найдено ${num(p.stalker.found)} из ${num(p.stalker.total)}` +
          (p.stalker.missing ? `, не найдено ${num(p.stalker.missing)}` : '') + ' · ' + stamp(p.stalker.checked_at)) : el('div', {className: 'muted'}, 'Stalker: ещё не сверялось'),
        el('div', {className: 'bar'},
          p.new_channels ? el('span', {className: 'badge kit-chip new'}, 'NEW на сайтах: ' + p.new_channels) : null,
          !p.running && !p.errors_hidden && (p.last_build_ok === 0 || lr?.errors) ? action('Причина ошибки', () => showReason(p)) : null)),
      el('div', {className: 'kit-actions'},
        p.running ? action('⏹ Стоп', async () => {
          await api('/kit/packs/' + p.id + '/stop', 'POST');
          tell('Останавливаю сбор «' + p.title + '»: запросы прервутся в течение пары секунд, собранное сохранится');
          await refresh();
        }) : action('Собрать', async () => {
          await api('/kit/packs/' + p.id + '/build', 'POST');
          tell('Запущен сбор для «' + p.title + '»');
          await refresh();
        }, true),
        action('Стереть передачи', async () => {
          if (!confirm('Стереть ВСЕ собранные передачи набора «' + p.title + '»? Каналы, источники и настройки останутся — потом нажмите «Собрать», и программа запишется заново.')) return;
          const r = await api('/kit/packs/erase', 'POST', {ids: [p.id]});
          tell(r.skipped_running.length ? 'Набор сейчас собирается — сначала нажмите «Стоп»' : 'Стёрто передач: ' + num(r.programmes_removed), !!r.skipped_running.length);
          await refresh();
        }),
        el('a', {href: '#epg/kit/' + p.id, className: 'button'}, 'Открыть'),
        action('Сверить со Stalker', async () => {
          const r = await api('/kit/packs/' + p.id + '/stalker/refresh', 'POST', {});
          tell(`«${p.title}»: префикс ${r.prefix || 'не найден'}, найдено в Stalker ${r.found} из ${r.total}, не найдено ${r.missing}, лишних в Stalker ${r.extra}`, !r.prefix);
          await refresh();
        }),
        el('a', {href: '/kit/view/' + p.slug + '/', target: '_blank', rel: 'noopener', className: 'button', title: 'Публичная страница: каналы набора, что скачано и когда обновлено'}, 'Показать сайт'),
        action(p.errors_hidden ? 'Показать ошибки' : 'Скрыть ошибки', async () => {
          await api('/kit/packs/bulk', 'POST', {action: p.errors_hidden ? 'show_errors' : 'hide_errors', ids: [p.id]});
          tell(p.errors_hidden ? 'Ошибки набора снова показываются' : 'Ошибки набора скрыты (сбор идёт как раньше)');
          await refresh();
        }),
        action('Новые каналы', async () => {
          const r = await api('/kit/packs/' + p.id + '/catalog/scan', 'POST');
          tell(`Сайты отдали каналов: ${r.total}, новых: ${r.new}` + (r.failed ? `, не открылось источников: ${r.failed} (${r.problems.join('; ')})` : ''), !!r.failed);
          await refresh();
        }),
        action('Расписание', () => scheduleDialog(modalHost, 'Расписание: ' + p.title, p.schedule_days, p.schedule_hours, async v => {
          await api('/kit/packs/' + p.id, 'PATCH', v);
          tell('Расписание сохранено');
          await refresh();
        })),
        action('Сдвиг времени', () => shiftDialog(modalHost, 'Сдвиг времени: ' + p.title,
          'Если у набора программа идёт не по тому времени, например Армения собрана по Киеву, а нужно на 2 часа раньше — укажите −2. Сдвиг у источников внутри набора прибавляется к этому.',
          p.time_shift, async hours => {
            await api('/kit/packs/' + p.id, 'PATCH', {time_shift: hours});
            tell('Сдвиг сохранён, файл набора пересобран из уже собранной программы');
            await refresh();
          })),
        action(p.enabled ? 'Выключить' : 'Включить', async () => {
          await api('/kit/packs/' + p.id, 'PATCH', {enabled: !p.enabled});
          tell(p.enabled ? 'Набор выключен: автосбор и проверка не идут' : 'Набор включён');
          await refresh();
        }),
        action('Переименовать', async () => {
          const next = prompt('Новое название набора:', p.title);
          if (!next || !next.trim()) return;
          await api('/kit/packs/' + p.id, 'PATCH', {title: next.trim()});
          await refresh();
        }),
        (() => {
          const del = action('Удалить', async () => {
            if (p.running) { tell('Набор сейчас собирается — сначала нажмите «Стоп» в самом наборе', true); return; }
            if (!confirm('Удалить набор «' + p.title + '» вместе со всеми его каналами, источниками и собранной программой?\n\nОтменить нельзя. Файл ' + (p.slug || '') + '.xml.gz тоже пропадёт.')) return;
            await api('/kit/packs/' + p.id, 'DELETE');
            selected.delete(p.id);
            tell('Набор «' + p.title + '» удалён');
            await refresh();
          });
          del.classList.add('danger');
          return del;
        })(),
        el('label', {className: 'kit-grouplabel'}, 'Группа', groupSel)));
  }

  function groupSections(packs) {
    const groups = knownGroups(packs);
    const names = ['', ...groups];
    const sections = names.map(g => {
      const list = packs.filter(p => (p.group_name || '') === g);
      if (!g && !list.length) return null;
      const key = 'kit-group-' + (g || '_none');
      let isOpen = true;
      try { isOpen = localStorage.getItem(key) !== 'closed'; } catch { /* без памяти браузера */ }
      const body = list.length ? el('div', {className: 'kit-packs'}, list.map(p => packCard(p, groups))) : el('p', {className: 'muted'}, 'В группе пока пусто — перенесите наборы списком «Группа» у набора.');
      const box = el('details', {className: 'kit-group', ...(isOpen ? {open: true} : {})},
        el('summary', {className: 'kit-grouphead'},
          el('h2', {}, g || (groups.length ? 'Без группы' : 'Наборы')),
          el('span', {className: 'muted'}, list.length + ' наб. · ' + list.reduce((n, p) => n + (p.channels_count || 0), 0).toLocaleString('ru-RU') + ' каналов'),
          list.some(p => p.status === 'fail') ? el('span', {className: 'bad'}, 'не скачано: ' + list.filter(p => p.status === 'fail').length) : null,
          list.some(p => p.status === 'warn') ? el('span', {className: 'warn'}, 'с ошибками: ' + list.filter(p => p.status === 'warn').length) : null,
          g && list.length ? (() => {
            const b = action('Сдвиг времени группы', () => shiftDialog(modalHost, 'Сдвиг времени для всей группы «' + g + '»',
              'Одно значение сразу всем ' + list.length + ' наборам группы (Израиль, Италия… — у каждой группы свой пояс). Минус — раньше, плюс — позже. Сдвиг у отдельных источников внутри наборов прибавляется.',
              list.every(p => p.time_shift === list[0].time_shift) ? list[0].time_shift : 0, async hours => {
                for (const p of list) await api('/kit/packs/' + p.id, 'PATCH', {time_shift: hours});
                tell('Сдвиг ' + (hours > 0 ? '+' : '') + hours + ' ч поставлен наборам группы: ' + list.length);
                await refresh();
              }));
            b.addEventListener('click', e => e.stopPropagation());
            return b;
          })() : null,
          g && !list.length ? action('Удалить пустую группу', async () => { await setGroups((opts.groups || []).filter(x => x !== g)); await refresh(); }) : null),
        body);
      box.addEventListener('toggle', () => { try { localStorage.setItem(key, box.open ? 'open' : 'closed'); } catch { /* ok */ } });
      return box;
    }).filter(Boolean);
    return sections;
  }

  async function showReason(p) {
    const res = await api('/kit/runs?pack=' + p.id + '&limit=5');
    const run = (res.runs || []).find(r => r.finished_at != null && !r.ok) || (res.runs || [])[0];
    const errs = (run?.errors || []).filter(e => !e.muted);
    modalHost.replaceChildren(card(
      el('h2', {}, 'Почему ошибка: ' + p.title),
      run ? muted('Сбор от ' + stamp(run.started_at) + (run.source_name ? ' · ' + run.source_name : '') + '. Прежний готовый файл при ошибке не стирается.') : muted('Записей о сборах нет.'),
      errs.length ? el('ul', {}, errs.slice(0, 300).map(e => el('li', {},
        [e.source, e.channel, e.error].filter(Boolean).join(' · '),
        e.url ? el('div', {className: 'muted'}, e.url) : null,
        e.detail ? el('div', {className: 'muted'}, 'тех. подробности: ' + e.detail) : null))) : muted('Подробностей по каналам нет — смотрите вкладку «Сборы» набора.'),
      bar(action('Закрыть', () => modalHost.replaceChildren()), el('a', {href: '#epg/kit/' + p.id + '/runs', className: 'button'}, 'Все сборы'))));
  }

  // сводка на главной: сколько собрано сегодня, сколько работает в Stalker, ошибки, последний сбор
  function statsStrip(packs) {
    const day = new Date(); day.setHours(0, 0, 0, 0);
    const start = day.getTime() / 1000;
    const on = packs.filter(p => p.enabled);
    const builtToday = on.filter(p => (p.last_build_at || 0) >= start && p.last_build_ok !== 0).length;
    const builtAny = on.filter(p => p.last_build_at).length;
    const failed = packs.filter(p => p.status === 'fail').length, warn = packs.filter(p => p.status === 'warn').length;
    const inStalker = packs.filter(p => usedSlugs.has(p.slug)).length;
    const running = packs.filter(p => p.running).length;
    const last = Math.max(0, ...packs.map(p => p.last_build_at || 0));
    const totalCh = packs.reduce((a, p) => a + (p.channels_count || 0), 0), totalPr = packs.reduce((a, p) => a + (p.programmes_count || 0), 0);
    const stat = (value, label, hint = '', kind = '') => el('div', {className: 'kit-stat ' + kind, title: hint}, el('b', {}, value), el('span', {}, label));
    return el('div', {className: 'kit-stats', role: 'group', 'aria-label': 'Сводка EPG KIT'},
      stat(builtToday + ' из ' + on.length, 'собрано сегодня', 'Включённые наборы, успешно собранные с 00:00'),
      stat(builtAny + ' из ' + on.length, 'хоть раз собрано'),
      stat(inStalker + ' из ' + packs.length, 'используется в Stalker', 'Адрес набора прописан в источниках ЭПГ портала вместо localhost', 'purple'),
      stat(String(running), 'собирается сейчас', '', running ? 'live' : ''),
      stat(String(failed), 'с ошибкой', '', failed ? 'bad' : ''),
      stat(String(warn), 'с предупреждением', '', warn ? 'warn' : ''),
      stat(num(totalCh), 'каналов всего'),
      stat(num(totalPr), 'передач всего'),
      stat(last ? stamp(last) : '—', 'последний сбор'));
  }

  function paint() {
    const packs = data.packs || [];
    if (!packs.length) {
      holder.replaceChildren(card(el('p', {className: 'empty'}, 'Наборов пока нет. Нажмите «Импорт KIT» или «Новый набор».')));
    } else {
      holder.replaceChildren(statsStrip(packs), ...groupSections(packs));
    }
    paintBatch();
    clearInterval(timer);
    if (packs.some(p => p.running) || (data.batch && data.batch.running)) {
      timer = setInterval(async () => {
        try { data = await api('/kit/packs'); } catch { return; }
        paint();
      }, 2500);
    }
  }

  // ---------- все наборы сразу ----------
  const historyBox = el('details', {className: 'kit-history'}, el('summary', {}, 'Журнал прошлых пачек'), el('div', {}, 'Загрузка…'));
  historyBox.addEventListener('toggle', async () => {
    if (!historyBox.open) return;
    const h = await api('/kit/batch/history');
    historyBox.replaceChildren(el('summary', {}, 'Журнал прошлых пачек'), ...(h.batches.length ? h.batches.map(b => el('details', {},
      el('summary', {}, stamp(b.started_at) + ' → ' + stamp(b.finished_at) + ' · наборов ' + b.total + ', готово ' + b.done + ', с ошибками ' + b.failed + (b.cancel ? ' · остановлена' : '')),
      table(['Набор', 'Итог', 'Каналов', 'Передач', 'Ошибок'], (b.rows || []).map(r => [r.title,
        r.state === 'done' ? '✓ обновлён ' + stamp(r.at) : r.state === 'warn' ? '⚠ скачано с ошибками (' + (r.errors ?? '?') + ') ' + stamp(r.at) : r.state === 'fail' ? '✗ ' + (r.error || 'с ошибками') : r.state === 'skip' ? 'не запускался' : r.state,
        r.channels ?? '', r.programmes ?? '', r.errors ?? '',
        r.state === 'run' ? action('⏹ Стоп', async () => { await api('/kit/packs/' + r.id + '/stop', 'POST'); tell('Останавливаю «' + r.title + '»'); }) : '']))))
      : [muted('Пачек ещё не было.')]));
    historyBox.open = true;
  });
  const packs_all = () => data.packs || [];
  const selBox = el('span', {className: 'muted'});
  const paintSel = () => { selBox.textContent = selected.size ? 'Отмечено наборов: ' + selected.size : ''; };
  const scanBox = el('div', {className: 'stack'});
  let scanTimer = null;
  function paintScan(st) {
    if (!st || !st.started_at) { scanBox.replaceChildren(); return; }
    const rows = (st.rows || []).filter(r => r.new.length || r.renamed.length || r.error);
    const byPack = {};
    rows.forEach(r => { (byPack[r.pack_id] = byPack[r.pack_id] || {title: r.pack, id: r.pack_id, items: []}).items.push(r); });
    const packsWith = Object.values(byPack);
    scanBox.replaceChildren(card(
      el('h2', {}, st.running ? `Сканирование каналов: ${st.done} из ${st.total}` : 'Итог сканирования каналов · ' + stamp(st.finished_at)),
      st.running ? el('div', {}, el('progress', {value: st.total ? st.done : 0, max: st.total || 1}), ' ' + (st.current || '')) : null,
      !st.running ? muted('Просмотрено источников: ' + st.total + '. Новые каналы ещё не добавлены в наборы — откройте набор → «Источники» → «Новые и переименованные каналы» и отметьте нужные.') : null,
      ...(packsWith.length ? packsWith.map(pk => el('details', {open: !st.running},
        el('summary', {}, el('a', {href: '#epg/kit/' + pk.id + '/sources'}, pk.title),
          ' — новых: ' + pk.items.reduce((n, r) => n + r.new.length, 0) + ', переименованных: ' + pk.items.reduce((n, r) => n + r.renamed.length, 0)),
        ...pk.items.map(r => el('div', {className: 'stack'},
          el('strong', {}, 'Источник: ' + r.source),
          r.error ? el('span', {className: 'bad'}, 'ошибка: ' + r.error) : null,
          r.new.length ? el('div', {}, 'Новые: ', r.new.join(', ')) : null,
          r.renamed.length ? el('div', {}, 'Переименованы: ', r.renamed.map(x => x.from + ' → ' + x.to).join('; ')) : null)))) : [muted(st.running ? 'Пока ничего нового не найдено…' : 'Новых и переименованных каналов нет.')])));
    if (st.running && !scanTimer) scanTimer = setInterval(async () => {
      const cur = await api('/kit/catalog/scan-all');
      paintScan(cur);
      if (!cur.running) { clearInterval(scanTimer); scanTimer = null; }
    }, 4000);
  }
  api('/kit/catalog/scan-all').then(paintScan).catch(() => {});
  const batchBox = el('div', {className: 'muted'});
  const batchList = el('div', {className: 'stack'});
  function paintBatch() {
    const b = data.batch || {};
    const order = {run: 0, wait: 1, done: 2, fail: 2, skip: 3};
    const rows = (b.rows || []).map((r, i) => ({...r, i})).sort((x, y) => (order[x.state] - order[y.state]) || (y.at || 0) - (x.at || 0) || x.i - y.i);
    const pct = b.total ? Math.round(((b.done || 0) + (b.current || []).reduce((n, id) => n + ((b.rows || []).find(r => r.id === id)?.percent || 0) / 100, 0)) / b.total * 100) : 0;
    batchList.replaceChildren(...(rows.length ? [
      b.running || b.finished_at ? el('div', {}, el('progress', {value: pct, max: 100}), ' ' + (b.running ? 'Пачка: ' + pct + '%' : 'Пачка завершена')) : null,
      table(['', 'Набор', 'Что происходит', 'Каналов', 'Передач', 'Ошибок', ''], rows.map(r => [
        r.state === 'done' ? el('span', {className: 'ok'}, '✓') : r.state === 'warn' ? el('span', {className: 'warn'}, '⚠') : r.state === 'fail' ? el('span', {className: 'bad'}, '✗') : r.state === 'run' ? '⏳' : r.state === 'skip' ? '—' : '·',
        r.title,
        r.state === 'run' ? (r.requests != null ? liveLine(r) : el('span', {}, el('progress', {value: r.percent || 0, max: 100}), ' ' + (r.percent || 0) + '%' + (r.what ? ' · ' + r.what : '')))
          : r.state === 'wait' ? 'в очереди' : r.state === 'skip' ? 'не запускался (пачку остановили)'
            : r.state === 'done' ? 'обновлён' + (r.at ? ' ' + stamp(r.at) : '') : r.state === 'warn' ? 'скачано, ошибок: ' + (r.errors ?? '?') + (r.at ? ' · ' + stamp(r.at) : '') : 'не скачано' + (r.error ? ': ' + r.error : '') + (r.at ? ' · ' + stamp(r.at) : ''),
        r.channels ?? '', r.programmes ?? '', r.errors ?? '']))
    ].filter(Boolean) : []));
    batchBox.textContent = b.running
      ? `Идёт сбор пачкой: готово ${b.done} из ${b.total} (одновременно до ${b.parallel}, сейчас ${(b.current || []).length}), не скачано ${b.failed}, с ошибками (но скачано) ${b.warned || 0}`
      : b.finished_at ? `Последняя пачка: собрано ${b.done} из ${b.total}, не скачано ${b.failed}, с ошибками (но скачано) ${b.warned || 0}` : '';
  }
  async function bulkPacks(action, text) {
    const r = await api('/kit/packs/bulk', 'POST', {action});
    tell(text + ': ' + r.changed);
    data = await api('/kit/packs');
    paint();
  }
  // Панель кнопок: сгруппирована по смыслу; описание каждой кнопки лежит рядом (подсказка при наведении + список «Что делает каждая кнопка»)
  async function openShifts() {
    const d = await api('/kit/shifts');
    setTimeout(() => modalHost.scrollIntoView({block: 'center', behavior: 'smooth'}), 30);
    const rows = d.packs.map(p => {
      const zone = el('select', {'aria-label': 'Зона источника'}, ZONES.map(([v, t]) => el('option', {value: v, selected: v === (p.shift_zone || '')}, t)), (p.shift_zone && !ZONES.some(z => z[0] === p.shift_zone)) ? el('option', {value: p.shift_zone, selected: true}, p.shift_zone) : null);
      const hours = el('input', {type: 'number', step: '0.25', min: '-24', max: '24', value: String(p.time_shift || 0), 'aria-label': 'Ручной сдвиг, часов'});
      const now = (Number(p.time_shift) || 0) + (p.auto_now_h || 0);
      return el('tr', {}, el('td', {}, p.group_name || '—'), el('td', {}, p.title), el('td', {}, hours), el('td', {}, zone),
        el('td', {}, now ? el('span', {className: 'kit-shift'}, (now > 0 ? '+' : '−') + String(Math.abs(now)).replace('.', ',') + ' ч сейчас') : el('span', {className: 'muted'}, '0')),
        el('td', {}, action('Сохранить', async () => {
          await api('/kit/packs/' + p.id, 'PATCH', {time_shift: Number(hours.value) || 0, shift_zone: zone.value});
          tell('Сдвиг набора «' + p.title + '» сохранён, файл пересобран'); await openShifts(); data = await api('/kit/packs'); paint();
        }, true)));
    });
    modalHost.replaceChildren(card(
      el('div', {className: 'bar spread'}, el('h2', {}, 'Сдвиг времени и летнее/зимнее время'), action('Закрыть', () => modalHost.replaceChildren())),
      muted('Панель считает время по Киеву. Ручной сдвиг — постоянный (например −2). «Зона источника» — авто-режим: панель сама считает разницу между Киевом и этой зоной на каждый день, поэтому при переходе на летнее/зимнее время сдвиг меняется сам (Армения: зимой −2 ч, летом −1 ч). Ручной сдвиг и авто складываются; для авто-режима ручной оставьте 0.'),
      el('div', {className: 'es-wrap'}, el('table', {className: 'es-table'}, el('thead', {}, el('tr', {}, ...['Группа', 'Набор', 'Ручной сдвиг, ч', 'Авто по зоне источника', 'Сейчас', ''].map(h => el('th', {}, h)))), el('tbody', {}, rows))),
      el('h3', {}, 'Сдвиг у отдельных источников'),
      d.sources.length ? el('ul', {}, d.sources.map(x => el('li', {}, x.pack + ' → ' + x.name + ': ', el('span', {className: 'kit-shift'}, shiftText(x.time_shift))))) : muted('Нет: сдвиг у источников не стоит.'),
      el('h3', {}, 'Какие страны переходят на летнее время'),
      el('ul', {}, DST_HELP.map(([a, b]) => el('li', {}, el('b', {}, a + ': '), b))),
      muted('В 2026 году ЕС перешёл на лето 29 марта и вернётся на зимнее время 25 октября.')));
  }
  function toolGroups() {
    const link = (text, href, hint, tone = '', blank = false) => ({text, href, hint, tone, blank});
    const btn = (text, hint, run, tone = '') => ({text, hint, run, tone});
    return [
      {title: 'Создать и загрузить', note: 'Новые наборы, группы и настройки', items: [
        btn('Импорт KIT', 'Загрузить из программы KIT: ZIP с settings.xml, epg.db и папкой Providers. Наборы и скрипты появятся в панели.', openImport, 'go'),
        btn('Новый набор', 'Создать пустой набор (страна или категория) — потом добавьте в него источники.', openNewPack),
        btn('Новая группа', 'Создать папку для наборов (например «Балканы»). Наборы переносятся в неё списком «Группа» на карточке.', newGroup),
        btn('Параметры', 'Общие настройки сбора: паузы между запросами, сколько дней вперёд, сколько каналов качать одновременно.', openOptions)]},
      {title: 'Собрать телепрограмму', note: 'Нагрузка на сервер заметная — не запускайте ночью', items: [
        btn('Собрать все включённые (по 2)', 'Собрать все включённые наборы по очереди, по 2 одновременно.', async () => {
          if (!confirm('Собрать все включённые наборы? Идут по очереди, по 2 одновременно. Нагрузка на сервер заметная — не запускайте ночью.')) return;
          data = {...data, batch: await api('/kit/batch/build', 'POST', {parallel: 2})};
          paintBatch(); paint();
        }, 'go'),
        btn('Собрать отмеченные (по 2)', 'Собрать только наборы с галочкой «отметить» на карточках.', async () => {
          if (!selected.size) { tell('Сначала отметьте наборы галочками «отметить»', true); return; }
          data = {...data, batch: await api('/kit/batch/build', 'POST', {parallel: 2, ids: [...selected]})};
          paintBatch(); paint();
        }, 'go'),
        btn('Включить все и собрать', 'Сначала включить ВСЕ наборы, потом собрать их по очереди (по 2). Дольше всего.', async () => {
          if (!confirm('Включить ВСЕ наборы и собрать их по очереди, по 2 одновременно? Нагрузка на сервер заметная — не запускайте ночью.')) return;
          await api('/kit/packs/bulk', 'POST', {action: 'enable'});
          data = {...data, batch: await api('/kit/batch/build', 'POST', {parallel: 2})};
          data = {...data, ...(await api('/kit/packs'))};
          paintBatch(); paint();
        }, 'go'),
        btn('Найти новые каналы', 'Спросить у сайтов-источников полные списки каналов и найти новые и переименованные. В наборы ничего не добавляется — только показывает.', async () => {
          if (!confirm('Спросить у всех включённых сайтов-источников списки каналов, чтобы найти новые и переименованные? Это идёт по очереди и занимает несколько минут; в наборы ничего не добавляется.')) return;
          paintScan(await api('/kit/catalog/scan-all', 'POST'));
        }),
        btn('⏹ Остановить пачку', 'Остановить сбор пачкой: новые наборы не запускаются, идущие останавливаются. Уже собранное сохранится.', async () => {
          await api('/kit/batch/cancel', 'POST');
          tell('Пачка остановлена: новые наборы не запускаются, идущие останавливаются (собранное сохранится)');
        }, 'stop')]},
      {title: 'Выбрать наборы', note: 'Галочки «отметить» на карточках', extra: selBox, items: [
        btn('Отметить все', 'Поставить галочку у всех наборов — для массовых действий выше и ниже.', () => { packs_all().forEach(p => selected.add(p.id)); paint(); paintSel(); }),
        btn('Снять отметки', 'Убрать все галочки.', () => { selected.clear(); paint(); paintSel(); }),
        link('🔎 Найти канал', '#epg/kit/search', 'Поиск канала по названию или ID сразу по всем источникам: наборы KIT, IPTVX, IPTVX Free, EPG.one. Покажет, где канал есть и когда обновлён.')]},
      {title: 'Включение и расписание', note: 'Выключенный набор не собирается сам', items: [
        btn('Включить все', 'Включить все наборы: автосбор по расписанию снова пойдёт.', () => bulkPacks('enable', 'Включено наборов')),
        btn('Выключить все', 'Выключить все наборы: автосбор и проверка перестанут идти. Данные сохранятся.', async () => { if (confirm('Выключить ВСЕ наборы? Автосбор по расписанию перестанет идти.')) await bulkPacks('disable', 'Выключено наборов'); }),
        btn('Расписание…', 'Задать день недели и час автосбора всем наборам (или только отмеченным).', () => scheduleDialog(modalHost,
          selected.size ? 'Расписание для отмеченных наборов: ' + selected.size : 'Расписание для ВСЕХ наборов', '1', '9',
          async v => {
            const r = await api('/kit/packs/bulk', 'POST', {action: 'schedule', ids: selected.size ? [...selected] : null, ...v});
            tell('Расписание сохранено у наборов: ' + r.changed);
            data = await api('/kit/packs'); paint();
          }))]},
      {title: 'Новинки телеканалов', note: 'Новые, переименованные и сменившие ID каналы после сканирования сайтов', items: [
        link('Новинки' + (noveltyCount ? ' (' + noveltyCount + ')' : ''), '#epg/kit/novelties', 'Список новых каналов: откуда, в каком наборе и источнике. Открыть канал, добавить в набор, убрать из новинок.', noveltyCount ? 'go' : '')]},
      {title: 'Сдвиг времени', note: 'Где стоит смещение, летнее/зимнее время, справка', items: [
        btn('Сдвиги и летнее время', 'Список наборов и источников со сдвигом, авто-сдвиг по зоне источника (сам учитывает переход на летнее/зимнее время) и справка, какие страны переходят.', openShifts)]},
      {title: 'Ошибки', note: 'Красное = что-то не скачалось; жёлтое = известная проблема', items: [
        link('Журнал ошибок', '#epg/kit/errors', 'Открыть список всех ошибок по наборам: что сломалось и что с этим делать.', 'err'),
        btn('Сбросить', 'Стереть записанные ошибки у наборов (сами данные не трогает). Красное исчезнет до следующего сбора.', () => bulkPacks('clear_errors', 'Ошибки сброшены у наборов'), 'err'),
        btn('Скрыть у всех', 'Отметить ошибки всех наборов как известные: они станут жёлтыми, а не красными. Сбор идёт как раньше.', () => bulkPacks('hide_errors', 'Ошибки скрыты у наборов'), 'err'),
        btn('Показывать у всех', 'Вернуть красные ошибки у всех наборов.', () => bulkPacks('show_errors', 'Ошибки снова показываются у наборов'), 'err')]},
      {title: 'Смотреть и обновить', note: 'Открывается без пароля, как и сами файлы', items: [
        link('Сайт просмотра', '/kit/view/', 'Публичный сайт: все наборы, каналы, что скачано, когда обновлено и сама программа канала.', '', true),
        link('Скрипты сайтов', '#epg/kit/scripts', 'Скрипты, по которым панель читает сайты телепрограмм. Править, если сайт сменил вёрстку.'),
        btn('Сверить все со Stalker', 'Прочитать из портала Stalker ID ЭПГ каналов (только чтение) и найти пару каждому каналу наборов по названию. Результат виден на сайте просмотра. На Stalker ничего не меняется.', async () => {
          const r = await api('/kit/stalker/refresh-all', 'POST', {});
          tell(`Сверено наборов: ${r.packs}, найдено в Stalker каналов: ${num(r.found)}, не найдено: ${num(r.missing)}`);
          data = await api('/kit/packs'); paint();
        }, 'go'),
        btn('Обновить список', 'Заново загрузить карточки наборов, без запуска сбора.', async () => { data = await api('/kit/packs'); paint(); })]},
      {title: 'Опасная зона', note: 'Каналы и источники остаются; передачи потом собираются заново', tone: 'danger', items: [
        btn('Стереть у отмеченных', 'Стереть собранные передачи у наборов с галочкой. Потом нужно собрать заново.', async () => {
          if (!selected.size) { tell('Сначала отметьте наборы галочками «отметить»', true); return; }
          if (!confirm('Стереть собранные передачи у отмеченных наборов (' + selected.size + ')? Каналы и источники останутся, потом соберите заново.')) return;
          const r = await api('/kit/packs/erase', 'POST', {ids: [...selected]});
          tell('Стёрто передач: ' + num(r.programmes_removed) + (r.skipped_running.length ? '. Идут сборы (сначала «Стоп»): ' + r.skipped_running.length : ''), !!r.skipped_running.length);
          data = await api('/kit/packs'); paint();
        }, 'danger'),
        btn('Удалить отмеченные', 'Удалить наборы с галочкой целиком: каналы, источники, программа и файлы XML. Отменить нельзя.', async () => {
          if (!selected.size) { tell('Сначала отметьте наборы галочками «отметить»', true); return; }
          const names = data.packs.filter(x => selected.has(x.id)).map(x => x.title);
          if (!confirm('Удалить НАВСЕГДА наборов: ' + names.length + '?\n\n' + names.slice(0, 15).join('\n') + (names.length > 15 ? '\n…' : '') + '\n\nКаналы, источники и программа будут стёрты, отменить нельзя.')) return;
          let done = 0, skipped = 0;
          for (const id of [...selected]) {
            try { await api('/kit/packs/' + id, 'DELETE'); selected.delete(id); done++; } catch { skipped++; }
          }
          tell('Удалено наборов: ' + done + (skipped ? '. Не удалены (идёт сбор): ' + skipped : ''), !!skipped);
          data = await api('/kit/packs'); paint();
        }, 'danger'),
        btn('Стереть у ВСЕХ', 'Стереть передачи у ВСЕХ наборов: файлы XMLTV опустеют, пока не соберёте заново. Спросит два раза.', async () => {
          if (!confirm('Стереть собранные передачи у ВСЕХ наборов? Каналы и источники останутся, но файлы XMLTV опустеют, пока вы не соберёте заново.') || !confirm('Точно стереть у всех?')) return;
          const r = await api('/kit/packs/erase', 'POST', {all: true});
          tell('Стёрто передач: ' + num(r.programmes_removed) + (r.skipped_running.length ? '. Идут сборы (сначала «Стоп»): ' + r.skipped_running.length : ''), !!r.skipped_running.length);
          data = await api('/kit/packs'); paint();
        }, 'danger')]},
    ];
  }
  function toolbar() {
    const groups = toolGroups();
    const draw = it => {
      const cls = 'kit-tbtn' + (it.tone ? ' tone-' + it.tone : '');
      if (it.href) return el('a', {href: it.href, className: 'button ' + cls, title: it.hint, ...(it.blank ? {target: '_blank', rel: 'noopener'} : {})}, it.text);
      const b = action(it.text, it.run, it.tone === 'go');
      b.className = (b.className + ' ' + cls).trim();
      b.title = it.hint;
      return b;
    };
    return el('div', {className: 'stack'},
      el('div', {className: 'kit-tools'}, groups.map(g => el('section', {className: 'kit-tgroup' + (g.tone ? ' tone-' + g.tone : '')},
        el('h3', {}, g.title, g.extra ? [' ', g.extra] : null),
        el('div', {className: 'kit-tnote'}, g.note),
        el('div', {className: 'kit-trow'}, g.items.map(draw))))),
      el('details', {}, el('summary', {}, 'Что делает каждая кнопка'),
        card(el('div', {className: 'kit-thelp'}, groups.map(g => el('div', {},
          el('strong', {}, g.title),
          el('ul', {}, g.items.map(it => el('li', {}, el('b', {}, it.text), ' — ', it.hint)))))))),
      batchBox, batchList, historyBox, scanBox);
  }

  const toolHost = el('div', {className: 'stack'}, toolbar());
  paint();
  api('/kit/novelties?count_only=true').then(r => { noveltyCount = r.count; toolHost.replaceChildren(toolbar()); }).catch(() => {});
  loadUsed().then(() => paint());
  return {
    node: el('div', {className: 'stack'},
      heading('EPG KIT'),
      toolHost,
      muted('Автоматический сбор телепрограммы с сайтов по скриптам KIT или готовых XMLTV и раздача файлов для Stalker-портала.'),
      howItWorks(false),
      modalHost,
      holder),
    dispose: () => clearInterval(timer),
  };
}

// ---------- справка: принцип работы (как в программе «КИТ Интернет телепрограмма») ----------
function howItWorks(open) {
  const li = (...c) => el('li', {}, ...c);
  return el('details', open ? {open: true} : {}, el('summary', {}, 'Как это работает и где что нажимать'),
    card(el('div', {className: 'stack'},
      el('p', {}, el('strong', {}, 'Принцип — как в КИТ, только на сервере. '),
        'Панель сама заходит на сайты телепрограмм по скриптам KIT, собирает передачи примерно на неделю вперёд и склеивает их в один готовый файл XMLTV для каждого набора.'),
      el('p', {}, el('strong', {}, 'Что на входе:')),
      el('ul', {},
        li(el('strong', {}, 'Набор'), ' — одна страна, категория или кинозал = один готовый файл (Украина, Италия, «Кино» …). Название задаёте вы.'),
        li(el('strong', {}, 'Источник'), ' — сайт, откуда берётся программа (скрипт из KIT) или готовый XMLTV по ссылке. В одном наборе их может быть несколько.'),
        li(el('strong', {}, 'Канал'), ' — привязан к источнику, у него есть номер на сайте и латинский ID в XML. Если в «Настройках набора» задан префикс (UA_), он добавляется к ID каждого канала на выходе: UA_1plus1-ukraina. ID не меняйте без нужды: по нему Сталкер находит канал.')),
      el('p', {}, el('strong', {}, 'Как загрузить из KIT:'), ' кнопка «Импорт KIT» → ZIP с тремя вещами из папки KIT: settings.xml, epg.db и папка Providers (exe и Chromium не нужны). Всё останется в панели насовсем; повторный импорт дополняет набор, не дублируя.'),
      el('p', {}, el('strong', {}, 'Что нажимать:')),
      el('ul', {},
        li(el('strong', {}, 'Собрать сейчас'), ' — собрать весь набор прямо сейчас (вверху страницы набора). Идёт по очереди, с паузами между запросами, чтобы не нагружать сайты и «Эфир».'),
        li(el('strong', {}, 'Собрать источник'), ' (вкладка «Источники») — пересобрать только этот источник, остальные источники набора не трогаются; готовый файл набора обновится. Ошибка пишется рядом.'),
        li(el('strong', {}, 'Включить/выключить все, Сбросить ошибки'), ' — массовые кнопки на странице «EPG KIT» (все наборы) и на вкладке «Источники» (все источники набора). «Собрать все включённые (по 2)» и «Включить все и собрать» — наборы идут по очереди, по 2 одновременно (как только один закончился, стартует следующий). «Скрыть ошибки» рядом с «Собрать» убирает красное у набора. Галочка «отметить» + «Собрать отмеченные (по 2)» — пачка из выбранных; «Расписание…» — день недели и час сразу всем (или только отмеченным).'),
        li(el('strong', {}, 'Каналы с сайта'), ' — подтянуть с сайта весь список его каналов и добавить новые в набор (так находятся новые каналы). Уже добавленные не дублируются.'),
        li(el('strong', {}, 'Ежедневное обновление'), ' — «Настройки набора» → «Время автосбора» (например 9, 7:30 или 4,16:30) и галка «Включён автосбор по расписанию» → «Сохранить». Раз в сутки панель сама пересоберёт набор в этот час.'),
        li('Каналы красным — у них нет программы или она короче 3 суток; «Показать только красные» (вкладка «Каналы»).')),
      el('p', {}, el('strong', {}, 'Что на выходе и где готовый файл:'), ' вкладка «Файл» — адрес вида https://panel.mlist.bid/kit/<slug>.xml.gz (и .xml). Его и берёт Сталкер/плеер. Пока набор не собран — «файл ещё не сформирован». Неудачный сбор не стирает прежний готовый файл.'),
      el('p', {}, el('strong', {}, 'Сколько собирается:'), ' зависит от числа каналов и сайтов (ориентир — минуты на набор). Каждый сбор записывается во вкладке «Сборы»: начало, длительность, ошибки. По первому сбору видно, сколько занимает ваш набор.'))));
}

// ---------- страница одного набора (#epg/kit/<id>[/<tab>]) ----------
async function packDetailView(packId, initialTab = 'guide', extra = []) {
  let pack = await api('/kit/packs/' + packId);
  let tab = initialTab || 'guide';
  const body = el('div', {className: 'stack'});
  const topBox = el('div', {className: 'stack'});
  const scheduleHost = el('div', {className: 'stack'});
  let timer = null;

  const tabsList = [
    ['guide', 'Телепрограмма'],
    ['sources', 'Источники'],
    ['channels', 'Каналы и ID'],
    ['runs', 'Сборы'],
    ['file', 'Файл'],
  ];

  function paintHeader() {
    const nav = el('nav', {className: 'bar', 'aria-label': 'Вкладки набора'},
      tabsList.map(([id, title]) => el('button', {
        type: 'button',
        className: tab === id ? 'badge success' : 'badge',
        onclick: () => { tab = id; paintHeader(); paintTab(); },
      }, title)));
    const st = pack.stats || {};
    topBox.replaceChildren(
      heading(pack.title,
        pack.running ? action('⏹ Стоп', async () => {
          await api('/kit/packs/' + packId + '/stop', 'POST');
          tell('Останавливаю сбор: запросы прервутся в течение пары секунд, собранное сохранится');
          pack = await api('/kit/packs/' + packId);
          paintHeader();
        }) : action('Собрать сейчас', async () => {
          await api('/kit/packs/' + packId + '/build', 'POST');
          tell('Сбор набора запущен в фоне');
          pack = await api('/kit/packs/' + packId);
          paintHeader();
          paintTab();
          startPoll();
        }, true),
        action('Стереть передачи набора', async () => {
          if (!confirm('Стереть ВСЕ собранные передачи этого набора? Каналы и источники останутся; потом нажмите «Собрать сейчас».')) return;
          const r = await api('/kit/packs/erase', 'POST', {ids: [packId]});
          tell(r.skipped_running.length ? 'Набор сейчас собирается — сначала «Стоп»' : 'Стёрто передач: ' + num(r.programmes_removed), !!r.skipped_running.length);
          pack = await api('/kit/packs/' + packId);
          paintHeader(); paintTab();
        }),
        el('a', {href: '#epg/kit', className: 'button'}, '← Все наборы')),
      ...(pack.running && pack.progress ? [card(liveLine(pack.progress))] : []),
      bar(
        el('code', {}, pack.slug),
        pack.stalker_prefix ? el('span', {className: 'muted'}, 'префикс в XML: ' + pack.stalker_prefix) : null,
        freshnessBadge(pack),
        el('span', {className: 'muted'}, `Каналов: ${num(st.channels)} · Передач: ${num(st.programmes)}`),
        st.missing ? el('span', {className: 'bad'}, `Без программы: ${st.missing}`) : null,
      ),
      howItWorks(false),
      el('details', {}, el('summary', {}, 'Настройки набора'),
        card(form(async fd => {
          pack = await api('/kit/packs/' + packId, 'PATCH', {
            title: String(fd.get('title') || '').trim(),
            slug: String(fd.get('slug') || '').trim(),
            tz: String(fd.get('tz') || '').trim(),
            schedule_hours: String(fd.get('schedule_hours') || '').trim(),
            stalker_prefix: String(fd.get('stalker_prefix') || '').trim(),
            group_name: String(fd.get('group_name') || '').trim(),
            enabled: fd.get('enabled') === 'on',
          });
          tell('Настройки набора сохранены');
          pack = await api('/kit/packs/' + packId);
          paintHeader();
        },
        grid(
          field('Название', 'title', pack.title, {required: true}),
          field('Slug файла', 'slug', pack.slug, {required: true}),
          select('Часовой пояс', 'tz', tzOptions(pack.tz), pack.tz),
          field('Время автосбора (часы:минуты, например 9 или 7:30; несколько через запятую)', 'schedule_hours', pack.schedule_hours),
          field('Префикс ID каналов на выходе (добавляется к каждому каналу в XML, например UA_; пусто — без префикса)', 'stalker_prefix', pack.stalker_prefix || ''),
          field('Группа (папка) на главной странице', 'group_name', pack.group_name || ''),
        ),
        check('Включён автосбор по расписанию', 'enabled', pack.enabled),
        bar(submit('Сохранить'),
          action('Дни и часы обновления', () => scheduleDialog(scheduleHost, 'Расписание набора', pack.schedule_days, pack.schedule_hours, async v => {
            pack = await api('/kit/packs/' + packId, 'PATCH', v);
            pack = await api('/kit/packs/' + packId);
            tell('Расписание сохранено');
            paintHeader();
          })),
          action('Удалить набор', async () => {
          if (!confirm('Удалить набор «' + pack.title + '» и все его каналы?')) return;
          await api('/kit/packs/' + packId, 'DELETE');
          tell('Набор удалён');
          location.hash = '#epg/kit';
        }))))),
      el('p', {className: 'muted'}, 'Обновление: ' + scheduleText(pack.schedule_days, pack.schedule_hours)),
      scheduleHost,
      nav,
    );
  }

  const catalogHost = el('div', {className: 'stack'});

  // Окно «Каналы с сайта»: список того, что умеет отдать сайт; вы отмечаете нужные, обновляться будут только они.
  async function openCatalog(src) {
    let cat = await api('/kit/sources/' + src.id + '/catalog');
    let q = '';
    let mode = 'all';  // all | new | renamed | gone
    let hideAdded = false;
    const picked = new Set();
    const listBox = el('div', {className: 'kit-pane kit-chlist'});
    const info = el('p', {className: 'muted'});
    const qInput = el('input', {placeholder: 'Фильтр по названию', className: 'kit-w100'});

    const visible = () => cat.items.filter(i => (!q || i.name.toLowerCase().includes(q)) && (mode === 'all' || (mode === 'new' && i.is_new) || (mode === 'renamed' && i.is_renamed) || (mode === 'gone' && i.gone)) && (!hideAdded || !i.added));
    function paintList() {
      const list = visible();
      info.textContent = `На сайте каналов: ${cat.items.length} · уже в наборе: ${cat.added_count} · новых: ${cat.new_count} · переименованных: ${cat.renamed_count || 0} · пропало с сайта: ${cat.gone_count || 0} · отмечено: ${picked.size}`;
      listBox.replaceChildren(...list.map(i => {
        const box = el('input', {type: 'checkbox', checked: picked.has(i.id) || (i.added && !i.is_renamed), disabled: i.added && !i.is_renamed});
        box.addEventListener('change', () => { box.checked ? picked.add(i.id) : picked.delete(i.id); paintList(); });
        return el('label', {className: 'kit-ch'}, box,
          i.is_new ? el('span', {className: 'badge kit-chip new'}, 'NEW') : null,
          i.is_renamed ? el('span', {className: 'badge kit-chip warn'}, 'ПЕРЕИМЕНОВАН') : null,
          i.gone ? el('span', {className: 'badge kit-chip'}, 'пропал') : null,
          el('span', {}, i.name), i.is_renamed ? el('span', {className: 'muted'}, ' · было: ' + i.prev_name) : null,
          i.added ? el('span', {className: 'muted'}, ' · уже в наборе') : null);
      }));
      if (!list.length) listBox.replaceChildren(el('p', {className: 'empty kit-pad'}, cat.items.length ? 'Нет каналов по фильтру.' : 'Список пуст. Нажмите «Спросить сайт».'));
    }
    async function reload() { cat = await api('/kit/sources/' + src.id + '/catalog'); paintList(); }
    qInput.addEventListener('input', () => { q = qInput.value.trim().toLowerCase(); paintList(); });

    catalogHost.replaceChildren(card(
      el('h2', {}, 'Каналы сайта: ' + src.name),
      muted('«Спросить сайт» только читает список каналов, в набор ничего не добавляется. Отметьте нужные и нажмите «Добавить отмеченные» — обновляться будут только они. Если на сайте появятся новые каналы, при следующей проверке они будут помечены NEW; если канал переименовали — ПЕРЕИМЕНОВАН (видно, как называлось раньше), а если исчез — «пропал».'),
      bar(
        action('Спросить сайт', async () => {
          const r = await api('/kit/sources/' + src.id + '/catalog/scan', 'POST');
          tell(`Сайт отдал каналов: ${r.total}, новых: ${r.new}, переименованных: ${r.renamed || 0}`);
          await reload();
        }, true),
        action('Отметить все видимые', () => { visible().filter(i => !i.added).forEach(i => picked.add(i.id)); paintList(); }),
        action('Снять отметки', () => { picked.clear(); paintList(); }),
        action('Только новые', () => { mode = mode === 'new' ? 'all' : 'new'; paintList(); }),
        action('Только переименованные', () => { mode = mode === 'renamed' ? 'all' : 'renamed'; paintList(); }),
        action('Пропавшие с сайта', () => { mode = mode === 'gone' ? 'all' : 'gone'; paintList(); }),
        action('Принять новые названия (отмеченные)', async () => {
          const ids = [...picked].filter(id => cat.items.find(i => i.id === id && i.is_renamed && i.added));
          if (!ids.length) throw new Error('Отметьте переименованные каналы, уже добавленные в набор');
          const r = await api('/kit/sources/' + src.id + '/catalog/accept-rename', 'POST', {ids});
          tell('Названия обновлены в наборе: ' + r.renamed);
          ids.forEach(id => picked.delete(id));
          pack = await api('/kit/packs/' + packId);
          await reload();
        }),
        action('Скрыть добавленные', () => { hideAdded = !hideAdded; paintList(); }),
        action('Добавить отмеченные', async () => {
          if (!picked.size) throw new Error('Ничего не отмечено');
          const r = await api('/kit/sources/' + src.id + '/catalog/add', 'POST', {ids: [...picked]});
          tell('Добавлено каналов: ' + r.added);
          picked.clear();
          pack = await api('/kit/packs/' + packId);
          paintHeader();
          await reload();
        }, true),
        action('Закрыть', () => catalogHost.replaceChildren())),
      qInput, info, listBox));
    paintList();
  }

  async function renderSources() {
    const provData = await api('/kit/providers');
    const providers = provData.providers || [];
    const sources = pack.sources || [];
    const rows = sources.map(s => {
      const ok = s.last_ok === 1;
      const bad = s.last_ok === 0;
      const statusEl = !s.enabled ? el('span', {className: 'muted'}, 'выключен')
        : bad && s.hide_errors ? el('span', {className: 'warn'}, '⚠ известная проблема')
        : ok ? el('span', {className: 'ok'}, '✓ работает')
          : bad ? el('span', {className: 'bad'}, '✗ ошибка')
            : el('span', {className: 'muted'}, 'ещё не запускался');
      const errLines = s.last_error ? String(s.last_error).split('\n').filter(Boolean) : [];
      const shortLine = errLines.length ? (errLines[0].length > 110 ? errLines[0].slice(0, 110) + '…' : errLines[0]) : '';
      const errText = errLines.length ? el('details', {},
        el('summary', {className: 'bad kit-pointer'}, shortLine + (errLines.length > 1 ? `  (+ ещё причин: ${errLines.length - 1})` : '')),
        el('div', {className: 'bad kit-errbox'}, errLines.join('\n')),
        el('div', {className: 'muted'}, 'По каждому каналу — вкладка «Сборы». Если сайта больше нет или он закрылся — нажмите «Проверить доступ»; когда подтвердится, что он не работает, удалите источник или скройте его ошибки.')) : null;
      const own = s.schedule_days || s.schedule_hours;
      return [
        el('div', {className: 'stack'}, el('strong', {}, s.name),
          el('span', {className: 'muted'}, s.kind === 'kit' ? 'Сайт (KIT): ' + (s.provider_key || '—') : 'Готовый XMLTV: ' + (s.config?.url || '—')),
          shiftText(s.time_shift) ? el('span', {className: 'warn'}, shiftText(s.time_shift)) : null,
          el('span', {className: 'muted'}, own ? 'свой график: ' + scheduleText(s.schedule_days, s.schedule_hours || pack.schedule_hours) : 'график набора')),
        el('div', {className: 'stack'}, statusEl, s.running && s.progress ? liveLine(s.progress) : null, errText),
        s.last_run_at ? stamp(s.last_run_at) : '—',
        `${num(s.last_channels)} / ${num(s.last_programmes)}`,
        bar(
          s.running && s.progress ? action('⏹ Стоп источника', async () => {
            await api('/kit/sources/' + s.id + '/stop', 'POST');
            tell('Останавливаю источник «' + s.name + '»' + (pack.running ? ' (набор продолжит со следующего)' : ''));
            pack = await api('/kit/packs/' + packId);
            renderSources();
          }) : action('Собрать источник', async () => {
            await api('/kit/sources/' + s.id + '/run', 'POST');
            tell('Сбор источника «' + s.name + '» запущен: после него готовый файл набора обновится');
            pack = await api('/kit/packs/' + packId);
            renderSources();
          }, true),
          action('Сдвиг времени', () => shiftDialog(catalogHost, 'Сдвиг времени источника: ' + s.name,
            'Только для этого источника: у разных сайтов программа бывает в разных поясах. Прибавляется к сдвигу набора (сейчас ' + (pack.time_shift || 0) + ' ч). Минус — раньше, плюс — позже.',
            s.time_shift, async hours => {
              await api('/kit/sources/' + s.id, 'PATCH', {time_shift: hours});
              tell('Сдвиг источника сохранён, файл набора пересобран');
              pack = await api('/kit/packs/' + packId);
              renderSources();
            })),
          s.kind === 'kit' ? action('Новые и переименованные каналы', () => { openCatalog(s).then(() => {}); }) : null,
          action('Проверить доступ', async () => {
            const r = await api('/kit/sources/' + s.id + '/diagnose', 'POST');
            catalogHost.replaceChildren(card(
              el('h2', {}, 'Проверка доступа: ' + s.name),
              el('p', {className: r.level === 'ok' ? 'ok' : r.level === 'bad' ? 'bad' : ''}, el('strong', {}, r.verdict)),
              r.checks.length ? el('ul', {}, r.checks.map(c => el('li', {}, el('span', {className: c.ok ? 'ok' : 'bad'}, c.ok ? '✓ ' : '✗ '), c.text, el('div', {className: 'muted'}, c.url)))) : null,
              bar(action('Закрыть', () => catalogHost.replaceChildren()),
                action('Проверить источник заново', async () => {
                  await api('/kit/sources/' + s.id + '/run', 'POST');
                  tell('Проверка источника «' + s.name + '» запущена');
                  catalogHost.replaceChildren();
                  pack = await api('/kit/packs/' + packId);
                  renderSources();
                }, true),
                action(s.hide_errors ? 'Показывать ошибки' : 'Скрыть ошибки источника', async () => {
                  await api('/kit/sources/' + s.id, 'PATCH', {hide_errors: !s.hide_errors});
                  catalogHost.replaceChildren();
                  pack = await api('/kit/packs/' + packId);
                  paintHeader();
                  renderSources();
                }))));
          }),
          action(s.hide_errors ? 'Показывать ошибки' : 'Скрыть ошибки', async () => {
            await api('/kit/sources/' + s.id, 'PATCH', {hide_errors: !s.hide_errors});
            tell(s.hide_errors ? 'Ошибки источника снова показываются' : 'Ошибки источника скрыты: не влияют на статус набора. Источник по-прежнему собирается.');
            pack = await api('/kit/packs/' + packId);
            paintHeader();
            renderSources();
          }),
          action('График', () => scheduleDialog(catalogHost, 'График источника «' + s.name + '»', s.schedule_days, s.schedule_hours, async v => {
            await api('/kit/sources/' + s.id, 'PATCH', v);
            tell('График источника сохранён');
            pack = await api('/kit/packs/' + packId);
            renderSources();
          }, true)),
          action(s.enabled ? 'Выключить' : 'Включить', async () => {
            await api('/kit/sources/' + s.id, 'PATCH', {enabled: !s.enabled});
            pack = await api('/kit/packs/' + packId);
            paintHeader();
            renderSources();
          }),
          action('Переименовать', async () => {
            const next = prompt('Новое название источника:', s.name);
            if (!next || !next.trim()) return;
            await api('/kit/sources/' + s.id, 'PATCH', {name: next.trim()});
            pack = await api('/kit/packs/' + packId);
            renderSources();
          }),
          action('Удалить', async () => {
            if (!confirm('Удалить источник «' + s.name + '» и его каналы?')) return;
            await api('/kit/sources/' + s.id, 'DELETE');
            pack = await api('/kit/packs/' + packId);
            paintHeader();
            renderSources();
          }),
        ),
      ];
    });

    const addBox = card(
      el('h3', {}, 'Добавить источник'),
      el('ul', {className: 'muted'},
        el('li', {}, 'Готовый XMLTV по ссылке — любой файл телепрограммы (.xml или .xml.gz, в том числе чужой EPG). Работает сразу, скрипты не нужны.'),
        el('li', {}, 'Сайт по скрипту KIT — обычный сайт с программой: нужен скрипт (папка в Providers из программы KIT). Новый скрипт появляется, когда вы импортируете папку KIT («Импорт KIT» на главной). Если скрипта нет: дайте адрес сайта Claude — он напишет скрипт, вы его импортируете. Регион выбирайте из списка сайта (для Армении: ru или hy, не цифру). Проверить, что набор собирается, можно кнопкой «Каналы с сайта» у источника.'),
        el('li', {}, 'Сайты, которым нужен браузер Chromium (tv.zam.it, tvblog.it), требуют установки Chromium на сервер — это делается отдельно и только по вашему слову.')),
      form(async fd => {
        const kind = String(fd.get('kind') || 'xmltv');
        const name = String(fd.get('name') || '').trim();
        const provider_key = kind === 'kit' ? String(fd.get('provider_key') || '').trim() : null;
        const url = String(fd.get('url') || '').trim();
        if (kind === 'xmltv' && !url) throw new Error('Укажите ссылку на XMLTV');
        if (kind === 'kit' && !provider_key) throw new Error('Выберите скрипт KIT');
        await api('/kit/packs/' + packId + '/sources', 'POST', {
          name: name || provider_key || url,
          kind,
          provider_key,
          config: kind === 'xmltv'
            ? {url, ...(fd.get('tz') ? {tz: String(fd.get('tz'))} : {}), ...(fd.get('fill_existing') ? {fill_existing: true} : {})}
            : {region: String(fd.get('region') || '1')},
        });
        tell('Источник добавлен');
        pack = await api('/kit/packs/' + packId);
        paintHeader();
        renderSources();
      },
      grid(
        select('Тип источника', 'kind', [['xmltv', 'Готовый XMLTV по ссылке'], ['kit', 'Сайт по скрипту KIT']], 'xmltv'),
        field('Название', 'name', '', {placeholder: 'Например, vsetv.com'}),
        select('Скрипт KIT (для типа KIT)', 'provider_key',
          [['', '— выберите —'], ...providers.map(p => [p.key, p.title])], ''),
        field('Ссылка на XMLTV (.xml / .xml.gz)', 'url', '', {placeholder: 'https://example.com/epg.xml.gz'}),
        select('Часовой пояс времён без смещения (XMLTV)', 'tz', [['', 'Не нужен: в файле есть смещение (+0300) или это UTC'],
          ['Europe/Moscow', 'Москва (UTC+3)'], ['Europe/Kyiv', 'Киев'], ['Europe/Berlin', 'Берлин'], ['Europe/Minsk', 'Минск'],
          ['Asia/Almaty', 'Алма-Ата'], ['Asia/Tbilisi', 'Тбилиси'], ['Asia/Yerevan', 'Ереван'], ['Asia/Baku', 'Баку'],
          ['Europe/London', 'Лондон'], ['UTC', 'UTC']], ''),
        check('Наполнить уже существующие каналы набора (по id канала), новые не создавать', 'fill_existing', false),
      ),
      bar(submit('Добавить источник'))),
    );

    const addChannelBox = sources.length ? card(
      el('h3', {}, 'Добавить канал вручную'),
      muted('Номер канала на сайте — то, что подставляется в адрес страницы программы (для vsetv.com это число, для итальянских сайтов — часть адреса). Для XMLTV-источника — id канала в том файле.'),
      form(async fd => {
        const sourceId = String(fd.get('source_id') || '');
        await api('/kit/sources/' + sourceId + '/channels', 'POST', {
          name: String(fd.get('name') || '').trim(),
          source_number: String(fd.get('source_number') || '').trim(),
          region: String(fd.get('region') || '').trim() || null,
          slug: String(fd.get('slug') || '').trim() || null,
        });
        tell('Канал добавлен');
        pack = await api('/kit/packs/' + packId);
        paintHeader();
        renderSources();
      },
      grid(
        select('Источник', 'source_id', sources.map(s => [String(s.id), s.name]), String(sources[0].id)),
        field('Название канала', 'name', '', {required: true, placeholder: '1+1 Україна'}),
        field('Номер канала на сайте', 'source_number', '', {required: true, placeholder: '1805'}),
        field('Регион сайта (необязательно)', 'region', '', {placeholder: '2'}),
        field('ID в XMLTV латиницей (необязательно — сделаю сам)', 'slug', '', {placeholder: '1plus1-ukraina'}),
      ),
      bar(submit('Добавить канал'))),
    ) : null;

    const bulkSources = async (action, text) => {
      const r = await api('/kit/packs/' + packId + '/sources/bulk', 'POST', {action});
      tell(text + ': ' + r.changed);
      pack = await api('/kit/packs/' + packId);
      paintHeader();
      renderSources();
    };
    const bulkBox = sources.length ? bar(
      action('Включить все источники', () => bulkSources('enable', 'Включено источников')),
      action('Выключить все источники', async () => { if (confirm('Выключить все источники набора?')) await bulkSources('disable', 'Выключено источников'); }),
      action('Сбросить ошибки', () => bulkSources('clear_errors', 'Ошибки сброшены у источников')),
      action('Скрыть ошибки у всех', () => bulkSources('hide_errors', 'Ошибки скрыты у источников')),
      action('Показывать ошибки у всех', () => bulkSources('show_errors', 'Ошибки снова показываются у источников'))) : null;

    body.replaceChildren(
      catalogHost,
      bulkBox,
      card(rows.length ? table(['Источник', 'Статус', 'Последний запуск', 'Каналов / передач', 'Действия'], rows)
        : el('p', {className: 'empty'}, 'Источников пока нет. Добавьте источник ниже или импортируйте папку KIT.')),
      addBox,
      addChannelBox,
    );
  }

  let chFilter = {source: '0', status: 'all', q: ''};
  const chPicked = new Set();

  async function renderChannels() {
    const res = await api('/kit/packs/' + packId + '/channels');
    const all = res.channels || [];
    const prefix = pack.stalker_prefix || '';
    const state = c => !c.enabled ? 'off' : c.no_programmes ? 'er' : c.short_programmes ? 'short' : 'ok';
    const pass = c => {
      if (chFilter.source !== '0' && String(c.source_id) !== chFilter.source) return false;
      const q = chFilter.q.trim().toLowerCase();
      if (q && !((c.name || '').toLowerCase().includes(q) || (c.slug || '').toLowerCase().includes(q))) return false;
      const st = state(c);
      switch (chFilter.status) {
        case 'bad': return st === 'er' || st === 'short';
        case 'er': return st === 'er';
        case 'new': return !!c.is_new;
        case 'off': return st === 'off';
        case 'hideoff': return st !== 'off';
        default: return true;
      }
    };
    const list = all.filter(pass).sort((a, b) => String(a.name).localeCompare(String(b.name), 'ru', {sensitivity: 'base', numeric: true}));  // по алфавиту названия
    const srcOpts = [['0', 'Все источники'], ...(pack.sources || []).map(x => [String(x.id), x.name])];
    const statusOpts = [['all', 'Все'], ['bad', 'Красные (Er и мало)'], ['er', 'Только Er'], ['new', 'Только NEW'], ['off', 'Только выключенные'], ['hideoff', 'Скрыть выключенные']];
    const mkSelect = (opts, value, onChange) => {
      const sel = el('select', {}, opts.map(([v, t]) => el('option', {value: v}, t)));
      sel.value = value;
      sel.addEventListener('change', () => onChange(sel.value));
      return sel;
    };
    const qInput = el('input', {placeholder: 'Фильтр по названию', value: chFilter.q});
    qInput.addEventListener('change', () => { chFilter.q = qInput.value; renderChannels(); });

    const bulk = async (what, confirmText) => {
      const ids = [...chPicked];
      if (!ids.length) throw new Error('Сначала отметьте каналы галочками');
      if (confirmText && !confirm(confirmText.replace('{n}', ids.length))) return;
      const r = await api('/kit/packs/' + packId + '/channels/bulk', 'POST', {ids, action: what});
      tell('Готово, каналов: ' + r.changed);
      chPicked.clear();
      pack = await api('/kit/packs/' + packId);
      paintHeader();
      renderChannels();
    };

    const allBox = el('input', {type: 'checkbox'});
    allBox.addEventListener('change', () => { list.forEach(c => allBox.checked ? chPicked.add(c.id) : chPicked.delete(c.id)); renderChannels(); });
    allBox.checked = list.length > 0 && list.every(c => chPicked.has(c.id));

    const rows = list.map(c => {
      const noProg = c.no_programmes;
      const shortProg = !noProg && c.short_programmes;
      const slugInput = el('input', {value: c.slug, className: 'kit-w10'});
      const nameInput = el('input', {value: c.name, className: 'kit-w12'});
      const until = c.last_programme_at ? stamp(c.last_programme_at) : 'нет программы';
      const statusNode = !c.enabled ? el('span', {className: 'muted'}, 'выключен')
        : noProg ? el('span', {className: 'bad'}, 'Er · нет программы')
          : shortProg ? el('span', {className: 'bad'}, 'мало · до ' + until)
            : el('span', {className: 'ok'}, 'Ok · до ' + until);
      const box = el('input', {type: 'checkbox', checked: chPicked.has(c.id)});
      box.addEventListener('change', () => { box.checked ? chPicked.add(c.id) : chPicked.delete(c.id); });
      return [
        box,
        el('div', {className: 'stack'}, nameInput, c.is_new ? el('span', {className: 'badge kit-chip new'}, 'NEW') : null),
        el('div', {className: 'stack'}, slugInput, prefix ? el('span', {className: 'muted'}, 'в XML: ' + prefix + c.slug) : null),
        el('div', {className: 'stack'}, c.source_name || '—', el('span', {className: 'muted'}, 'на сайте: ' + (c.source_number || '—'))),
        noProg ? el('span', {className: 'bad'}, '0') : num(c.programmes_count),
        statusNode,
        bar(
          action('Сохранить', async () => {
            await api('/kit/channels/' + c.id, 'PATCH', {name: nameInput.value.trim(), slug: slugInput.value.trim()});
            tell('Канал сохранён');
            renderChannels();
          }),
          action(c.enabled ? 'Выкл' : 'Вкл', async () => {
            await api('/kit/channels/' + c.id, 'PATCH', {enabled: !c.enabled, ...(c.is_new ? {is_new: false} : {})});
            renderChannels();
          }),
          action('Удалить', async () => {
            if (!confirm('Удалить канал «' + c.name + '» из набора вместе с его программой?')) return;
            await api('/kit/channels/' + c.id, 'DELETE');
            renderChannels();
          }),
        ),
      ];
    });
    const summary = el('p', {},
      'Всего каналов: ', el('strong', {}, num(all.length)), ' · показано: ', el('strong', {}, num(list.length)),
      ' · ', el('span', {className: res.missing_count ? 'bad' : 'ok'}, `без программы: ${res.missing_count}`),
      res.short_count > res.missing_count ? el('span', {className: 'bad'}, ` · короче 3 суток: ${res.short_count - res.missing_count}`) : null,
      res.new_count ? el('span', {className: 'ok'}, ` · новых: ${res.new_count}`) : null);
    body.replaceChildren(card(
      summary,
      el('div', {className: 'bar'},
        mkSelect(srcOpts, chFilter.source, v => { chFilter.source = v; renderChannels(); }),
        mkSelect(statusOpts, chFilter.status, v => { chFilter.status = v; renderChannels(); }),
        qInput),
      bar(
        el('span', {className: 'muted'}, 'Отмечено: ' + chPicked.size),
        action('Выключить отмеченные', () => bulk('disable')),
        action('Включить отмеченные', () => bulk('enable')),
        action('Снять NEW', () => bulk('seen')),
        action('Удалить отмеченные', () => bulk('delete', 'Удалить {n} каналов из набора вместе с программой? Отменить нельзя.'))),
      muted('Выключенный канал остаётся в списке, но не обновляется и не попадает в файл. Удобно для каналов с Er, которых на сайте больше нет.'),
      rows.length ? table([allBox, 'Название (по алфавиту)', 'Slug (ID в XMLTV)', 'Источник', 'Передач', 'Программа', 'Действия'], rows)
        : el('p', {className: 'empty'}, 'Каналов по фильтру нет.'),
      legend()));
  }

  async function renderGuide() {
    // Экран «как в КИТ»: слева источники и каналы с отметками Ok/Er, сверху день и категория, справа программа дня, внизу описание.
    const tz = pack.tz || 'Europe/Kyiv';
    const chRes = await api('/kit/packs/' + packId + '/channels');
    const allChannels = chRes.channels || [];
    if (!allChannels.length) {
      body.replaceChildren(card(el('p', {className: 'empty'}, 'В этом наборе пока нет каналов. Импортируйте папку KIT или добавьте источник.')));
      return;
    }
    const todayIn = () => new Date().toLocaleDateString('sv-SE', {timeZone: tz});
    const addDays = (iso, n) => { const d = new Date(iso + 'T12:00:00Z'); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
    const dayLabel = iso => {
      const d = new Date(iso + 'T12:00:00Z');
      const dd = String(d.getUTCDate()).padStart(2, '0');
      const mon = ['янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'][d.getUTCMonth()];
      const wd = ['Вс', 'Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб'][d.getUTCDay()];
      return `${dd} ${mon} (${wd})`;
    };
    const hhmm = ts => new Date(ts * 1000).toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit', timeZone: tz});
    const chip = c => {
      if (c.is_new) return el('span', {className: 'badge kit-chip new'}, 'NEW');
      if (!c.enabled) return el('span', {className: 'badge kit-chip'}, 'выкл');
      if (c.no_programmes) return el('span', {className: 'badge alert kit-chip'}, 'Er');
      if (c.short_programmes) return el('span', {className: 'badge kit-chip warn'}, 'мало');
      return el('span', {className: 'badge success kit-chip'}, 'Ok');
    };

    let sourceId = 0;          // 0 = все источники
    let channelId = (allChannels.find(c => c.enabled) || allChannels[0]).id;
    if (extra[0] === 'channel' && allChannels.some(c => String(c.id) === extra[1] && c.enabled)) channelId = Number(extra[1]);
    let onlyNew = false;
    let day = todayIn();
    let category = '';
    let filter = '';
    let programmes = [];
    let selected = -1;

    const sources = pack.sources || [];
    const sourceSel = el('select', {className: 'kit-w100'},
      el('option', {value: '0'}, 'Все источники (' + allChannels.filter(c => c.enabled).length + ')'),
      sources.map(sr => el('option', {value: String(sr.id)}, sr.name)));
    const filterInput = el('input', {placeholder: 'Фильтр по названию', className: 'kit-w100'});
    const newBtn = el('button', {type: 'button', className: 'badge', title: 'Показать только новые каналы (NEW)', onclick: () => { onlyNew = !onlyNew; paintNewBtn(); paintChannels(); }});
    const paintNewBtn = () => {
      const n = allChannels.filter(c => c.enabled && c.is_new).length;
      newBtn.textContent = (onlyNew ? '✓ Только новые' : 'Посмотреть новые') + ' (' + n + ')';
      newBtn.className = 'badge' + (onlyNew ? ' success' : '');
      newBtn.hidden = !n && !onlyNew;
    };
    const channelBox = el('div', {className: 'kit-pane kit-chlist'});
    const daySel = el('select', {});
    const catSel = el('select', {});
    const progBox = el('div', {className: 'kit-pane kit-proglist'});
    const descBox = el('div', {className: 'kit-pane kit-desc'});
    const infoLine = el('div', {className: 'muted'});

    function fillDays() {
      const t = todayIn();
      const opts = [];
      for (let i = -1; i <= 9; i++) { const iso = addDays(t, i); opts.push(el('option', {value: iso}, dayLabel(iso))); }
      daySel.replaceChildren(...opts);
      daySel.value = day;
    }

    function visibleChannels() {
      const q = filter.trim().toLowerCase();
      return allChannels.filter(c => c.enabled && (!onlyNew || c.is_new) && (!sourceId || c.source_id === sourceId) && (!q || (c.name || '').toLowerCase().includes(q) || (c.slug || '').toLowerCase().includes(q)));
    }

    function paintChannels() {
      const list = visibleChannels();
      channelBox.replaceChildren(...list.map(c => el('div', {
        className: 'kit-ch' + (c.id === channelId ? ' sel' : ''),
        onclick: () => { channelId = c.id; selected = -1; paintChannels(); loadDay(); },
      }, chip(c), el('span', {}, c.name),
        el('button', {type: 'button', className: 'kit-chmini', title: 'Обновить только этот канал и пересобрать XML набора',
          onclick: e => { e.stopPropagation(); channelId = c.id; selected = -1; paintChannels(); loadDay(); runFor('channel'); }}, '⟳'))));
      if (!list.length) channelBox.replaceChildren(el('p', {className: 'empty kit-pad'}, 'Нет каналов по фильтру.'));
    }

    const runBox = el('div', {className: 'kit-chrun'});
    let runTimer = null;
    const stopRunTimer = () => { clearInterval(runTimer); runTimer = null; };
    async function reloadChannels() {
      const fresh = await api('/kit/packs/' + packId + '/channels');
      allChannels.splice(0, allChannels.length, ...(fresh.channels || []));
      paintNewBtn();
      paintChannels();
      await loadDay();
    }
    // Обновить один канал или весь источник канала: процент, «Стоп», в конце — дата обновления и новая программа
    async function runFor(kind) {
      const c = allChannels.find(x => x.id === channelId);
      if (!c) return;
      const base = kind === 'channel' ? '/kit/channels/' + c.id : '/kit/sources/' + c.source_id;
      const label = kind === 'channel' ? 'Канал «' + c.name + '»' : 'Источник «' + (c.source_name || '') + '»';
      try { await api(base + '/run', 'POST'); } catch (e) { tell(e.message, true); return; }
      stopRunTimer();
      const progress = el('progress', {value: 0, max: 100});
      const text = el('span', {className: 'muted'}, label + ': запускаю…');
      const stopBtn = el('button', {type: 'button', title: 'Остановить: уже собранное сохранится', onclick: async () => { stopBtn.disabled = true; try { await api(base + '/stop', 'POST'); } catch (e) { tell(e.message, true); } }}, '⏹ Стоп');
      runBox.replaceChildren(progress, text, stopBtn);
      let seen = false, polls = 0;
      runTimer = setInterval(async () => {
        let s;
        try { s = await api(base + '/state'); } catch { return; }
        polls++;
        if (s.running) seen = true;
        const pr = s.progress;
        if (pr) { progress.value = pr.percent; text.textContent = `${label}: ${pr.percent}%` + (pr.channels_total ? ` · каналов ${pr.channels_done}/${pr.channels_total}` : '') + (pr.stopping ? ' · останавливаю…' : ''); }
        if (!s.running && (seen || polls > 3)) {
          stopRunTimer();
          const r = s.result;
          const bad = r ? !r.ok : (s.last_ok === 0 || !!s.last_error);
          text.textContent = label + (r ? (r.ok ? ': обновлён, передач ' + num(r.programmes) : ': не получилось — ' + (r.error || 'ошибка'))
            : ': готово, каналов ' + num(s.channels) + ', передач ' + num(s.last_programmes) + (bad ? ' (были ошибки)' : '')) + ' · ' + stamp(Date.now() / 1000);
          text.className = bad ? 'bad' : 'ok';
          runBox.replaceChildren(text);
          try { await reloadChannels(); } catch { /* список обновится при следующем открытии */ }
        }
      }, 1500);
    }

    function paintDesc() {
      const p = selected >= 0 ? shown()[selected] : null;
      if (!p) { descBox.replaceChildren(el('span', {className: 'muted'}, 'Выберите передачу — здесь появится её описание.')); return; }
      const meta = [p.category, p.year, p.country, p.rating].filter(Boolean).join(' · ');
      descBox.replaceChildren(
        el('div', {}, el('strong', {}, `${hhmm(p.start_utc)}–${hhmm(p.stop_utc)}  ${p.title}${p.series ? ' ' + p.series : ''}`)),
        meta ? el('div', {className: 'muted'}, meta) : null,
        el('div', {className: 'kit-gap'}, p.description || 'Описания нет.'));
    }

    const shown = () => programmes.filter(p => !category || p.category === category);

    function paintProgrammes() {
      const list = shown();
      if (!list.length) {
        progBox.replaceChildren(el('p', {className: 'empty kit-pad'}, 'На выбранный день передач нет.'));
        paintDesc();
        return;
      }
      progBox.replaceChildren(...list.map((p, i) => el('div', {
        className: 'kit-prow' + (i === selected ? ' sel' : ''),
        onclick: () => { selected = i; paintProgrammes(); },
      }, el('span', {className: 'muted kit-nw'}, dayLabel(day)), el('span', {className: 'kit-nw'}, hhmm(p.start_utc)), el('span', {}, p.title + (p.series ? ' ' + p.series : '')))));
      paintDesc();
    }

    async function loadDay() {
      const c = allChannels.find(x => x.id === channelId);
      infoLine.textContent = c ? `${c.name} · передач в наборе: ${num(c.programmes_count)}` + (c.last_programme_at ? ' · программа есть до ' + new Date(c.last_programme_at * 1000).toLocaleString('ru-RU', {timeZone: tz, day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}) : ' · программы нет') + (c.checked_at ? ' · обновлён ' + stamp(c.checked_at) : ' · ещё не обновлялся отдельно') + (c.ignore_error ? ' · ошибка игнорируется' : '') : '';
      progBox.replaceChildren(el('p', {className: 'empty kit-pad'}, 'Загрузка…'));
      const g = await api(`/kit/channels/${channelId}/guide?day=${encodeURIComponent(day)}`);
      programmes = g.programmes || [];
      const cats = [...new Set(programmes.map(p => p.category).filter(Boolean))];
      catSel.replaceChildren(el('option', {value: ''}, '<Категория>'), ...cats.map(x => el('option', {value: x}, x)));
      if (!cats.includes(category)) category = '';
      catSel.value = category;
      paintProgrammes();
    }

    sourceSel.addEventListener('change', () => { sourceId = Number(sourceSel.value); const l = visibleChannels(); if (l.length && !l.some(c => c.id === channelId)) { channelId = l[0].id; loadDay(); } paintChannels(); });
    filterInput.addEventListener('input', () => { filter = filterInput.value; paintChannels(); });
    paintNewBtn();
    daySel.addEventListener('change', () => { day = daySel.value; selected = -1; loadDay(); });
    catSel.addEventListener('change', () => { category = catSel.value; selected = -1; paintProgrammes(); });
    const shift = n => { day = addDays(day, n); fillDays(); if (![...daySel.options].some(o => o.value === day)) { day = daySel.options[daySel.options.length - 1].value; } daySel.value = day; selected = -1; loadDay(); };

    fillDays();
    body.replaceChildren(card(
      el('div', {className: 'kit-layout'},
        el('div', {className: 'stack'}, sourceSel, filterInput, newBtn, channelBox),
        el('div', {className: 'stack'},
          bar(action('◀', () => shift(-1)), daySel, action('▶', () => shift(1)), catSel),
          bar(
            action('⟳ Обновить канал', () => runFor('channel'), true, 'Скачать программу только выбранного канала и пересобрать XML набора. Остальные каналы не трогаются.'),
            action('⟳ Обновить источник', () => runFor('source'), false, 'Скачать все каналы источника выбранного канала и пересобрать XML набора.'),
            action('Игнорировать ошибку', async () => {
              const c = allChannels.find(x => x.id === channelId); if (!c) return;
              const flag = !c.ignore_error;
              await api('/kit/channels/' + c.id + '/ignore-error', 'POST', {ignore: flag, note: 'оператор: программа появится позже / канал отключён в источнике'});
              tell(flag ? 'Ошибка канала «' + c.name + '» игнорируется: набор из-за него больше не краснеет' : 'Ошибка канала «' + c.name + '» снова учитывается');
              await reloadChannels();
            }, false, 'Вы знаете, что программа на этом канале появится позже (или канал отключён на сайте): ошибка больше не считается. Повторное нажатие возвращает её.')),
          runBox, infoLine, progBox, descBox)),
      legend(),
    ));
    paintChannels();
    await loadDay();
  }

  async function renderRuns() {
    const res = await api('/kit/runs?pack=' + packId);
    const runs = res.runs || [];
    const rows = runs.map(r => {
      const dur = r.finished_at && r.started_at ? Math.max(0, Math.round(r.finished_at - r.started_at)) + ' с' : 'идёт…';
      const status = r.finished_at == null ? 'идёт' : r.ok ? el('span', {className: 'ok'}, '✓ успешно') : el('span', {className: 'bad'}, '✗ с ошибками');
      const errs = r.errors?.length ? el('details', {}, el('summary', {className: 'bad'}, `Ошибок: ${r.errors.length}`),
        el('ul', {}, r.errors.slice(0, 200).map(e => el('li', {}, [e.source, e.channel, e.error].filter(Boolean).join(' · '), e.url ? el('div', {className: 'muted'}, e.url) : null, e.detail ? el('div', {className: 'muted'}, 'тех. подробности: ' + e.detail) : null)))) : '—';
      return [stamp(r.started_at), dur, r.source_name || 'Весь набор', status, `${num(r.channels)} / ${num(r.programmes)}`, errs];
    });
    body.replaceChildren(card(
      rows.length ? table(['Начало', 'Длительность', 'Объём', 'Статус', 'Каналов / передач', 'Ошибки'], rows)
        : el('p', {className: 'empty'}, 'Сборов пока не было.')));
  }

  async function renderFile() {
    const f = pack.file || {};
    body.replaceChildren(
      card(
        el('h2', {}, 'Готовый файл XMLTV'),
        table(['Параметр', 'Значение'], [
          ['Адрес .xml.gz (для Stalker)', urlCell(f.gz_url || '')],
          ['Адрес .xml', urlCell(f.xml_url || '')],
          ['Размер .xml / .xml.gz', `${bytes(f.xml_size)} / ${bytes(f.gz_size)}`],
          ['Время генерации', f.generated_at ? stamp(f.generated_at) + ' (' + ago(f.generated_at) + ')' : 'ещё не создан'],
        ]),
      ),
      f.xml_exists || f.gz_exists ? null : card(el('p', {className: 'empty'}, 'Файл ещё не сформирован. Нажмите «Собрать сейчас».')),
    );
  }

  async function openLinkedCatalog() {
    if (extra[0] !== 'catalog' || !extra[1]) return;
    const src = (pack.sources || []).find(x => String(x.id) === extra[1]);
    extra = [];
    if (src) { await openCatalog(src); setTimeout(() => catalogHost.scrollIntoView({block: 'start', behavior: 'smooth'}), 50); }
  }

  async function paintTab() {
    if (tab === 'sources') { await renderSources(); await openLinkedCatalog(); }
    else if (tab === 'channels') await renderChannels();
    else if (tab === 'guide') await renderGuide();
    else if (tab === 'runs') await renderRuns();
    else await renderFile();
  }

  function startPoll() {
    clearInterval(timer);
    if (pack.running) {
      timer = setInterval(async () => {
        try { pack = await api('/kit/packs/' + packId); } catch { return; }
        paintHeader();
        if (tab === 'sources' && pack.running) renderSources();
        if (!pack.running) {
          clearInterval(timer);
          paintTab();
        }
      }, 2500);
    }
  }

  paintHeader();
  await paintTab();
  startPoll();

  return {
    node: el('div', {className: 'stack'}, topBox, body),
    dispose: () => clearInterval(timer),
  };
}

// ---------- редактор скриптов сайтов (#epg/kit/scripts) ----------
async function scriptsView() {
  const root = el('div', {className: 'stack'});
  const FILES = ['channels.ini', 'schedule.ini', 'regions.ini', 'icons.ini', 'provider.ini'];
  let list = (await api('/kit/providers')).providers;
  let current = null;   // {key, title, files, chromium}
  let fileName = 'schedule.ini';
  let area = null;
  const testOut = el('div', {className: 'stack'});

  async function open(key) {
    current = await api('/kit/providers/' + encodeURIComponent(key));
    if (!(fileName in current.files)) fileName = Object.keys(current.files).find(n => n.endsWith('.ini')) || 'schedule.ini';
    testOut.replaceChildren();
    paint();
  }

  async function createNew() {
    const key = (window.prompt('Имя нового скрипта (например mysite.com):') || '').trim();
    if (!key) return;
    const created = await api('/kit/providers', 'POST', {key, title: key});
    list = (await api('/kit/providers')).providers;
    await open(created.key);
    tell('Создан шаблон скрипта «' + key + '». Замените адреса и правила на свои и нажмите «Проверить».');
  }

  async function saveFile() {
    if (!current) return;
    const saved = await api('/kit/providers/' + encodeURIComponent(current.key), 'PUT', {files: {[fileName]: area.value}});
    current = saved;
    tell('Сохранено: ' + fileName + '. Новый скрипт сработает при следующем сборе.');
  }

  function testBox() {
    const what = el('select', {}, el('option', {value: 'channels'}, 'Список каналов сайта'), el('option', {value: 'schedule'}, 'Программа одного канала'));
    const region = el('input', {value: '1', placeholder: 'регион (Region.Number)'});
    const number = el('input', {placeholder: 'номер канала (Channel.Number) для программы'});
    const run = async () => {
      testOut.replaceChildren(muted('Проверяю…'));
      const r = await api('/kit/providers/' + encodeURIComponent(current.key) + '/test', 'POST',
        {what: what.value, region: region.value.trim() || '1', number: number.value.trim(), name: 'Тест'});
      const reqs = (r.requests || []).map(q => el('details', {},
        el('summary', {}, (q.error ? '✗ ' : '✓ ') + q.method + ' ' + q.url + (q.bytes != null ? '  (' + q.bytes + ' байт)' : '')),
        (q.error ? el('p', {className: 'error'}, q.error) : null), el('pre', {className: 'kit-code-view'}, 'Заголовки запроса: ' + JSON.stringify(q.sent || {}) + '\nНачало ответа:\n' + (q.head || ''))));
      const rows = (r.items || []).map(i => what.value === 'channels' ? [i.number, i.name] : [i.start, i.title]);
      testOut.replaceChildren(card(
        el('h3', {}, r.ok && r.count ? 'Найдено: ' + r.count : 'Ничего не получилось'),
        r.error ? el('p', {className: 'error'}, r.error) : null,
        rows.length ? table(what.value === 'channels' ? ['Номер', 'Канал'] : ['Время', 'Передача'], rows) : null,
        el('h3', {}, 'Какие адреса открывались'), ...reqs));
    };
    return card(
      el('h3', {}, 'Проверить скрипт'),
      muted('Запускает скрипт на сервере, ничего не сохраняет. Сначала сохраните файл, затем проверьте.'),
      el('div', {className: 'bar'}, el('label', {}, 'Что проверить', what), el('label', {}, 'Регион', region), el('label', {}, 'Канал', number)),
      bar(action('Проверить', run, true)),
      testOut);
  }

  function paint() {
    const sel = el('select', {onchange: e => { if (e.target.value) open(e.target.value); }},
      el('option', {value: ''}, '— выберите скрипт —'),
      list.map(p => el('option', {value: p.key, selected: current && current.key === p.key}, p.key + (p.used ? ' (источников: ' + p.used + ')' : ''))));
    const parts = [
      heading('Скрипты сайтов',
        el('a', {href: '#epg/kit', className: 'button'}, '← К наборам'),
        action('Новый скрипт', createNew, true)),
      muted('Скрипт — это правила, по которым панель читает сайт телепрограммы (тот же формат, что в программе КИТ: файлы channels.ini — каналы, schedule.ini — программа). Здесь можно править импортированные скрипты и писать свои.'),
      card(el('label', {}, 'Скрипт', sel))];
    if (current) {
      const tabs = Array.from(new Set([...FILES.filter(n => n in current.files), ...Object.keys(current.files).filter(n => n.endsWith('.ini'))]));
      area = el('textarea', {className: 'kit-code', value: current.files[fileName] ?? '', spellcheck: false});
      area.setAttribute('rows', '22');
      parts.push(card(
        el('h2', {}, current.key),
        current.chromium ? el('p', {className: 'error'}, 'Этому скрипту нужен браузер Chromium (секции [web]). На сервере его нет — такой источник будет помечен «нужен Chromium» и не соберётся. Если сайт можно прочитать обычным запросом, перепишите скрипт без [web]; если нет — Chromium ставится на сервер отдельно и только с вашего слова (с бэкапом).') : null,
        el('div', {className: 'bar'}, tabs.map(n => action(n + (n === fileName ? ' •' : ''), () => { fileName = n; paint(); }))),
        area,
        bar(action('Сохранить файл', saveFile, true),
          action('Удалить скрипт', async () => {
            if (!window.confirm('Удалить скрипт «' + current.key + '»? Источники с ним удалить нужно заранее.')) return;
            await api('/kit/providers/' + encodeURIComponent(current.key), 'DELETE');
            list = (await api('/kit/providers')).providers; current = null; paint();
          }))),
        testBox());
    }
    root.replaceChildren(...parts);
  }
  paint();
  return {node: root, dispose: () => {}};
}

export function kitView(page) {
  const parts = page.split('/');
  const packId = parts[2] ? Number(parts[2]) : null;
  if (parts[2] === 'scripts') return scriptsView();
  if (parts[2] === 'errors') return errorsView();
  if (parts[2] === 'search') return searchView();
  if (parts[2] === 'novelties') return noveltiesView();
  if (packId) return packDetailView(packId, parts[3] || 'guide', parts.slice(4));
  return packsListView();
}


async function noveltiesView() {
  // список ходит с сервера страницами (по 50), фильтры и поиск считаются на сервере — страница открывается сразу
  const holder = el('div', {className: 'stack'});
  const picked = new Set();
  const st = {type: '', pack: 0, q: '', page: 1, size: 50};
  let d = {items: [], total: 0, page: 1, pages: 1, counts: {all: 0, new: 0, renamed: 0, idchange: 0}, packs: [], count: 0};
  let timer = null;
  const TYPES = {new: ['Новые', 'badge success', 'Новый'], renamed: ['Переименованные', 'badge warn', 'Переименован'], idchange: ['Сменили ID', 'badge danger', 'Сменился ID']};
  const when = ts => ts ? new Date(ts * 1000).toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit'}) : '—';
  const item = i => ({kind: i.kind, id: i.id, type: i.type});
  const filt = () => ({type: st.type, pack_id: st.pack, q: st.q});
  async function load() {
    const qs = new URLSearchParams({type: st.type, pack_id: String(st.pack), q: st.q, page: String(st.page), size: String(st.size)});
    d = await api('/kit/novelties?' + qs.toString());
    st.page = d.page;
    paint();
  }
  async function act(path, body, text) {
    const r = await api('/kit/novelties/' + path, 'POST', body);
    tell(text + ': ' + (r.added ?? r.dismissed)); picked.clear(); await load();
  }
  const sel = (items) => items.filter(i => picked.has(i.key)).map(item);
  function paint() {
    const list = d.items;
    const chips = [['', 'Всё', d.counts.all], ...Object.entries(TYPES).map(([k, v]) => [k, v[0], d.counts[k]])]
      .map(([k, label, n]) => el('button', {type: 'button', className: 'badge' + (st.type === k ? ' success' : ''), onclick: () => { st.type = k; st.page = 1; load(); }}, label + ' (' + n + ')'));
    const packSel = el('select', {'aria-label': 'Набор'}, el('option', {value: '0'}, 'Все наборы'),
      d.packs.map(p => el('option', {value: String(p.id), selected: p.id === st.pack}, p.title + ' (' + p.n + ')')));
    packSel.onchange = () => { st.pack = Number(packSel.value); st.page = 1; load(); };
    const search = el('input', {type: 'search', value: st.q, placeholder: 'Поиск по каналу, источнику, набору', 'aria-label': 'Поиск', className: 'nov-search'});
    search.oninput = () => { clearTimeout(timer); timer = setTimeout(() => { st.q = search.value.trim(); st.page = 1; load().then(() => { const s = holder.querySelector('.nov-search'); if (s) { s.focus(); s.setSelectionRange(s.value.length, s.value.length); } }); }, 350); };
    const all = el('input', {type: 'checkbox', checked: list.length > 0 && list.every(i => picked.has(i.key)), 'aria-label': 'Отметить все на странице',
      onchange: e => { list.forEach(i => e.target.checked ? picked.add(i.key) : picked.delete(i.key)); paint(); }});
    const rows = list.map(i => el('tr', {},
      el('td', {}, el('input', {type: 'checkbox', checked: picked.has(i.key), 'aria-label': 'Отметить', onchange: e => { e.target.checked ? picked.add(i.key) : picked.delete(i.key); }})),
      el('td', {className: 'nov-nw'}, when(i.at)),
      el('td', {}, el('a', {href: '#epg/kit/' + i.pack_id + '/guide'}, i.pack), i.group ? el('div', {className: 'muted'}, i.group) : null),
      el('td', {}, i.source),
      el('td', {}, el('span', {className: TYPES[i.type][1]}, TYPES[i.type][2]), ' ', el('b', {}, i.name),
        i.type === 'renamed' ? el('div', {className: 'muted'}, 'было: ' + i.prev_name) : null,
        i.type === 'idchange' ? el('div', {className: 'muted'}, 'ID на сайте: ' + i.prev_number + ' → ' + i.number) : null,
        i.region ? el('div', {className: 'muted'}, 'регион ' + i.region) : null),
      el('td', {}, i.in_pack ? el('span', {className: 'badge success'}, i.enabled ? 'в наборе' : 'в наборе, выкл') : el('span', {className: 'badge warn'}, 'не добавлен')),
      el('td', {}, el('div', {className: 'nov-acts'},
        i.channel_id ? el('a', {href: '#epg/kit/' + i.pack_id + '/guide/channel/' + i.channel_id, className: 'button', title: 'Открыть канал и его программу'}, 'Канал')
          : el('a', {href: '#epg/kit/' + i.pack_id + '/sources/catalog/' + i.source_id, className: 'button', title: 'Открыть список каналов этого источника'}, 'Источник'),
        (i.type !== 'new' ? i.in_pack : (!i.in_pack || !i.enabled)) ? action(i.type === 'renamed' ? 'Новое имя' : i.type === 'idchange' ? 'Новый ID' : 'В набор',
          () => act('add', {items: [item(i)]}, i.type === 'new' ? 'Добавлено' : 'Применено'), true) : null,
        action('Убрать', () => act('dismiss', {items: [item(i)]}, 'Убрано из списка'))))));
    const pager = bar(
      action('«', () => { st.page = 1; load(); }), action('‹ Назад', () => { st.page = Math.max(1, st.page - 1); load(); }),
      el('span', {className: 'muted'}, 'Страница ' + d.page + ' из ' + d.pages + ' · всего ' + d.total),
      action('Вперёд ›', () => { st.page = Math.min(d.pages, st.page + 1); load(); }), action('»', () => { st.page = d.pages; load(); }));
    holder.replaceChildren(
      card(bar(...chips), bar(packSel, search),
        bar(el('span', {className: 'muted'}, 'Отмечено: ' + picked.size),
          action('Добавить отмеченные', () => picked.size ? act('add', {items: sel(list)}, 'Добавлено') : tell('Сначала отметьте каналы галочками', true), true),
          action('Убрать отмеченные', () => picked.size ? act('dismiss', {items: sel(list)}, 'Убрано из списка') : tell('Сначала отметьте каналы галочками', true)),
          action('Убрать ВСЕ по фильтру (' + d.total + ')', () => {
            if (d.total && window.confirm('Убрать из списка все ' + d.total + ' записей по текущему фильтру? Сами каналы не меняются.')) act('dismiss', {items: [], filtered: filt()}, 'Убрано из списка');
          }))),
      list.length ? card(el('div', {className: 'nov-wrap'}, el('table', {className: 'nov-table'},
        el('thead', {}, el('tr', {}, el('th', {}, all), ...['Найден', 'Набор', 'Источник', 'Канал', 'Состояние', 'Действия'].map(h => el('th', {}, h)))),
        el('tbody', {}, rows))), pager) : card(el('p', {className: 'empty'}, 'Ничего не найдено. Изменения появляются после «Новые каналы» (сканирование сайтов) и пропадают, когда вы нажимаете «Убрать».')));
  }
  await load();
  return {node: el('div', {className: 'stack'}, heading('Новинки и изменения телеканалов', el('a', {href: '#epg/kit', className: 'button'}, '← К наборам')),
    muted('Что изменилось на сайтах-источниках после сканирования: новые каналы, переименованные и сменившие ID. Запись остаётся здесь, пока вы сами не нажмёте «Убрать». Список показывается страницами по 50.'),
    holder), dispose: () => clearTimeout(timer)};
}


async function errorsView() {
  let d = await api('/kit/errors');
  const holder = el('div', {className: 'stack'});
  const picked = new Set();      // отмеченные источники (из любых наборов)
  let filter = 'all';            // all | script | layout | blocked | gone | temp | browser | other
  const KINDS = {script: 'ошибка скрипта (решаемо)', layout: 'сайт изменился', blocked: 'доступ закрыт', gone: 'страницы нет', temp: 'временная', browser: 'нужен браузер', other: 'другое'};
  const reload = async () => { d = await api('/kit/errors'); paint(); };
  const allSources = () => d.packs.flatMap(p => p.sources.map(s => ({...s, pack_id: p.pack_id, pack: p.pack})));
  const visible = () => allSources().filter(s => filter === 'all' || s.category === filter);
  const selBox = el('span', {className: 'muted'});
  const paintSel = () => { selBox.textContent = picked.size ? 'Отмечено источников: ' + picked.size : ''; };
  async function bulk(act, text, confirmText) {
    if (!picked.size) { tell('Сначала отметьте источники галочками', true); return; }
    if (confirmText && !confirm(confirmText.replace('{n}', picked.size))) return;
    const r = await api('/kit/sources/bulk', 'POST', {action: act, ids: [...picked]});
    tell(text + ': ' + r.changed); picked.clear(); await reload();
  }
  function paint() {
    const counts = {};
    allSources().forEach(s => { counts[s.category] = (counts[s.category] || 0) + 1; });
    const filters = bar(...['all', ...Object.keys(KINDS)].map(k => {
      const n = k === 'all' ? allSources().length : (counts[k] || 0);
      return n || k === 'all' ? action((k === 'all' ? 'Все' : KINDS[k]) + ' (' + n + ')', () => { filter = k; paint(); }) : null;
    }));
    const nHidden = allSources().filter(s => s.hidden).length;
    const legend = card(el('p', {}, el('span', {className: 'bad'}, 'Красные: ' + (allSources().length - nHidden)), ' · ', el('span', {className: 'warn'}, '⚠ Жёлтые (известные проблемы, скрыты из красного, на них стоит обратить внимание позже): ' + nHidden)));
    const blocks = d.packs.map(p => {
      const rows = p.sources.filter(s => filter === 'all' || s.category === filter);
      if (filter !== 'all' && !rows.length) return null;
      return card(
        el('h2', {}, el('a', {href: '#epg/kit/' + p.pack_id + '/sources'}, p.pack), p.enabled ? '' : ' (выключен)'),
        rows.length ? table(['', 'Источник', 'Что не так', 'Что делать', 'Каналов', 'Последняя попытка', ''], rows.map(s => [
          el('input', {type: 'checkbox', checked: picked.has(s.id), onchange: e => { e.target.checked ? picked.add(s.id) : picked.delete(s.id); paintSel(); }}),
          el('span', {className: s.hidden ? 'warn' : ''}, (s.hidden ? '⚠ ' : '') + s.name + (s.hidden ? ' · известная проблема (скрыта из красного)' : '') + (s.enabled ? '' : ' · отключён')),
          el('div', {}, el('span', {className: 'kit-errtag ' + s.category}, s.label), el('div', {className: s.hidden ? 'warn' : 'muted'}, s.browser ? 'нужен браузер (Chromium) — на сервере не работает' : s.error)),
          s.advice,
          s.channels, s.last_run_at ? stamp(s.last_run_at) : '—',
          bar(
            el('a', {href: '#epg/kit/' + p.pack_id + '/sources', className: 'button'}, 'Открыть набор'),
            s.enabled ? action('Отключить', async () => { await api('/kit/sources/' + s.id, 'PATCH', {enabled: false}); tell('Источник отключён (остаётся в наборе)'); await reload(); }) : null,
            action('Удалить насовсем', async () => {
              if (!confirm('Удалить источник «' + s.name + '» вместе с его каналами в этом наборе? Новый импорт KIT его не вернёт.')) return;
              await api('/kit/sources/' + s.id, 'DELETE'); tell('Источник удалён и больше не вернётся при импорте'); await reload();
            }))])) : muted('Источники в порядке.'),
        p.run_errors.length ? el('div', {}, el('strong', {}, 'Ошибки последнего сбора по каналам:'),
          el('p', {className: 'muted'}, 'Если вы знаете, что программа на канале появится позже или канал отключён на сайте, нажмите «Игнорировать ошибку»: она больше не краснит набор.'),
          ...p.run_errors.map(r => el('div', {}, el('strong', {}, r.source + ' — ' + r.count),
            el('ul', {}, (r.items || []).map(it => el('li', {}, (it.channel ? it.channel + ' · ' : '') + it.error + ' ',
              !it.channel ? null : action('Игнорировать ошибку', async () => {
                await api('/kit/errors/ignore', 'POST', {pack_id: p.pack_id, source: r.source === '—' ? '' : r.source, channel: it.channel, note: 'оператор: программа появится позже / канал отключён в источнике'});
                tell('Ошибка канала «' + it.channel + '» игнорируется'); await reload();
              }, false, 'Не считать эту ошибку: программа появится позже или канал отключён в источнике.'))))))) : null,
        p.ignored && p.ignored.length ? el('details', {}, el('summary', {className: 'muted'}, 'Игнорируемые ошибки: ' + p.ignored.length),
          el('ul', {}, p.ignored.map(it => el('li', {}, it.source + ' · ' + it.channel + ' ',
            action('Вернуть ошибку', async () => { await api('/kit/channels/' + it.channel_id + '/ignore-error', 'POST', {ignore: false}); tell('Ошибка снова учитывается'); await reload(); }, false, 'Снова считать отсутствие программы ошибкой.'))))) : null);
    }).filter(Boolean);
    const removed = d.removed.length ? card(el('h2', {}, 'Удалённые источники (не возвращаются при импорте)'), table(['Набор', 'Источник', 'Удалён', ''], d.removed.map(r => [
      r.pack_title, r.name, stamp(r.removed_at),
      action('Разрешить снова', async () => { await api('/kit/removed/restore', 'POST', {pack_id: r.pack_id, provider_key: r.provider_key}); tell('Разрешено: при следующем импорте источник появится'); await reload(); })]))) : null;
    const tools = card(el('h2', {}, 'Пакетные действия'), filters,
      bar(
        action('Отметить все видимые', () => { visible().forEach(s => picked.add(s.id)); paint(); paintSel(); }),
        action('Снять отметки', () => { picked.clear(); paint(); paintSel(); }),
        action('Отключить отмеченные', () => bulk('disable', 'Отключено', null)),
        action('Включить отмеченные', () => bulk('enable', 'Включено', null)),
        action('Скрыть ошибки навсегда', () => bulk('hide_errors', 'Ошибки скрыты', 'Скрыть ошибки у {n} отмеченных источников? Они перестанут попадать в красное и в журнал (источник остаётся в наборе).')),
        action('Удалить отмеченные насовсем', () => bulk('delete', 'Удалено', 'Удалить {n} отмеченных источников вместе с их каналами в наборах? Новый импорт KIT их не вернёт.'))),
      selBox);
    holder.replaceChildren(tools, legend, ...(blocks.length ? blocks : [card(el('p', {className: 'empty'}, 'Ошибок нет — всё собирается.'))]), ...(removed ? [removed] : []));
    paintSel();
  }
  paint();
  const checkBox = el('div', {className: 'stack'});
  async function checkData() {
    const r = await api('/kit/data/check');
    checkBox.replaceChildren(r.channels ? card(
      el('h2', {}, 'Проверка данных: каналов с наложением передач — ' + r.channels),
      ...r.packs.map(p => el('div', {}, el('strong', {}, p.pack + ': '), p.channels.slice(0, 12).map(c => c.name + ' (' + c.overlaps + ')').join(', ') + (p.channels.length > 12 ? ' …' : ''))),
      muted('Чаще всего это остатки старых сборов (даты сбились). Решение: «Стереть передачи» у этого набора и «Собрать» заново.'))
      : card(el('p', {className: 'ok'}, 'Проверка данных: накладывающихся передач нет.')));
  }
  return {node: el('div', {className: 'stack'}, heading('Журнал общих ошибок EPG KIT', el('a', {href: '#epg/kit', className: 'button'}, '← К наборам'), action('Обновить', reload),
    el('a', {href: '/api/admin/kit/errors/report', className: 'button', download: 'epgkit-errors.txt'}, 'Скачать все ошибки (текстом)'),
    action('Проверить данные (дубли, наложения)', checkData),
    action('Почистить кракозябры и дубли', async () => { const r = await api('/kit/data/repair', 'POST'); tell(`Исправлено \\u-кодов: ${r.escapes_fixed}, убрано битых строк: ${r.broken_removed}, дублей: ${r.duplicates_removed}`); })),
    muted('Здесь видно, какие наборы и сайты-источники собираются плохо. Если сайт уже не актуален — «Удалить насовсем»: он не вернётся при следующем импорте скриптов KIT. «Отключить» оставляет источник в наборе, но не опрашивает.'), checkBox, holder)};
}


// ---------- глобальный поиск канала (#epg/kit/search) ----------
function searchView() {
  const holder = el('div', {className: 'stack'});
  const when = ts => ts ? new Date(ts * 1000).toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', year: '2-digit', hour: '2-digit', minute: '2-digit'}) : '—';
  const input = el('input', {type: 'search', placeholder: 'Название или ID канала, например 1+1', autofocus: true, style: 'min-width:320px'});
  const out = el('div', {});
  let timer = null, seq = 0;
  async function run() {
    const q = input.value.trim();
    if (q.length < 2) { out.replaceChildren(muted('Введите хотя бы 2 символа.')); return; }
    const my = ++seq;
    out.replaceChildren(muted('Ищу по всем источникам…'));
    let d;
    try { d = await api('/kit/search?q=' + encodeURIComponent(q)); } catch (e) { out.replaceChildren(muted('Ошибка поиска: ' + e.message)); return; }
    if (my !== seq) return;
    if (!d.rows.length) { out.replaceChildren(muted('Ничего не найдено.')); return; }
    const rows = d.rows.map(r => el('tr', {},
      el('td', {}, el('b', {}, r.name), r.region ? el('div', {className: 'muted'}, r.region) : null, r.error ? el('div', {className: 'muted'}, '⚠ ' + r.error) : null),
      el('td', {}, el('code', {}, r.id), r.number ? el('div', {className: 'muted'}, '№ ' + r.number) : null),
      el('td', {}, r.source, el('div', {className: 'muted'}, r.group + (r.enabled ? '' : ' · выключен'))),
      el('td', {}, when(r.updated)),
      el('td', {}, r.last_programme ? when(r.last_programme) : '—'),
      el('td', {}, bar(
        r.panel ? el('a', {href: r.panel, className: 'button'}, 'Открыть в панели') : null,
        r.view ? el('a', {href: r.view, className: 'button', target: '_blank'}, 'Программа') : null,
        r.source_view ? el('a', {href: r.source_view, className: 'button', target: '_blank'}, 'Источник') : null))));
    out.replaceChildren(muted('Найдено: ' + d.total + (d.truncated ? ' (показаны первые ' + d.rows.length + ')' : '')),
      el('table', {}, el('thead', {}, el('tr', {}, ...['Канал', 'ID', 'Источник', 'Источник обновлён', 'Программа до', ''].map(t => el('th', {}, t)))), el('tbody', {}, ...rows)));
  }
  input.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(run, 400); });
  input.addEventListener('keydown', e => { if (e.key === 'Enter') { clearTimeout(timer); run(); } });
  holder.append(heading('Найти канал по всем источникам', el('a', {href: '#epg/kit', className: 'button'}, '← К наборам')),
    muted('Ищет по названию и ID во всех наборах EPG KIT, а также в IPTVX, IPTVX Free и EPG.one. Для каждого совпадения видно, в каком источнике канал, когда источник обновлялся и до какого числа есть программа.'),
    el('div', {className: 'bar'}, input, el('button', {type: 'button', onclick: run}, 'Найти')), out);
  setTimeout(() => input.focus(), 0);
  return {node: holder, dispose: () => clearTimeout(timer)};
}
