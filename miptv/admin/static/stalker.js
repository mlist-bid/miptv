// Раздел «Сталкер портал»: дополнительная оболочка над порталом Stalker оператора.
// Существующее в Stalker здесь только для просмотра; правка и удаление — только того, что создано этой панелью.
// Все изменения пишутся в «Журнал и откат» с копией «до».
import {action, api, bar, card, check, copy, el, field, form, select, submit, table, tell} from './common.js';
import {dialog} from './playlists.js';
import {epgSiteView} from './epgsite.js';
import {backupsBlock, genresView} from './stalkeredit.js';

const base = '/stalker';
const SVG = 'http://www.w3.org/2000/svg';
const num = value => value == null ? '—' : Number(value).toLocaleString('ru-RU');
const empty = text => el('p', {className: 'empty'}, text);
const muted = text => el('p', {className: 'muted'}, text);
const badge = (text, kind = '') => el('span', {className: 'badge ' + kind}, text);
const heading = (title, ...actions) => el('div', {className: 'bar spread'}, el('h1', {}, title), bar(actions));
const bytes = value => {
  if (value == null) return '—';
  const units = ['Б', 'КБ', 'МБ', 'ГБ', 'ТБ'];
  let n = Number(value), i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return (n >= 100 || i === 0 ? n.toFixed(0) : n.toFixed(1)) + ' ' + units[i];
};
const when = text => text ? new Date(text.replace(' ', 'T')).toLocaleString('ru-RU', {day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit'}) : '—';
const day = text => text ? new Date(text.replace(' ', 'T')).toLocaleDateString('ru-RU', {day: 'numeric', month: 'short', year: 'numeric'}) : 'без срока';
const unix = seconds => new Date(seconds * 1000).toLocaleString('ru-RU', {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'});
const duration = seconds => {
  const d = Math.floor(seconds / 86400), h = Math.floor(seconds % 86400 / 3600);
  return d ? d + ' дн. ' + h + ' ч' : h + ' ч ' + Math.floor(seconds % 3600 / 60) + ' мин';
};

function metric(label, value, note = '', href = '') {
  const node = el(href ? 'a' : 'div', {className: 'card metric', href: href || null}, el('span', {}, label), el('strong', {}, value),
    note ? el('small', {className: 'muted'}, note) : null);
  return node;
}

function meter(percent, label) {
  const fill = el('span', {className: percent >= 85 ? 'full' : ''});
  fill.style.width = Math.max(0, Math.min(100, percent)) + '%';
  return el('div', {className: 'meter', role: 'img', 'aria-label': label + ': ' + Math.round(percent) + '%'}, fill);
}

// Простой линейный график (SVG, без внешних библиотек). points: [[x, y], ...]
function chart(title, points, unit = '', color = 'var(--accent)') {
  const width = 640, height = 140, pad = 26;
  const clean = points.filter(p => p[1] != null);
  const box = el('figure', {className: 'chart'}, el('figcaption', {}, title));
  if (clean.length < 2) {
    box.append(muted('Данные копятся: график появится через несколько минут после подключения.'));
    return box;
  }
  const xs = clean.map(p => p[0]), ys = clean.map(p => p[1]);
  const x0 = Math.min(...xs), x1 = Math.max(...xs), y1 = Math.max(...ys, 1);
  const sx = x => pad + (x - x0) / (x1 - x0 || 1) * (width - pad * 2);
  const sy = y => height - pad - y / y1 * (height - pad * 2);
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('viewBox', `0 0 ${width} ${height}`);
  svg.setAttribute('role', 'img');
  svg.setAttribute('aria-label', title);
  const make = (tag, attrs) => { const n = document.createElementNS(SVG, tag); for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v); return n; };
  svg.append(make('line', {x1: pad, y1: height - pad, x2: width - pad, y2: height - pad, class: 'axis'}));
  const path = clean.map((p, i) => (i ? 'L' : 'M') + sx(p[0]).toFixed(1) + ' ' + sy(p[1]).toFixed(1)).join(' ');
  const area = make('path', {d: path + ` L${sx(x1).toFixed(1)} ${height - pad} L${sx(x0).toFixed(1)} ${height - pad} Z`, class: 'area'});
  const line = make('path', {d: path, class: 'line', fill: 'none', stroke: color});
  svg.append(area, line);
  const label = (x, y, text, anchor = 'start') => { const t = make('text', {x, y, 'text-anchor': anchor, class: 'tick'}); t.textContent = text; return t; };
  svg.append(label(pad, 14, 'макс. ' + num(Math.round(y1 * 10) / 10) + unit),
    label(pad, height - 8, unix(x0)), label(width - pad, height - 8, unix(x1), 'end'));
  const last = clean.at(-1);
  svg.append(make('circle', {cx: sx(last[0]), cy: sy(last[1]), r: 3.5, fill: color}));
  box.append(svg, el('p', {className: 'muted'}, 'Сейчас: ' + num(Math.round(last[1] * 10) / 10) + unit));
  return box;
}

function bars(rows, label, value, extra, none = 'Нет данных') {
  if (!rows.length) return empty(none);
  const max = Math.max(...rows.map(r => Number(r[value]) || 0), 1);
  return el('div', {className: 'bars'}, rows.map(row => {
    const fill = el('span', {});
    fill.style.width = ((Number(row[value]) || 0) / max * 100) + '%';
    return el('div', {className: 'bar-row'}, el('span', {className: 'bar-label', title: plainName(String(row[label] ?? ''))}, plainName(String(row[label] ?? '')) || '—'),
      el('span', {className: 'bar-track'}, fill), el('span', {className: 'bar-value'}, num(row[value]) + (extra ? extra(row) : '')));
  }));
}

async function connection() {
  const status = await api(base + '/status');
  if (status.db_ok) return {status, node: null};
  return {status, node: card(el('h2', {}, 'Портал Stalker не подключён'),
    el('p', {className: 'bad'}, status.error || 'Нет связи с сервером «Сталкер»'),
    muted('Подключение делается один раз: на компьютере в папке SSH запустите run-stalker-setup.bat. ' +
      'Он ставит на «Операторе» службу miptv-stalker (защищённое соединение с порталом), а на «Сталкере» — только свою папку /opt/miptv-agent и один ключ. ' +
      'Ничего существующего на портале не меняется. Откат — run-stalker-rollback.bat.'),
    bar(action('Проверить ещё раз', () => location.reload())))};
}

// ---------- Обзор ----------
async function overviewView() {
  const {node: offline} = await connection();
  if (offline) return {node: el('div', {className: 'stack'}, heading('Сталкер портал'), offline)};
  const data = await api(base + '/overview');
  const t = data.totals;
  const activity = data.activity;
  const history = data.history || [];
  const node = el('div', {className: 'stack'},
    heading('Сталкер портал', action('Обновить', () => window.dispatchEvent(new HashChangeEvent('hashchange')))),
    muted('Портал Stalker оператора (miptv.in.ua). Здесь видно и управляется то же, что в админке Stalker; сама админка Stalker продолжает работать как раньше.'),
    el('div', {className: 'metrics'},
      metric('Онлайн сейчас', num(t.online), 'смотрят ТВ: ' + num(activity[1] || 0) + ', кино: ' + num(activity[2] || 0), '#stalker/users?scope=online'),
      metric('Онлайн за 10 минут', num(t.online10), 'так считает график онлайн самого портала'),
      metric('Всего абонентов', num(t.total), 'все записи портала, включая старые'),
      metric('Действуют', num(t.valid), 'включены и срок не истёк'),
      metric('Включены', num(t.active), 'статус «вкл.» без учёта срока'),
      metric('Отключены', num(t.blocked), '', '#stalker/users?scope=blocked'),
      metric('MIP Player', num(data.mip.total), 'онлайн: ' + num(data.mip.online) + ' · MAC ' + data.mip_prefix, '#stalker/mip'),
      metric('Кинозалы (Djan Kino)', num(data.kino.total), 'онлайн: ' + num(data.kino.online), '#stalker/users?scope=kino'),
      metric('Заканчиваются за 7 дней', num(t.expiring7), 'за 30 дней: ' + num(t.expiring30), '#stalker/users?scope=expiring'),
      metric('Срок истёк', num(t.expired), '', '#stalker/users?scope=expired'),
      metric('Новые абоненты', num(t.new7), 'за сутки: ' + num(t.new1) + ' · за 30 дн.: ' + num(t.new30))),
    el('div', {className: 'metrics'},
      metric('Заходили за сутки', num(t.day)), metric('За неделю', num(t.week)), metric('За месяц', num(t.month)),
      metric('Каналов', num(data.content.channels), 'включено: ' + num(data.content.channels_on), '#stalker/channels'),
      metric('Видеоклуб', num(data.content.video), 'опубликовано: ' + num(data.content.video_on), '#stalker/vclub'),
      metric('Тарифов / пакетов', num(data.content.tariffs) + ' / ' + num(data.content.packages), '', '#stalker/tariffs')),
    card(chart('Онлайн за сутки (замер раз в минуту)', history.map(r => [r.at, r.online]))),
    el('div', {className: 'grid'},
      card(el('h2', {}, 'Что смотрят сейчас (ТВ)'), bars(data.watching, 'name', 'viewers')),
      card(el('h2', {}, 'Видеоклуб сейчас'), muted('Смотрят фильмы видеоклуба: ' + num(activity[2] || 0) + ' · архив ТВ: ' + num(activity[11] || 0) + ' · таймшифт: ' + num(activity[14] || 0)),
        bars(data.video, 'name', 'viewers', null, 'Сейчас никто не смотрит фильмы видеоклуба'))),
    el('div', {className: 'grid'},
      card(el('h2', {}, 'Абоненты по тарифам'), muted('На портале тарифные планы выключены (enable_tariff_plans = false), поэтому доступ абонентов от тарифа сейчас не зависит.'), table(['Тариф', 'Всего', 'Активны', 'Онлайн'],
        data.tariffs.map(r => [r.name, num(r.total), num(r.active), num(r.online)]))),
      card(el('h2', {}, 'Устройства (онлайн / всего)'), table(['Тип приставки', 'Онлайн', 'Всего'],
        data.devices.map(r => [r.name, num(r.online), num(r.total)])))),
    el('div', {className: 'grid'},
      card(el('h2', {}, 'Новые абоненты по дням (30 дней)'), bars(data.days.map(r => ({...r, day: day(r.day)})), 'day', 'n')),
      card(el('h2', {}, 'Страны'), table(['Страна', 'Всего', 'Онлайн'], data.countries.map(r => [r.name, num(r.total), num(r.online)])))),
    muted('Данные обновляются каждые 20 секунд. Онлайн = приставка была на связи последние 4 минуты (так же считает админка портала).'));
  return {node};
}

// ---------- Абоненты ----------
let tariffCache;
async function tariffList() {
  tariffCache = tariffCache || (await api(base + '/tariffs')).plans;
  return tariffCache;
}

function userRow(user, open) {
  const state = [
    user.online ? badge('онлайн', 'success') : null,
    user.status === 1 ? badge('заблокирован', 'alert') : null,
    user.mip ? badge('MIP Player') : null,
  ];
  const link = el('button', {type: 'button', className: 'link-button', onclick: () => open(user.id)}, user.login || '(без логина)');
  return [link, user.fname || '—', user.mac || '—', tariffName(user.tariff_plan_id), day(user.expire_billing_date), el('span', {}, state)];
}

function tariffName(id) {
  const plan = (tariffCache || []).find(p => p.id === id);
  return plan ? plan.name : (id ? 'тариф ' + id : 'без тарифа');
}

const scopes = [['', 'По поиску'], ['all', 'Все абоненты'], ['online', 'Онлайн сейчас'], ['mip', 'MIP Player'], ['kino', 'Кинозалы (Djan Kino)'],
  ['blocked', 'Заблокированные'], ['expiring', 'Срок кончается за 7 дней'], ['expired', 'Срок истёк']];

async function usersView(params, mip = false) {
  const {node: offline} = await connection();
  if (offline) return {node: el('div', {className: 'stack'}, heading(mip ? 'MIP Player' : 'Абоненты'), offline)};
  await tariffList();
  const state = {q: params.get('q') || '', scope: mip ? 'mip' : params.get('scope') || '', tariff: '', offset: 0};
  const results = el('div', {className: 'stack'});
  const search = el('input', {type: 'search', value: state.q, placeholder: 'Логин, MAC, имя, комментарий, IP', 'aria-label': 'Поиск абонента'});
  const scope = el('select', {'aria-label': 'Фильтр'}, scopes.map(([v, t]) => el('option', {value: v, selected: v === state.scope}, t)));
  const tariff = el('select', {'aria-label': 'Тариф'}, el('option', {value: ''}, 'Любой тариф'),
    tariffCache.map(p => el('option', {value: p.id}, p.name)));
  async function load() {
    state.q = search.value.trim(); state.scope = scope.value; state.tariff = tariff.value;
    const query = new URLSearchParams({q: state.q, scope: state.scope, offset: state.offset, limit: 50});
    if (state.tariff) query.set('tariff', state.tariff);
    const data = await api(base + '/users?' + query);
    if (data.total == null) { results.replaceChildren(muted(data.hint)); return; }
    results.replaceChildren(
      el('p', {className: 'muted'}, 'Найдено: ' + num(data.total)),
      data.rows.length ? table(['Логин', 'Имя', 'MAC', 'Тариф', 'Срок до', 'Состояние'], data.rows.map(u => userRow(u, openUser))) : empty('Ничего не найдено'),
      bar(state.offset > 0 ? action('← Назад', () => { state.offset -= 50; return load(); }) : null,
        state.offset + 50 < data.total ? action('Дальше →', () => { state.offset += 50; return load(); }) : null));
  }
  async function openUser(id) {
    await userDialog(id, load);
  }
  const controls = form(async () => { state.offset = 0; await load(); },
    el('div', {className: 'bar'}, search, scope, tariff, submit('Найти')));
  const node = el('div', {className: 'stack'},
    mip ? heading('Абоненты MIP Player', el('a', {className: 'button', href: '#subscribers'}, 'Создать — в «Абоненты приложения»'))
      : heading('Абоненты портала', action('Показать всех', async () => { scope.value = 'all'; search.value = ''; state.offset = 0; await load(); }),
        action('+ Новый абонент', () => createUser(load), true)),
    mip ? muted('Здесь только просмотр и правка. Абоненты MIP Player создаются в разделе «Абоненты приложения» (кнопка «Создать логин Stalker»): MAC начинается с 4D:49:50 («MIP»), в комментарии Stalker — «MIP Player · создано в панели MIP».')
      : muted('Найдите абонента по логину, MAC, имени или нажмите «Показать всех» (по 50 на странице). «Новый абонент» — для любых устройств (MAG, Aura и др.), как в админке Stalker.'),
    card(controls, results));
  if (state.q || state.scope) load().catch(error => tell(error.message, true));
  else results.append(muted('Введите логин, MAC, имя или выберите фильтр'));
  return {node, mount: () => search.focus()};
}

async function createUser(reload) {
  const [template, plans] = await Promise.all([api(base + '/users/new'), tariffList()]);
  const def = plans.find(p => p.user_default) || plans[0];
  let macInput;
  dialog('Новый абонент портала', close => [
    muted('Абонент создаётся в портале Stalker через его API — как «Добавить абонента» в админке Stalker. В комментарии добавится «создано в панели MIP». Абонентов приложения MIP Player создавайте в «Абоненты приложения».'),
    form(async data => {
      const result = await api(base + '/users', 'POST', {
        login: data.get('login'), password: data.get('password'), name: data.get('name'), tariff: Number(data.get('tariff')),
        end_date: data.get('end_date') || null, mac: data.get('mac'), phone: data.get('phone'), comment: data.get('comment'),
        account_number: data.get('account_number'), blocked: data.get('blocked') === 'on',
      });
      close();
      tell('Абонент создан в портале');
      reload?.();
      showCreated(result, data.get('password'));
    },
    field('Логин', 'login', '', {required: true, minlength: 2, maxlength: 64, pattern: '[0-9A-Za-z_.@+\\-]+', autocomplete: 'off'}),
    field('Пароль', 'password', randomPassword(), {required: true, minlength: 4, maxlength: 64, autocomplete: 'off'}),
    field('Имя (как «ФИО» в Stalker)', 'name', '', {maxlength: 64}),
    select('Тариф', 'tariff', plans.map(p => [String(p.id), p.name + (p.user_default ? ' (по умолчанию в Stalker)' : '')]), String(def?.id)),
    field('Срок действия до (пусто — без срока)', 'end_date', '', {type: 'date'}),
    macInput = field('MAC приставки (пусто — портал привяжет при первом входе)', 'mac', '', {pattern: '([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}'}),
    bar(action('MAC для MAG (00:1A:79)', async () => { macInput.querySelector('input').value = (await api(base + '/free-mac?prefix=00:1A:79')).mac; })),
    field('Лицевой счёт (пусто — как логин)', 'account_number', '', {maxlength: 64}),
    field('Телефон', 'phone', '', {maxlength: 64}),
    field('Комментарий', 'comment', '', {maxlength: 500}),
    check('Создать заблокированным', 'blocked', false),
    bar(action('Отмена', close), submit('Создать в портале'))),
  ]);
  void template;
}

function randomPassword() {
  const chars = 'abcdefghijkmnpqrstuvwxyz23456789';
  const values = crypto.getRandomValues(new Uint8Array(8));
  return Array.from(values, v => chars[v % chars.length]).join('');
}

function showCreated(user, password) {
  const ids = user.identity || {};
  const text = [`Логин: ${user.login}`, `Пароль: ${password}`, ids.mac ? `MAC: ${ids.mac}` : null, ids.serial_number ? `Серийный номер: ${ids.serial_number}` : null,
    ids.device_id ? `ID устройства: ${ids.device_id}` : null, ids.device_id2 ? `ID устройства 2: ${ids.device_id2}` : null].filter(Boolean).join('\n');
  dialog('Абонент создан', close => [
    el('pre', {className: 'copy-box'}, text),
    muted('Пароль больше нигде не показывается — сохраните его сейчас.'),
    bar(action('Скопировать', () => copy(text), true), action('Закрыть', close)),
  ]);
}

async function userDialog(id, reload) {
  const [user, plans] = await Promise.all([api(base + '/users/' + id), tariffList()]);
  const refresh = async () => { reload?.(); };
  const end = user.expire_billing_date;
  const extend = months => {
    const start = end && new Date(end.replace(' ', 'T')) > new Date() ? new Date(end.replace(' ', 'T')) : new Date();
    start.setMonth(start.getMonth() + months);
    return start.toISOString().slice(0, 10);
  };
  const change = async (body, message) => {
    await api(base + '/users/' + id, 'PUT', body);
    tell(message);
    node.close();
    await refresh();
    await userDialog(id, reload);
  };
  const node = dialog('Абонент ' + (user.login || user.mac), close => [
    el('div', {className: 'bar'}, user.online ? badge('онлайн', 'success') : badge('не в сети'),
      user.status === 1 ? badge('заблокирован', 'alert') : badge('активен', 'success'), user.mip ? badge('MIP Player') : null,
      user.own ? badge('создан нашей панелью') : null),
    table(['Поле', 'Значение'], [
      ['Логин', user.login || '—'], ['Имя', user.fname || '—'], ['MAC', user.mac || '—'], ['Лицевой счёт', user.ls || '—'],
      ['Тариф', tariffName(user.tariff_plan_id)], ['Срок до', day(end)], ['Создан', when(user.created)],
      ['Последняя активность', when(user.last_active)], ['IP', user.ip || '—'], ['Устройство', [user.stb_type, user.hw_version].filter(Boolean).join(' · ') || '—'],
      ['Версия ПО', user.version ? user.version.slice(0, 80) : '—'], ['Сейчас смотрит', user.online && user.now_playing_content ? user.now_playing_content : '—'],
      ['Телефон', user.phone || '—'], ['Комментарий', user.comment || '—'],
      ['Подписки на пакеты', user.packages.map(p => p.name).join(', ') || '—'], ['Группы', user.groups.map(g => g.name).join(', ') || '—'],
    ]),
    el('h3', {}, 'Срок действия'),
    bar(action('+1 месяц', () => change({end_date: extend(1)}, 'Продлено на месяц')),
      action('+3 месяца', () => change({end_date: extend(3)}, 'Продлено на 3 месяца')),
      action('+6 месяцев', () => change({end_date: extend(6)}, 'Продлено на 6 месяцев')),
      action('+1 год', () => change({end_date: extend(12)}, 'Продлено на год')),
      action('Без срока', () => change({clear_end: true}, 'Срок снят'))),
    form(async data => change({end_date: data.get('end')}, 'Срок изменён'),
      el('div', {className: 'bar'}, field('Своя дата', 'end', end ? end.slice(0, 10) : '', {type: 'date', required: true}), submit('Поставить дату'))),
    el('h3', {}, 'Тариф и данные'),
    form(async data => change({tariff: Number(data.get('tariff')), name: data.get('name'), phone: data.get('phone'),
      comment: data.get('comment'), password: data.get('password')}, 'Сохранено в портале'),
      select('Тариф', 'tariff', plans.map(p => [String(p.id), p.name]), String(user.tariff_plan_id)),
      field('Имя', 'name', user.fname || '', {maxlength: 64}),
      field('Телефон', 'phone', user.phone || '', {maxlength: 64}),
      el('label', {}, 'Комментарий в Stalker', el('textarea', {name: 'comment', maxlength: 2000}, user.comment || '')),
      field('Новый пароль (пусто — не менять)', 'password', '', {minlength: 4, maxlength: 64, autocomplete: 'off'}),
      bar(submit('Сохранить'))),
    el('h3', {}, 'Действия'),
    bar(user.status === 1 ? action('Разблокировать', () => change({blocked: false}, 'Разблокирован'), true)
      : action('Заблокировать', () => change({blocked: true}, 'Заблокирован')),
    action('Сообщение', () => messageDialog('user:' + id, user.login)),
    action('Отвязать устройство', async () => {
      if (!confirm('Отвязать приставку? При следующем входе привяжется новое устройство.')) return;
      await api(base + '/users/' + id + '/reset-device', 'POST'); tell('Устройство отвязано'); close(); await refresh();
    }),
    action('Удалить из портала', async () => {
      const name = user.login || user.mac;
      if (prompt('Удалить абонента из портала Stalker? Это можно откатить в «Журнал и откат». Введите логин для подтверждения:') !== name) return;
      await api(base + '/users/' + id, 'DELETE'); tell('Удалён (откат — в журнале)'); close(); await refresh();
    })),
    user.history.length ? el('div', {}, el('h3', {}, 'Что делала панель с этим абонентом'),
      table(['Когда', 'Кто', 'Что'], user.history.map(h => [unix(h.at), h.admin, h.title + (h.undone ? ' (откатано)' : '')]))) : null,
  ]);
}

// ---------- Сообщения ----------
function messageDialog(target, name) {
  dialog('Сообщение ' + name, close => [
    form(async data => {
      const result = await api(base + '/messages', 'POST', {target, text: data.get('text'), need_confirm: data.get('confirm') === 'on',
        ttl: Number(data.get('ttl') || 0) * 3600});
      close(); tell('Отправлено: ' + result.sent);
    }, el('label', {}, 'Текст', el('textarea', {name: 'text', required: true, maxlength: 1000})),
    field('Показывать, часов (0 — по умолчанию)', 'ttl', '0', {type: 'number', min: 0, max: 720}),
    check('Требовать подтверждение «ОК»', 'confirm', false),
    bar(action('Отмена', close), submit('Отправить'))),
  ]);
}

async function messagesView() {
  const {node: offline} = await connection();
  if (offline) return {node: el('div', {className: 'stack'}, heading('Сообщения'), offline)};
  const plans = await tariffList();
  const node = el('div', {className: 'stack'}, heading('Сообщения на приставки'),
    muted('Сообщение показывается на экране приставок портала Stalker (как «Отправить сообщение» в админке Stalker).'),
    card(form(async data => {
      const target = data.get('target');
      if (target === 'all' && !confirm('Отправить сообщение ВСЕМ абонентам портала?')) return;
      const result = await api(base + '/messages', 'POST', {target, text: data.get('text'), need_confirm: data.get('confirm') === 'on',
        ttl: Number(data.get('ttl') || 0) * 3600});
      tell('Отправлено: ' + result.sent);
    }, select('Кому', 'target', [['online', 'Всем, кто онлайн сейчас'], ['all', 'Всем абонентам портала'],
      ...plans.map(p => ['tariff:' + p.id, 'Тариф ' + p.name])], 'online'),
    el('label', {}, 'Текст', el('textarea', {name: 'text', required: true, maxlength: 1000})),
    field('Показывать, часов (0 — по умолчанию)', 'ttl', '0', {type: 'number', min: 0, max: 720}),
    check('Требовать подтверждение «ОК»', 'confirm', false),
    bar(submit('Отправить')))),
    muted('Одному абоненту: «Абоненты» → найти → открыть → «Сообщение».'),
    newsCard(await api(base + '/news')));
  return {node};
}

function newsCard(news) {
  const pending = el('div', {});
  const show = data => pending.replaceChildren(data.enabled
    ? muted(data.pending.length ? 'Ждут объявления: ' + data.pending.map(c => c.number + ' ' + plainName(c.name)).join(', ') : 'Новых каналов с прошлой рассылки нет.')
    : muted('Выключено.'), data.last_result ? muted('Последний раз: ' + data.last_result) : null);
  show(news);
  return card(el('h2', {}, 'Автосообщение о новых каналах'),
    muted('Раз в день в выбранный час панель проверяет, добавлены ли в портал новые включённые каналы. Если да — всем приставкам уходит сообщение (оно ждёт сутки: увидит и тот, кто включит приставку позже). Если новых нет — ничего не отправляется.'),
    form(async data => {
      const result = await api(base + '/news', 'PUT', {enabled: data.get('enabled') === 'on', hour: Number(data.get('hour')), text: data.get('text')});
      show(result); tell('Сохранено');
    }, check('Включить автосообщение', 'enabled', news.enabled),
    select('Во сколько отправлять', 'hour', Array.from({length: 24}, (_, h) => [String(h), String(h).padStart(2, '0') + ':00']), String(news.hour)),
    el('label', {}, 'Текст ({channels} — список каналов, {count} — сколько)', el('textarea', {name: 'text', required: true, minlength: 10, maxlength: 500}, news.text)),
    pending, bar(submit('Сохранить'))));
}

// ---------- Тарифы и пакеты ----------
const reloadPage = () => window.dispatchEvent(new HashChangeEvent('hashchange'));

async function tariffsView() {
  const {node: offline} = await connection();
  if (offline) return {node: el('div', {className: 'stack'}, heading('Тарифы и пакеты'), offline)};
  tariffCache = null;
  const [data, packages] = await Promise.all([api(base + '/tariffs'), api(base + '/packages')]);
  tariffCache = data.plans;
  const packageName = id => packages.find(p => p.id === id)?.name || 'пакет ' + id;
  const node = el('div', {className: 'stack'},
    heading('Тарифы и пакеты', action('+ Новый тариф', () => tariffDialog(packages)), action('+ Новый пакет каналов', () => packageEditor(null))),
    muted('Полное управление, как в админке Stalker: тариф по умолчанию, состав тарифов (пакеты) и пакетов (каналы). Каждое изменение записывается в «Журнал и откат» и откатывается кнопкой.'),
    card(el('h2', {}, 'Тарифы'), table(['Тариф', 'Внешний ID', 'Абонентов', 'Активны', 'Онлайн', 'Пакетов', ''],
      data.plans.map(p => [
        el('span', {}, p.name, ' ', p.user_default ? badge('по умолчанию в Stalker', 'success') : null, p.own ? badge('наш') : null),
        p.external_id, num(p.users), num(p.active), num(p.online), String(p.packages.length),
        bar(action('Состав', () => dialog('Тариф ' + p.name, close => [
          table(['Пакет', 'Тип'], p.packages.map(k => [packageName(k.id), k.optional ? 'по желанию' : 'обязательный'])),
          bar(action('Закрыть', close))])),
        action('Изменить', () => tariffDialog(packages, p)),
        p.user_default ? null : action('Сделать по умолчанию', async () => {
          if (!confirm('Сделать «' + p.name + '» тарифом по умолчанию в Stalker? Новые абоненты портала будут получать его.')) return;
          await api(base + '/tariffs/default/' + p.id, 'PUT'); tell('Тариф по умолчанию изменён'); reloadPage();
        }),
        p.users ? null : action('Удалить', async () => {
          if (prompt('Удалить тариф «' + p.name + '»? Откат — в журнале. Введите название тарифа:') !== p.name) return;
          await api(base + '/tariffs/' + p.id, 'DELETE'); tell('Тариф удалён'); reloadPage();
        })),
      ])), muted('Без тарифа: ' + num(data.without_plan) + ' абонентов.')),
    card(el('h2', {}, 'Пакеты'), table(['Пакет', 'Тип', 'Внешний ID', 'Каналов', ''],
      packages.map(p => [el('span', {}, p.name, ' ', p.own ? badge('наш') : null), p.type, p.external_id,
        p.all_services ? 'все' : num(p.services),
        bar(p.type === 'tv' ? action('Каналы', () => packageChannels(p)) : null,
          p.type === 'tv' ? action('Изменить состав', () => packageEditor(p)) : null,
          action('Удалить', async () => {
            if (prompt('Удалить пакет «' + p.name + '»? (нельзя, пока он входит в тариф). Введите название пакета:') !== p.name) return;
            await api(base + '/packages/' + p.id, 'DELETE'); tell('Пакет удалён'); reloadPage();
          }))]))));
  return {node};
}

async function packageChannels(p) {
  const data = await api(base + '/packages/' + p.id);
  dialog('Пакет ' + p.name, close => [
    muted('Каналов: ' + data.channels.length),
    table(['№', 'Канал', 'Включён'], data.channels.map(c => [String(c.number), c.name, c.status ? 'да' : 'нет'])),
    bar(action('Изменить состав', () => { close(); packageEditor(p); }), action('Закрыть', close))]);
}

function tariffDialog(packages, plan = null) {
  const inPlan = new Map((plan?.packages || []).map(k => [k.id, k.optional]));
  dialog(plan ? 'Тариф ' + plan.name : 'Новый тариф', close => [
    muted(plan ? 'Изменение состава тарифа сразу действует для всех его абонентов. Откат — в журнале.' : 'Тариф добавится в Stalker новой строкой.'),
    form(async data => {
      const body = {name: data.get('name'), external_id: data.get('external_id'), days: Number(data.get('days') || 0),
        packages: data.getAll('packages').map(Number), optional: data.getAll('optional').map(Number)};
      await api(base + '/tariffs' + (plan ? '/' + plan.id : ''), plan ? 'PUT' : 'POST', body);
      close(); tell(plan ? 'Тариф изменён' : 'Тариф создан'); reloadPage();
    }, field('Название', 'name', plan?.name || '', {required: true, maxlength: 64}),
    field('Внешний ID (для биллинга и API)', 'external_id', plan?.external_id || '', {required: true, maxlength: 64}),
    field('Дней до окончания (0 — не задано)', 'days', plan?.days_to_expires || '0', {type: 'number', min: 0, max: 999}),
    el('fieldset', {className: 'list-box'}, el('legend', {}, 'Пакеты в тарифе'), packages.map(p =>
      el('div', {className: 'bar'}, el('label', {}, el('input', {type: 'checkbox', name: 'packages', value: p.id,
        checked: plan ? inPlan.has(p.id) : p.type === 'video'}), p.name),
        el('label', {}, el('input', {type: 'checkbox', name: 'optional', value: p.id, checked: Boolean(inPlan.get(p.id))}), 'по желанию')))),
    bar(action('Отмена', close), submit(plan ? 'Сохранить тариф' : 'Создать тариф'))),
  ]);
}

async function packageEditor(p) {
  const chosen = new Map();
  if (p) {
    const [detail, list] = await Promise.all([api(base + '/packages/' + p.id + '/detail'), api(base + '/packages/' + p.id)]);
    for (const c of list.channels) chosen.set(c.id, c.number + ' ' + c.name);
    void detail;
  }
  const found = el('div', {className: 'chips'});
  const list = el('div', {className: 'chips'});
  const counter = el('p', {className: 'muted'});
  const render = () => {
    counter.textContent = 'В пакете каналов: ' + chosen.size;
    list.replaceChildren(...[...chosen].map(([id, name]) =>
      el('button', {type: 'button', className: 'chip', title: 'Убрать из пакета', onclick: () => { chosen.delete(id); render(); }}, name + ' ×')));
  };
  render();
  const search = el('input', {type: 'search', placeholder: 'Название или номер канала'});
  const find = async () => {
    const result = await api(base + '/channels?' + new URLSearchParams({q: search.value.trim(), limit: 60}));
    found.replaceChildren(...result.rows.filter(c => !chosen.has(c.id)).map(c => el('button', {type: 'button', className: 'chip',
      onclick: event => { chosen.set(c.id, c.number + ' ' + c.name); event.currentTarget.remove(); render(); }}, '+ ' + c.number + ' ' + c.name)));
  };
  search.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); find().catch(error => tell(error.message, true)); } });
  dialog(p ? 'Состав пакета ' + p.name : 'Новый пакет каналов', close => [
    muted(p ? 'Добавьте или уберите каналы. Изменение сразу видно абонентам тарифов с этим пакетом. Откат — в журнале.' : 'Пакет добавится в Stalker новой строкой с выбранными каналами.'),
    form(async data => {
      const body = {name: data.get('name'), external_id: data.get('external_id'), description: data.get('description'), channels: [...chosen.keys()]};
      const result = await api(base + '/packages' + (p ? '/' + p.id : ''), p ? 'PUT' : 'POST', body);
      close(); tell(p ? 'Пакет сохранён: +' + result.added + ' / −' + result.removed : 'Пакет создан'); reloadPage();
    }, field('Название', 'name', p?.name || '', {required: true, maxlength: 64}),
    field('Внешний ID', 'external_id', p?.external_id || '', {required: true, maxlength: 64}),
    field('Описание', 'description', p?.description || '', {maxlength: 2000}),
    el('div', {className: 'bar'}, search, action('Найти каналы', find)), found,
    el('h3', {}, 'В пакете'), counter, list,
    bar(action('Отмена', close), submit(p ? 'Сохранить состав' : 'Создать пакет'))),
  ]);
}

// ---------- Каналы ----------
async function channelsView(params) {
  const {node: offline} = await connection();
  if (offline) return {node: el('div', {className: 'stack'}, heading('Каналы'), offline)};
  const [genres, packages, epgInfo] = await Promise.all([api(base + '/genres'), api(base + '/packages'), api(base + '/epg').catch(() => ({sources: []}))]);
  const state = {offset: 0, picked: new Set()};
  const PAGE = 200;
  const prefixes = new Map();
  for (const s of epgInfo.sources || []) if (s.id_prefix) prefixes.set(s.id_prefix, (prefixes.get(s.id_prefix) || 0) + (s.channels || 0));
  const search = el('input', {type: 'search', value: params.get('q') || '', placeholder: 'Название, номер или ID ЭПГ', 'aria-label': 'Поиск канала'});
  const genre = el('select', {'aria-label': 'Жанр'}, el('option', {value: ''}, 'Все жанры'), genres.map(g => el('option', {value: g.id}, g.title + ' (' + g.channels + ')')));
  const pack = el('select', {'aria-label': 'Пакет'}, el('option', {value: ''}, 'Все пакеты'), packages.filter(p => p.type === 'tv').map(p => el('option', {value: p.id}, p.name)));
  const status = el('select', {'aria-label': 'Состояние'}, el('option', {value: ''}, 'Включённые и выключенные'), el('option', {value: '1'}, 'Только включённые'), el('option', {value: '0'}, 'Только выключенные'));
  const epg = el('select', {'aria-label': 'ЭПГ'}, el('option', {value: ''}, 'Любой ЭПГ'), el('option', {value: '*'}, 'Есть ID ЭПГ'), el('option', {value: '-'}, 'Нет ID ЭПГ'),
    [...prefixes.keys()].sort().map(p => el('option', {value: p}, 'ЭПГ ' + p + ' (' + prefixes.get(p) + ')')));
  if (params.get('epg')) epg.value = params.get('epg');
  const results = el('div', {className: 'stack long-list'});
  async function load() {
    const query = new URLSearchParams({q: search.value.trim(), offset: state.offset, limit: PAGE});
    if (epg.value) query.set('epg', epg.value);
    if (genre.value) query.set('genre', genre.value);
    if (pack.value) query.set('package', pack.value);
    if (status.value) query.set('status', status.value);
    const data = await api(base + '/channels?' + query);
    const bulkGenre = el('select', {'aria-label': 'Категория для переноса'}, el('option', {value: ''}, 'Перенести в категорию…'), genres.map(g => el('option', {value: g.id}, g.title)));
    const bulk = async change => {
      if (!state.picked.size) { tell('Отметьте каналы галочками', true); return; }
      if (!confirm('Изменить ' + state.picked.size + ' каналов? Перед этим снимется копия базы, откат — в журнале.')) return;
      const r = await api(base + '/channels/bulk', 'POST', {ids: [...state.picked], ...change});
      tell('Изменено каналов: ' + r.changed); state.picked.clear(); await load();
    };
    const bulkBar = bar(el('span', {className: 'muted'}, 'Отмечено: ' + state.picked.size), bulkGenre,
      action('Перенести', () => bulkGenre.value ? bulk({genre: Number(bulkGenre.value)}) : tell('Выберите категорию', true)),
      action('Включить', () => bulk({enabled: true})), action('Выключить', () => bulk({enabled: false})),
      action('Отметить все на странице', () => { data.rows.forEach(c => state.picked.add(c.id)); load(); }),
      action('Снять отметки', () => { state.picked.clear(); load(); }));
    results.replaceChildren(muted('Найдено: ' + num(data.total)), bulkBar,
      data.rows.length ? table(['', '№', 'Канал', 'Жанр', 'ЭПГ', 'Ссылок', 'Смотрят', 'Состояние'], data.rows.map(c => [
        el('input', {type: 'checkbox', checked: state.picked.has(c.id), 'aria-label': 'Отметить', onchange: e => { e.target.checked ? state.picked.add(c.id) : state.picked.delete(c.id); bulkBar.firstChild.textContent = 'Отмечено: ' + state.picked.size; }}),
        String(c.number), el('button', {type: 'button', className: 'link-button', onclick: () => channelDialog(c.id, genres, packages, load)}, plainName(c.name)),
        c.genre || '—', c.xmltv_id || '—', String(c.links), num(c.watching),
        el('span', {}, c.status ? badge('вкл', 'success') : badge('выкл', 'alert'), ' ', c.own ? badge('наш') : null, c.enable_tv_archive ? badge('архив') : null)])) : empty('Ничего не найдено'),
      bar(state.offset > 0 ? action('← Назад', () => { state.offset -= PAGE; return load(); }) : null,
        state.offset + PAGE < data.total ? action('Дальше →', () => { state.offset += PAGE; return load(); }) : null));
  }
  const node = el('div', {className: 'stack'},
    heading('Каналы портала', action('+ Добавить канал', () => channelForm(null, genres, packages, load), true)),
    muted('Полное управление каналами Stalker: поток (ссылки), вкл/выкл, архив, жанр, номер, ЭПГ, пакеты. Каждое изменение — в «Журнал и откат».'),
    card(form(async () => { state.offset = 0; await load(); }, el('div', {className: 'bar'}, search, genre, pack, epg, status, submit('Показать'))), results));
  load().catch(error => tell(error.message, true));
  return {node};
}

const plainName = name => (name || '').replace(/<[^>]+>/g, '');

async function channelDialog(id, genres, packages, reload) {
  const c = await api(base + '/channels/' + id);
  dialog('Канал ' + plainName(c.name), close => [
    table(['Поле', 'Значение'], [['Номер', String(c.number)], ['Жанр', genres.find(g => g.id === c.tv_genre_id)?.title || '—'],
      ['ID ЭПГ (xmltv_id)', c.xmltv_id || '—'], ['Логотип', c.logo || '—'], ['Включён', c.status ? 'да' : 'нет'],
      ['HD', c.hd ? 'да' : 'нет'], ['Архив', c.enable_tv_archive ? 'да, ' + (c.tv_archive_duration || '?') + ' ч' : 'нет'],
      ['Пакеты', c.packages.map(p => p.name).join(', ') || '—'], ['Изменён', when(c.modified)]]),
    el('h3', {}, 'Ссылки'), table(['Приоритет', 'Адрес', 'Включена'], c.links.map(l => [String(l.priority), el('code', {}, l.url), l.status ? 'да' : 'нет'])),
    bar(action('Изменить', () => { close(); channelForm(c, genres, packages, reload); }, true),
      action(c.status ? 'Выключить' : 'Включить', async () => {
        await api(base + '/channels/' + id, 'PUT', channelBody(c, {enabled: !c.status})); tell(c.status ? 'Канал выключен' : 'Канал включён'); close(); reload?.();
      }),
      action('Удалить', async () => {
        if (prompt('Удалить канал из портала? Откат — в журнале. Введите номер канала (' + c.number + '):') !== String(c.number)) return;
        await api(base + '/channels/' + id, 'DELETE'); tell('Канал удалён'); close(); reload?.();
      }), action('Закрыть', close)),
  ]);
}

function channelBody(c, change = {}) {
  return {name: c.name, number: c.number, url: c.cmd || c.links[0]?.url || '', genre: c.tv_genre_id || 0, xmltv_id: c.xmltv_id || '',
    logo: c.logo || '', enabled: Boolean(c.status), hd: Boolean(c.hd), censored: Boolean(c.censored), archive: Boolean(c.enable_tv_archive),
    archive_hours: c.tv_archive_duration || null, descr: c.descr || '', packages: c.packages.map(p => p.id),
    links: c.links.map(l => ({id: l.id, url: l.url, status: Boolean(l.status), priority: l.priority})), ...change};
}

function channelForm(c, genres, packages, reload) {
  const tv = packages.filter(p => p.type === 'tv');
  const inPackages = new Set((c?.packages || []).map(p => p.id));
  const links = el('div', {className: 'stack'});
  const addLink = (link = {}) => {
    const row = el('div', {className: 'bar link-row'},
      el('input', {name: 'link_url', value: link.url || '', placeholder: 'ffrt2 http://… или http://…', 'aria-label': 'Адрес потока', size: 50}),
      el('label', {}, el('input', {type: 'checkbox', name: 'link_on', checked: link.status ?? true}), 'вкл'),
      el('input', {type: 'hidden', name: 'link_id', value: link.id || ''}),
      action('Убрать', () => row.remove()));
    links.append(row);
  };
  (c?.links?.length ? c.links : [{}]).forEach(addLink);
  dialog(c ? 'Изменить канал ' + plainName(c.name) : 'Новый канал в портал', close => [
    muted('Канал видят абоненты тех тарифов, в чьи пакеты он входит. Первая включённая ссылка — основной поток.'),
    form(async data => {
      const urls = data.getAll('link_url'), ids = data.getAll('link_id');
      const ons = [...links.querySelectorAll('input[name=link_on]')].map(box => box.checked);
      const linkList = urls.map((url, index) => ({id: ids[index] ? Number(ids[index]) : null, url: url.trim(), status: ons[index], priority: index}))
        .filter(link => link.url);
      if (!linkList.length) throw new Error('Укажите хотя бы одну ссылку потока');
      const body = {name: data.get('name'), number: Number(data.get('number')), url: (linkList.find(l => l.status) || linkList[0]).url,
        genre: Number(data.get('genre') || 0), xmltv_id: data.get('xmltv_id'), logo: data.get('logo'), enabled: data.get('enabled') === 'on',
        hd: data.get('hd') === 'on', censored: data.get('censored') === 'on', archive: data.get('archive') === 'on',
        archive_hours: Number(data.get('archive_hours') || 0) || null, descr: data.get('descr'), packages: data.getAll('packages').map(Number),
        links: c ? linkList : null};
      await api(base + '/channels' + (c ? '/' + c.id : ''), c ? 'PUT' : 'POST', body);
      close(); tell(c ? 'Канал изменён' : 'Канал добавлен в портал'); reload?.();
    }, field('Название', 'name', c?.name || '', {required: true, maxlength: 128}),
    field('Номер', 'number', c?.number || '', {type: 'number', required: true, min: 1, max: 99999}),
    el('fieldset', {className: 'list-box'}, el('legend', {}, 'Поток (ссылки по приоритету)'), links, bar(action('+ Ещё ссылка', () => addLink()))),
    select('Жанр', 'genre', [['0', '—'], ...genres.map(g => [String(g.id), g.title])], String(c?.tv_genre_id || 0)),
    field('ID ЭПГ (xmltv_id)', 'xmltv_id', c?.xmltv_id || '', {maxlength: 128}),
    field('Логотип (имя файла в Stalker)', 'logo', c?.logo || '', {maxlength: 128}),
    el('div', {className: 'bar'}, check('Включён', 'enabled', c ? c.status : true), check('HD', 'hd', c?.hd), check('18+', 'censored', c?.censored),
      check('Архив', 'archive', c?.enable_tv_archive)),
    field('Глубина архива, часов', 'archive_hours', c?.tv_archive_duration || '', {type: 'number', min: 0, max: 1440}),
    el('label', {}, 'Описание', el('textarea', {name: 'descr', maxlength: 2000}, c?.descr || '')),
    el('fieldset', {className: 'list-box'}, el('legend', {}, 'В каких пакетах'),
      tv.map(p => el('label', {}, el('input', {type: 'checkbox', name: 'packages', value: p.id, checked: inPackages.has(p.id)}), p.name))),
    bar(action('Отмена', close), submit(c ? 'Сохранить' : 'Добавить канал'))),
  ]);
}

// ---------- ЭПГ портала ----------
async function epgBody() {
  const data = await api(base + '/epg');
  const now = Date.now();
  const age = text => text ? (now - new Date(text.replace(' ', 'T')).getTime()) / 3600000 : Infinity;
  const fresh = data.sources.filter(s => !s.disabled && age(s.updated) < 48).length;
  // тяжёлая сверка с таблицей программ грузится позже, страница её не ждёт
  let covered = metric('С программой на сутки', '…');
  let lacking = metric('Включены, но без программы', '…');
  const showList = el('button', {type: 'button', className: 'blue', disabled: true, onclick: () => openMissing()}, 'Каналы без программы — открыть списком');
  let missing = [];
  api(base + '/epg/missing').then(m => {
    missing = m.missing;
    covered.replaceWith(covered = metric('С программой на сутки', num(m.covered_now)));
    lacking.replaceWith(lacking = metric('Включены, но без программы', num(missing.length)));
    showList.disabled = !missing.length;
    showList.textContent = missing.length ? `Каналы без программы (${missing.length}) — открыть в отдельном окне` : 'Каналов без программы нет';
  }).catch(() => { showList.textContent = 'Сверка с программой недоступна'; });
  function openMissing() {
    const esc = t => String(t ?? '').replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c]));
    const rows = missing.map(c => `<tr><td>${esc(c.number)}</td><td>${esc(plainName(c.name))}</td><td>${esc(c.xmltv_id)}</td></tr>`).join('');
    const w = window.open('', '_blank');
    if (!w) { tell('Браузер заблокировал окно — разрешите всплывающие окна для панели', true); return; }
    w.document.write(`<!doctype html><meta charset=utf-8><title>Каналы без программы</title><style>body{font:13px system-ui;background:#0f172a;color:#e2e8f0;margin:1rem}
table{border-collapse:collapse;width:100%}td,th{padding:.25rem .6rem;border-bottom:1px solid #334155;text-align:left}th{color:#94a3b8}</style>
<h3>Включённые каналы без программы на сутки вперёд (${missing.length})</h3><table><tr><th>№</th><th>Канал</th><th>ID ЭПГ</th></tr>${rows}</table>`);
    w.document.close();
  }
  return [
    muted('Источники телепрограммы, которые собирает сам Stalker (таблица epg_setting), и какие каналы остались без программы. Только просмотр; данные обновляются раз в 10 минут. На Stalker ничего не меняется.'),
    el('div', {className: 'metrics'},
      metric('Источников', num(data.sources.length), 'обновлялись за 2 дня: ' + num(fresh)),
      metric('Каналов с ID ЭПГ', num(data.coverage.with_id), 'из ' + num(data.coverage.total)),
      covered, lacking, showList),
    card(el('div', {className: 'bar spread'}, el('h2', {}, 'Источники'), el('a', {href: '#stalker/epgsite', className: 'button primary'}, 'Сайт ЭПГ портала →')), table(['Адрес', 'Префикс', 'Каналов', 'Обновлён', 'Состояние'], data.sources.map(s => [
      el('code', {}, s.uri), s.id_prefix || '—', num(s.channels), when(s.updated),
      s.disabled ? badge('выключен') : age(s.updated) > 48 ? badge('давно не обновлялся · ' + Math.round(age(s.updated) / 24) + ' дн', 'alert') : age(s.updated) > 24 ? badge('пора обновить') : badge('свежий · ' + Math.max(1, Math.round(age(s.updated))) + ' ч', 'success')]))),
  ];
}

async function epgView() {
  const {node: offline} = await connection();
  if (offline) return {node: el('div', {className: 'stack'}, heading('ЭПГ портала'), offline)};
  return {node: el('div', {className: 'stack'}, heading('ЭПГ портала'), ...await epgBody())};
}

// Тот же блок для раздела «EPG → EPG для Сталкер портала»
export async function stalkerEpgBlock() {
  const {node: offline} = await connection();
  return el('div', {className: 'stack'}, offline || await epgBody());
}

// ---------- Популярное ----------
async function popularView(params) {
  const {node: offline} = await connection();
  if (offline) return {node: el('div', {className: 'stack'}, heading('Популярное и география'), offline)};
  const days = Number(params.get('days') || 30);
  const data = await api(base + '/popular?days=' + days);
  const pick = el('select', {'aria-label': 'Период', onchange: event => { location.hash = '#stalker/popular?days=' + event.target.value; }},
    [[1, 'Сутки'], [7, 'Неделя'], [30, 'Месяц'], [90, '3 месяца']].map(([v, t]) => el('option', {value: v, selected: v === days}, t)));
  const hours = Array.from({length: 24}, (_, h) => ({name: String(h).padStart(2, '0') + ':00', n: (data.hours.find(r => r.h === h) || {}).n || 0}));
  const node = el('div', {className: 'stack'}, heading('Популярное и география', pick),
    muted('По журналу запусков каналов самого Stalker (played_itv). Считается не чаще раза в 10 минут — портал не нагружается.'),
    card(chart('Онлайн по данным портала (замер Stalker раз в 5 минут)', data.online)),
    el('div', {className: 'grid'},
      card(el('h2', {}, 'Самые популярные каналы'), table(['№', 'Канал', 'Запусков', 'Зрителей'],
        data.channels.map(c => [String(c.number || '—'), plainName(c.name) || 'канал ' + c.id, num(c.starts), num(c.viewers)]))),
      card(el('h2', {}, 'Видеоклуб: что запускали'), data.video.length ? table(['Фильм', 'Год', 'Запусков'],
        data.video.map(v => [v.name, v.year || '—', num(v.starts)])) : empty('Нет данных'))),
    el('div', {className: 'grid'},
      card(el('h2', {}, 'Запуски каналов по дням'), bars(data.daily.map(r => ({...r, day: day(r.day)})), 'day', 'n', r => ' · ' + num(r.viewers) + ' зрит.')),
      card(el('h2', {}, 'Во сколько смотрят (неделя)'), bars(hours, 'name', 'n'))),
    el('div', {className: 'grid'},
      card(el('h2', {}, 'Страны'), table(['Страна', 'Абонентов', 'Онлайн'], data.countries.map(r => [(r.name ? r.name + ' ' : '') + '(' + r.code + ')', num(r.total), num(r.online)]))),
      card(el('h2', {}, 'Города'), data.cities.length ? table(['Город', 'Страна', 'Абонентов', 'Онлайн'], data.cities.map(r => [r.city, r.country || '—', num(r.total), num(r.online)]))
        : empty('Портал знает город не у всех абонентов'),
        muted('Город и страну определяет сам Stalker. Для остальных абонентов город неизвестен.'))),
    card(el('h2', {}, 'Язык интерфейса приставок'), bars(data.locale, 'name', 'n')));
  return {node};
}

// ---------- Кинозалы ShowTime ----------
async function kinoView(params) {
  const {node: offline} = await connection();
  if (offline) return {node: el('div', {className: 'stack'}, heading('Наши кинозалы'), offline)};
  const days = Number(params.get('days') || 30);
  const data = await api(base + '/kino-stats?days=' + days);
  const pick = el('select', {'aria-label': 'Период', onchange: event => { location.hash = '#stalker/kino?days=' + event.target.value; }},
    [[1, 'Сутки'], [7, 'Неделя'], [30, 'Месяц'], [90, '3 месяца']].map(([v, t]) => el('option', {value: v, selected: v === days}, t)));
  const hours = Array.from({length: 24}, (_, h) => ({name: String(h).padStart(2, '0') + ':00', n: (data.hours.find(r => r.h === h) || {}).n || 0}));
  const total = data.channels.reduce((s, c) => s + c.starts, 0);
  const watching = data.channels.reduce((s, c) => s + (c.watching || 0), 0);
  const node = el('div', {className: 'stack'}, heading('Наши кинозалы ShowTime', pick),
    muted('Каналы «ShowTime» (наши ТВ-кинозалы) в портале Stalker: сколько раз их включали, сколько разных зрителей, кто смотрит сейчас.'),
    el('div', {className: 'metrics'}, metric('Смотрят сейчас', num(watching)), metric('Запусков за период', num(total)),
      metric('Кинозалов в портале', num(data.channels.length))),
    card(el('h2', {}, 'По кинозалам'), table(['№', 'Кинозал', 'Сейчас', 'Запусков', 'Зрителей', 'За неделю', 'Последний запуск'],
      data.channels.map(c => [String(c.number), plainName(c.name), num(c.watching), num(c.starts), num(c.viewers), num(c.week), when(c.last)]))),
    el('div', {className: 'grid'},
      card(el('h2', {}, 'По дням'), bars(data.daily.map(r => ({...r, day: day(r.day)})), 'day', 'n', r => ' · ' + num(r.viewers) + ' зрит.')),
      card(el('h2', {}, 'Во сколько смотрят'), bars(hours, 'name', 'n'))));
  return {node};
}

// ---------- Видеоклуб ----------
async function vclubView() {
  const {node: offline} = await connection();
  if (offline) return {node: el('div', {className: 'stack'}, heading('Видеоклуб'), offline)};
  const data = await api(base + '/vclub');
  const results = el('div', {});
  const search = el('input', {type: 'search', placeholder: 'Название фильма или сериала', 'aria-label': 'Поиск в видеоклубе'});
  const node = el('div', {className: 'stack'}, heading('Видеоклуб портала'),
    muted('Пока только просмотр. Добавление фильмов и сериалов в видеоклуб Stalker из панели будет следующим шагом (решим отдельно).'),
    card(form(async () => {
      const rows = await api(base + '/vclub/search?' + new URLSearchParams({q: search.value.trim()}));
      results.replaceChildren(rows.length ? table(['ID', 'Название', 'Оригинал', 'Год', 'Просмотров', 'IMDb', 'Опубликован'], rows.map(v =>
        [String(v.id), v.name, v.o_name || '—', v.year || '—', num(v.count), v.rating_imdb || '—', v.accessed ? 'да' : 'нет'])) : empty('Ничего не найдено'));
    }, el('div', {className: 'bar'}, search, submit('Найти'))), results),
    el('div', {className: 'grid'},
      card(el('h2', {}, 'Категории'), table(['Категория', 'Записей', 'Опубликовано', 'Последнее добавление'],
        data.categories.map(c => [c.name, num(c.films), num(c.published), when(c.last_added)]))),
      card(el('h2', {}, 'Популярное'), table(['Название', 'Год', 'Просмотров'], data.top.map(v => [v.name, v.year || '—', num(v.count)])))),
    card(el('h2', {}, 'Последние добавленные'), table(['ID', 'Название', 'Год', 'Тип', 'Добавлено'],
      data.latest.map(v => [String(v.id), v.name, v.year || '—', v.is_series ? 'сериал' : 'фильм', when(v.added)]))),
    card(el('h2', {}, 'Хранилища'), table(['Имя', 'Адрес', 'Включено', 'Макс. онлайн'],
      data.storages.map(s => [s.storage_name, s.storage_ip, s.status ? 'да' : 'нет', num(s.max_online)]))));
  return {node};
}

// ---------- Сервер «Сталкер» ----------
async function serverView() {
  const data = await api(base + '/server');
  const s = data.stats;
  if (!s) return {node: el('div', {className: 'stack'}, heading('Сервер «Сталкер»'), card(el('p', {className: 'bad'}, 'Статистика ещё не пришла.'),
    muted('Её собирает служба miptv-stalker на «Операторе» раз в минуту. Если она не подключена — запустите run-stalker-setup.bat.')))};
  const mem = s.mem || {};
  const memUsed = mem.total ? (1 - mem.available / mem.total) * 100 : 0;
  const swapUsed = mem.swap_total ? (1 - mem.swap_free / mem.swap_total) * 100 : 0;
  const levels = {bad: 'bad', warn: 'bad', info: 'muted', good: 'good'};
  const history = data.history || [];
  const net = Object.entries(s.net || {}).map(([name, v]) => [name, bytes(v.rx) + '/с', bytes(v.tx) + '/с']);
  const node = el('div', {className: 'stack'},
    heading('Сервер «Сталкер»', action('Обновить', () => window.dispatchEvent(new HashChangeEvent('hashchange')))),
    muted('Только просмотр. Панель ничего не перезапускает и не меняет на сервере портала. Данные собирает свой скрипт /opt/miptv-agent раз в минуту (последний замер: ' + unix(s.at) + ').'),
    card(el('h2', {}, 'Рекомендации'), el('ul', {className: 'stack'}, data.advice.map(a => el('li', {className: levels[a.level] || ''}, a.text)))),
    el('div', {className: 'metrics'},
      metric('Процессор', s.cpu + '%', s.cores + ' ядер'), metric('Нагрузка (1/5/15 мин)', s.load.map(v => v.toFixed(2)).join(' / ')),
      metric('Память занята', Math.round(memUsed) + '%', 'свободно ' + bytes(mem.available) + ' из ' + bytes(mem.total)),
      metric('Кэш', bytes(mem.cached), 'буферы ' + bytes(mem.buffers)),
      metric('Подкачка (swap)', Math.round(swapUsed) + '%', bytes(mem.swap_total - mem.swap_free) + ' из ' + bytes(mem.swap_total)),
      metric('Соединений', num(s.connections.total), 'к сайту портала: ' + num(s.connections.http)),
      metric('Работает без перезагрузки', duration(s.uptime)), metric('Портал Stalker', s.portal_version || '—', s.os)),
    card(el('h2', {}, 'Память'), meter(memUsed, 'Память занята'), muted('Занято ' + Math.round(memUsed) + '% · кэш ' + bytes(mem.cached))),
    card(el('h2', {}, 'Диски'), (s.disks || []).map(d => el('div', {className: 'stack'},
      el('strong', {}, d.mount), meter(d.used / d.size * 100, 'Диск ' + d.mount),
      muted('Занято ' + bytes(d.used) + ' из ' + bytes(d.size) + ', свободно ' + bytes(d.free))))),
    el('div', {className: 'grid'},
      card(chart('Процессор за сутки, %', history.map(r => [r.at, r.cpu]), '%')),
      card(chart('Память за сутки, %', history.map(r => [r.at, r.mem_used]), '%'))),
    el('div', {className: 'grid'},
      card(chart('Нагрузка (load) за сутки', history.map(r => [r.at, r.load1]))),
      card(chart('Входящий трафик, байт/с', history.map(r => [r.at, r.rx])))),
    el('div', {className: 'grid'},
      card(el('h2', {}, 'Службы'), table(['Служба', 'Состояние'], Object.entries(s.services).map(([name, state]) =>
        [name, state === 'active' ? badge('работает', 'success') : badge(state, 'alert')]))),
      card(el('h2', {}, 'Сеть сейчас'), table(['Интерфейс', 'Приём', 'Отдача'], net))),
    el('div', {className: 'grid'},
      card(el('h2', {}, 'Кто грузит процессор'), table(['Процесс', 'ЦП %', 'Память %', 'Память'], s.top.map(p => [p.name, String(p.cpu), String(p.mem), bytes(p.rss)]))),
      card(el('h2', {}, 'Журналы и база'), table(['Что', 'Размер'], [
        ['Журнал посещений apache (сегодня)', bytes(s.logs.apache_access)], ['Ошибки apache', bytes(s.logs.apache_error)],
        ['Журнал nginx', bytes(s.logs.nginx_access)], ['Ошибки nginx', bytes(s.logs.nginx_error)],
        ['Вся папка журналов /var/log', bytes(s.var_log)], ['База MySQL на диске', bytes(s.mysql_dir)]]))),
    card(el('h2', {}, 'Самые большие таблицы базы портала'), table(['Таблица', 'Строк', 'Размер, МБ', 'Тип'],
      data.tables.map(t => [t.name, num(t.rows), String(t.mb), t.engine]))),
    card(el('h2', {}, 'Последние записи в журналах ошибок'),
      el('h3', {}, 'nginx'), s.errors.nginx.length ? el('pre', {className: 'log-box'}, s.errors.nginx.join('\n')) : muted('Пусто'),
      el('h3', {}, 'apache'), s.errors.apache.length ? el('pre', {className: 'log-box'}, s.errors.apache.join('\n')) : muted('Пусто'),
      el('h3', {}, 'Что это значит'),
      [...data.explain.nginx.map(e => ({...e, src: 'nginx'})), ...data.explain.apache.map(e => ({...e, src: 'apache'}))].length
        ? el('ul', {className: 'stack'}, [...data.explain.nginx.map(e => ({...e, src: 'nginx'})), ...data.explain.apache.map(e => ({...e, src: 'apache'}))]
          .map(e => el('li', {}, el('strong', {}, e.src + ' × ' + e.count + ': '), e.hint)))
        : muted('Свежих ошибок нет.')));
  return {node};
}

// ---------- Журнал и откат ----------
const actionNames = {create: 'создано', update: 'изменено', delete: 'удалено', message: 'сообщение', undo: 'откат', settings: 'настройка'};
async function journalView() {
  const rows = await api(base + '/ops');
  const node = el('div', {className: 'stack'}, heading('Журнал и откат'),
    muted('Всё, что панель делала в портале Stalker, с копией «как было». «Откатить» возвращает как было (созданное — удаляет, изменённое — возвращает прежние значения, удалённое — восстанавливает). Сообщения вернуть нельзя.'),
    card(rows.length ? table(['Когда', 'Кто', 'Действие', 'Что', ''], rows.map(r => [unix(r.at), r.admin, actionNames[r.action] || r.action,
      r.title, r.undone ? badge('откатано') : ['undo', 'message', 'settings'].includes(r.action) ? '' : action('Откатить', async () => {
        if (!confirm('Откатить: «' + r.title + '»?')) return;
        await api(base + '/ops/' + r.id + '/undo', 'POST'); tell('Откатано'); window.dispatchEvent(new HashChangeEvent('hashchange'));
      })])) : empty('Панель ещё ничего не меняла в портале')),
    await backupsBlock().catch(() => card(muted('Резервные копии недоступны: нет связи с Stalker'))));
  return {node};
}

export async function stalkerView(page) {
  const [path, query] = (location.hash.slice(1).split('?'));
  const params = new URLSearchParams(query || '');
  const sub = page.split('/')[1] || '';
  if (sub === 'users') return usersView(params);
  if (sub === 'mip') return usersView(params, true);
  if (sub === 'tariffs') return tariffsView();
  if (sub === 'channels') return channelsView(params);
  if (sub === 'messages') return messagesView();
  if (sub === 'vclub') return vclubView();
  if (sub === 'epg') return epgView();
  if (sub === 'epgsite') return epgSiteView();
  if (sub === 'genres') return genresView();
  if (sub === 'popular') return popularView(params);
  if (sub === 'kino') return kinoView(params);
  if (sub === 'server') return serverView();
  if (sub === 'journal') return journalView();
  void path;
  return overviewView();
}
