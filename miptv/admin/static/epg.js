// Раздел «EPG»: наши каналы (плейлист панели), mlist EPG (общий гид mlist.bid), IPTVX (подписка и Free), EPG портала.
import {action, api, bar, card, copy, el, field, select, table, tell} from './common.js';
import {kitView} from './kit.js';
import {calendarView} from './calendar.js';
import {epgSettingsView} from './epgsettings.js';
import {stalkerEpgBlock} from './stalker.js';
import {playerListView} from './epgplayer.js';

const num = value => value == null ? '—' : Number(value).toLocaleString('ru-RU');
const muted = text => el('p', {className: 'muted'}, text);
const heading = (title, ...actions) => el('div', {className: 'bar spread'}, el('h1', {}, title), bar(...actions));
const bytes = value => {
  if (value == null) return '—';
  const units = ['Б', 'КБ', 'МБ', 'ГБ'];
  let n = Number(value), i = 0;
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return (n >= 100 || i === 0 ? n.toFixed(0) : n.toFixed(1)) + ' ' + units[i];
};
const FULL = {day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit', second: '2-digit'};
const stamp = value => value ? new Date(typeof value === 'number' ? value * 1000 : value).toLocaleString('ru-RU', FULL) : '—';
const ago = seconds => {
  if (seconds == null) return '';
  const s = Math.max(0, Math.round(Date.now() / 1000 - seconds));
  if (s < 90) return 'только что';
  if (s < 5400) return Math.round(s / 60) + ' мин назад';
  if (s < 172800) return Math.round(s / 3600) + ' ч назад';
  return Math.round(s / 86400) + ' дн. назад';
};
// 20261130123800 (UTC, как в XMLTV) → местное время браузера
const xmlTime = text => {
  const m = /^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})$/.exec(text || '');
  return m ? stamp(Date.UTC(+m[1], +m[2] - 1, +m[3], +m[4], +m[5], +m[6]) / 1000) : '—';
};
const ok = text => el('span', {className: 'ok'}, text);
const bad = text => el('span', {className: 'bad'}, text);
const urlCell = url => el('div', {className: 'bar'}, el('code', {}, url), action('Копировать', () => copy(url)));
const line = (label, value) => [el('strong', {}, label), value];
const statusLine = (state, text) => { const box = el('div', {className: 'epg-status'}, text); box.dataset.state = state; return box; };

// ---------- наши телеканалы: плейлист панели ----------
async function ownView() {
  const data = await api('/extepg/own');
  const info = data.info;
  const rebuild = action('Пересобрать сейчас', async () => {
    await api('/epg/rebuild', 'POST');
    tell('EPG пересобран');
    location.reload();
  }, true);
  const refresh = action('Обновить данные', () => { location.reload(); });
  const state = info.error ? statusLine('late', '✗ Ошибка последней пересборки: ' + info.error)
    : info.all_at ? statusLine('done', '✓ EPG обновлён ' + stamp(info.all_at) + ' (' + ago(info.all_at) + ')')
      : statusLine('wait', 'EPG ещё не собран');
  const st = data.stats;
  const rows = [
    line('Общий файл записан', stamp(info.all_at)),
    line('Последняя пересборка начата', stamp(info.built_at)),
    line('Последняя пересборка закончена', stamp(data.last_done)),
    line('Ждёт пересборки', data.pending ? 'да, запланирована' : 'нет'),
    line('Следующая плановая (воскресенье)', stamp(data.weekly_at)),
    line('Каналов в общем файле', num(st.channels)),
    line('Передач в файле', num(st.programmes)),
    line('Период передач (ваше время)', st.first ? xmlTime(st.first) + ' — ' + xmlTime(st.last) : '—'),
    line('Размер xml / gz', bytes(st.size) + ' / ' + bytes(st.size_gz)),
    line('Часовой пояс расписания', data.timezone),
  ];
  const node = el('div', {className: 'stack'}, heading('EPG наших телеканалов', refresh, rebuild),
    muted('Это EPG плейлиста панели (кинозалы): плеер и Stalker берут его по адресу ниже. Здесь видно, когда он собран и из чего состоит.'),
    state,
    card(el('h2', {}, 'Адреса для плеера'), table(['Файл', 'Адрес'], [
      ['Общий EPG (gz, он указан в плейлисте)', urlCell(data.urls.gz)], ['Общий EPG (xml)', urlCell(data.urls.xml)]])),
    card(el('h2', {}, 'Данные'), table(['Показатель', 'Значение'], rows)),
    card(el('h2', {}, 'Когда EPG пересобирается'), el('ul', {}, data.rules.map(text => el('li', {}, text)))),
    card(el('h2', {}, 'По каналам (' + data.channels.length + ')'), table(['Канал', 'ID в EPG', 'В эфире', 'Файл канала обновлён', 'Адрес'],
      data.channels.map(c => [c.name, el('code', {}, c.epg_id), c.running ? ok('да') : 'нет', c.updated ? stamp(c.updated) : '—',
        el('a', {href: c.url, target: '_blank', rel: 'noopener'}, 'epg/' + c.id + '.xml')]))));
  return {node};
}

// ---------- mlist EPG: общий гид mlist.bid (guide-….xml.gz) ----------
async function mlistView() {
  const data = await api('/extepg/mlist');
  const copy = data.copy;
  const hours = data.modified ? (Date.now() / 1000 - data.modified) / 3600 : null;
  const state = !data.ok ? statusLine('late', '✗ Файл не отвечает: ' + data.error)
    : hours != null && hours > 12 ? statusLine('late', '⚠ Гид не пересобирался ' + ago(data.modified) + ' (скрипт на сервере собирает его в 07, 10, 15, 18 и 22 часа по Киеву).')
      : data.modified ? statusLine('done', '✓ Гид собран ' + stamp(data.modified) + ' (' + ago(data.modified) + ')')
        : statusLine('wait', 'Сервер не сообщает, когда файл собран');
  const covCard = card(el('h2', {}, 'Свежесть программы'), el('p', {className: 'muted'}, 'Считаю по файлу…'));
  api('/extepg/mlist/coverage').then(c => covCard.replaceChildren(el('h2', {}, 'Свежесть программы'),
    !c.ok ? el('p', {className: 'muted'}, c.error) : table(['Показатель', 'Значение'], [
      line('Каналов в гиде', num(c.channels)),
      line('Без единой передачи', c.without_programme ? bad(num(c.without_programme)) : ok('0')),
      line('Программа уже закончилась', c.ended ? bad(num(c.ended)) : ok('0')),
      line('Закончится в ближайшие сутки', num(c.next_day)),
      line('Раньше всех кончается', c.earliest_end ? stamp(c.earliest_end) : '—'),
      line('Типичный канал — до', c.median_end ? stamp(c.median_end) : '—'),
      line('Дальше всех — до', c.latest_end ? stamp(c.latest_end) : '—'),
    ]))).catch(e => covCard.replaceChildren(el('p', {className: 'muted'}, 'Свежесть: ' + e.message)));
  const compCard = card(el('h2', {}, 'Из чего собран гид'), el('p', {className: 'muted'}, 'Считаю по ID каналов…'));
  api('/extepg/mlist/composition').then(c => compCard.replaceChildren(el('h2', {}, 'Из чего собран гид'),
    !c.ok ? el('p', {className: 'muted'}, c.error) : el('div', {},
      muted(`В гиде ${num(c.total)} каналов; из наборов и источников панели совпало ${num(c.explained)}. Гид собирает скрипт refresh-epg.py на сервере «Оператор»: EPG Lite панели + замены по каналам из источников (общий EPG панели, vantagetv.eu, при необходимости файл на Stalker).`),
      table(['Набор / источник', 'Каналов в нём', 'Из них в гиде', 'Доля'], c.sources.map(r => [r.name, num(r.channels), num(r.in_mlist), r.share + '%']))))).catch(e => compCard.replaceChildren(el('p', {className: 'muted'}, 'Состав: ' + e.message)));
  const fetchNow = action('Забрать копию сейчас', async () => { tell('Скачиваю гид…'); await api('/extepg/mlist/fetch', 'POST'); location.reload(); }, true);
  const node = el('div', {className: 'stack mlist-page'}, heading('mlist EPG', fetchNow),
    muted('Основной EPG плейлиста обычных каналов (не кинозалов): общий гид mlist.bid. Адрес в плейлисте — url-tvg; имя файла guide-….xml.gz меняется, панель берёт актуальное из active.json. Раз в час панель берёт копию в EPG-центр — там видно каждый канал и до когда у него программа.'),
    state,
    el('div', {className: 'bar'},
      el('a', {className: 'button blue', href: '/epgx/view/mlist/', target: '_blank', rel: 'noopener'}, 'Сайт: каналы mlist EPG'),
      el('a', {className: 'button', href: '/epgx/view/', target: '_blank', rel: 'noopener'}, 'EPG-центр')),
    card(el('h2', {}, 'Гид на сервере'), table(['Показатель', 'Значение'], [
      line('Адрес', urlCell(data.url)),
      line('Собран', data.modified ? stamp(data.modified) + ' · ' + ago(data.modified) : '—'),
      line('Размер', bytes(data.size)),
      line('ETag', data.etag || '—'),
      line('Проверено панелью', stamp(data.checked_at)),
    ])),
    covCard,
    compCard,
    card(el('h2', {}, 'Копия на панели (для EPG-центра)'), !copy ? el('p', {className: 'muted'}, 'Копии ещё нет — нажмите «Забрать копию сейчас».') : table(['Показатель', 'Значение'], [
      line('Скачана', stamp(copy.at) + ' · ' + ago(copy.at)),
      line('Результат', copy.ok ? ok('✓ файл целый') : bad('✗ ' + copy.error)),
      line('Каналов / передач', copy.channels != null ? num(copy.channels) + ' / ' + num(copy.programmes) : '—'),
      line('Размер', bytes(copy.size)),
    ])));
  return {node};
}

// ---------- IPTVX и IPTVX Free ----------
async function iptvxView(kind = 'iptvx') {
  const one = kind === 'epgone';
  let data = await api('/extepg/state');
  let epgx = await api('/epgx/state');
  const holder = el('div', {className: 'stack'});
  let timer = null;

  const run = (group, name) => action(name ? 'Обновить файл' : group === 'all' ? 'Обновить всё (подписка и Free)' : group === 'epgone' ? 'Обновить все файлы EPG.one' : 'Обновить только подписку', async () => {
    data = await api('/extepg/refresh', 'POST', {group, ...(name ? {name} : {})});
    tell('Скачиваю в фоне, по одному файлу — эфир не нагружается');
    paint();
  }, !name);

  function keyBox() {
    const keyInput = field('Новый ключ', 'key', '', {autocomplete: 'off', maxlength: 64, placeholder: 'ключ из личного кабинета epgx.net'});
    const host = select('Основной сервер', 'host', data.hosts.map(h => [h, h]), data.host);
    const fallback = select('Запасной сервер (если основной не отвечает)', 'fallback', [...data.hosts.map(h => [h, h]), ['none', 'нет']], data.fallback);
    return card(el('h2', {}, 'Ключ и серверы'),
      data.key_set ? el('p', {}, ok('✓ Ключ задан: ' + data.key_hint)) : el('p', {}, bad('✗ Ключ не задан — введите его ниже')),
      muted('Ключ работает только с одного IP — поэтому качает один наш сервер, а оператор подключает в Stalker и плейлисты адреса панели из таблицы ниже.'),
      el('details', {open: !data.key_set}, el('summary', {}, 'Заменить ключ'),
        el('div', {className: 'stack'}, keyInput, bar(action('Сохранить ключ и скачать', async () => {
          const value = keyInput.querySelector('input').value.trim();
          if (!value) throw new Error('Введите ключ');
          data = await api('/extepg/settings', 'PUT', {key: value});
          keyInput.querySelector('input').value = '';
          data = await api('/extepg/refresh', 'POST', {group: 'iptvx'});
          tell('Ключ сохранён, файлы скачиваются');
          paint();
        }, true)))),
      el('div', {className: 'grid'}, host, fallback),
      bar(action('Сохранить серверы', async () => {
        data = await api('/extepg/settings', 'PUT', {host: host.querySelector('select').value, fallback: fallback.querySelector('select').value});
        tell('Серверы сохранены');
        paint();
      })));
  }

  function runBox() {
    const last = data.last_run;
    const state = data.running ? statusLine('wait', '⏳ Идёт обновление: ' + (data.progress || 'запуск…'))
      : !last ? statusLine('wait', 'Обновление ещё не запускалось')
        : last.ok ? statusLine('done', '✓ Последнее обновление: ' + stamp(last.at) + ' (' + ago(last.at) + ')' + (last.scheduled ? ' · по расписанию' : ' · вручную'))
          : statusLine('late', '✗ Последнее обновление с ошибками: ' + stamp(last.at) + (last.error ? ' — ' + last.error : ' — смотрите строки с ✗ ниже'));
    return card(el('h2', {}, 'Расписание'), state,
      el('p', {}, 'Панель скачивает файлы ' + data.schedule + '. Следующее обновление: ' + stamp(data.next_at) + '.'),
      muted('Качает по одному файлу, с паузой и низким приоритетом — трансляция каналов не страдает. Если файл битый или обрезан, прежний остаётся на месте.'),
      bar(...(one ? [run('epgone')] : [run('all'), run('iptvx')])));
  }

  function viaBox() {
    const choices = [['operator', 'Оператор (сама панель, как сейчас)'], ['astra', 'Астра (Украина)'], ['flyus', 'Флюс (Украина)']];
    const sel = el('select', {'aria-label': 'Сервер для скачивания'}, ...choices.map(([v, t]) => el('option', {value: v, selected: data.via === v}, t)),
      el('option', {value: 'stalker', disabled: true}, 'Сталкер — недоступно (портал только для чтения)'));
    sel.value = data.via || 'operator';
    return card(el('h2', {}, 'С какого сервера скачивать'),
      muted('Файлы EPG можно качать не самой панелью, а через другой сервер: он скачивает и передаёт файл панели. Тогда панель не занята загрузкой. '
        + 'Если выбранный сервер не ответил, панель скачает напрямую и напишет об этом в строке файла. Ссылки с вашим ключом IPTVX на чужие серверы не отправляются — подписка всегда качается прямо с панели.'),
      bar(sel, action('Сохранить', async () => {
        try { data = await api('/extepg/via', 'PUT', {via: sel.value}); tell('Сохранено: ' + sel.selectedOptions[0].textContent); } catch (error) { tell(error.message, true); }
        paint();
      }, true)),
      muted('Скорость скачивания ограничивается общим лимитом (панель → Сервер → Скорость канала EPG). Сейчас выбрано: ' + (choices.find(c => c[0] === data.via)?.[1] || choices[0][1]) + '.'));
  }

  function scheduleBox() {
    const c = data.epgone;
    if (!c) return null;
    const hours = new Set(c.hours), days = new Set(c.days);
    const save = async patch => { data = await api('/extepg/schedule', 'PUT', {group: 'epgone', ...patch}); paint(); };
    const chip = (label, set, value, title) => {
      const box = el('input', {type: 'checkbox', checked: set.has(value), 'aria-label': title,
        onchange: e => { e.target.checked ? set.add(value) : set.delete(value); }});
      return el('label', {className: 'sched-chip'}, box, label);
    };
    const names = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];
    return card(el('h2', {}, 'Управление EPG.one'),
      el('p', {}, c.auto ? ok('✓ Автообновление включено · следующее: ' + stamp(c.next_at)) : bad('⏸ Автообновление на паузе (вручную кнопками можно)')),
      el('p', {}, c.serve ? ok('✓ Файлы раздаются по адресам панели') : bad('✗ Раздача выключена: адреса /epgone/… отвечают «не найдено»')),
      bar(action(c.auto ? '⏸ Поставить на паузу' : '▶ Включить автообновление', () => save({auto: !c.auto})),
        action(c.serve ? 'Выключить раздачу' : 'Включить раздачу', () => save({serve: !c.serve}))),
      el('h3', {}, 'Дни недели'), el('div', {className: 'bar'}, names.map((n, i) => chip(n, days, i + 1, n))),
      el('h3', {}, 'Время обновления (часы, ' + data.timezone + ')'),
      el('div', {className: 'bar'}, Array.from({length: 24}, (_, h) => chip(String(h).padStart(2, '0') + ':00', hours, h, 'Час ' + h))),
      muted('Отметьте дни и до 6 часов. Скачивается в начале выбранного часа.'),
      bar(action('Сохранить расписание', () => save({days: [...days], hours: [...hours]}), true)));
  }

  function filesBox(group) {
    const block = data.groups[group];
    const rows = block.files.map(f => [
      el('div', {className: 'stack'}, el('strong', {}, f.name), el('div', {className: 'muted'}, f.text), run(group, f.name)),
      urlCell(f.url),
      f.error ? el('div', {}, bad('✗ ' + f.error), f.at ? el('div', {className: 'muted'}, 'прежний файл от ' + stamp(f.at)) : null)
        : f.at ? el('div', {}, ok('✓ ' + stamp(f.at)), el('div', {className: 'muted'}, ago(f.at) + (f.host ? ' · ' + f.host : '') + (f.via ? ' · через ' + f.via : '') + (f.fallback ? ' · запасной сервер' : '')),
          f.note ? el('div', {className: 'muted'}, f.note) : null) : 'ещё не скачивался',
      f.modified ? stamp(f.modified) : '—',
      bytes(f.size) + (f.programmes ? ' · ' + num(f.channels) + ' кан. · ' + num(f.programmes) + ' передач' : '')]);
    return card(el('h2', {}, 'Файлы: ' + block.title),
      table(['Файл', 'Адрес на нашей панели', 'Скачан панелью', 'У источника обновлён', 'Размер'], rows));
  }

  function statusBox() {
    if (!data.status || typeof data.status !== 'object') return null;
    const flat = Object.entries(data.status).filter(([, v]) => v === null || typeof v !== 'object').map(([k, v]) => line(k, String(v ?? '—')));
    return flat.length ? card(el('h2', {}, 'Статус подписки (status.json от IPTVX)'), table(['Поле', 'Значение'], flat)) : null;
  }

  const siteOut = el('div', {className: 'stack'});
  const siteBox = () => card(el('h2', {}, 'Сверка с бесплатным сайтом epg.iptvx.one'),
    muted('Сайт показывает дату последнего обновления бесплатного EPG (московское время). Мы качаем два раза в день, поэтому небольшое отставание — нормально.'),
    bar(action('Проверить актуальную дату', async () => {
      const r = await api('/extepg/site');
      siteOut.replaceChildren(r.ok ? table(['Показатель', 'Значение'], [
        line('На сайте обновлено', stamp(r.site_at) + ' · ' + ago(r.site_at)),
        line('У нас скачано', r.ours_at ? stamp(r.ours_at) + ' · ' + ago(r.ours_at) : 'ещё не скачивали'),
        line('Итог', r.fresh === undefined ? '—' : r.fresh ? ok('✓ у нас не старее сайта') : bad('⚠ на сайте новее — нажмите «Обновить» у Free')),
      ]) : bad('✗ ' + r.error));
    }, true)), siteOut);

  // ---------- разбивка по первой цифре/букве ID: у каждой группы свой XML и XML.GZ ----------
  const wanted = id => one ? id.startsWith('epgone') : id.startsWith('iptvx') || id.startsWith('free');
  function viewCard() {
    const rows = epgx.sources.filter(r => wanted(r.id));
    const off = rows.filter(r => !r.enabled || !r.abc?.meta);
    const prefixes = one ? ['epgone'] : ['iptvx', 'free'];
    return card(el('h2', {}, 'Сайт просмотра'),
      muted('Откройте сайт — там списки каналов, программа и файлы XML/GZ по цифрам и буквам. Ссылки на сайт публичные, ключ не нужен. Общий «EPG-центр» объединяет все разделы: IPTVX, Free, EPG.one, EPG KIT.'),
      bar(el('a', {href: '/epgx/view/#' + (one ? 'epgone' : 'iptvx'), target: '_blank', rel: 'noopener', className: 'button primary'}, 'Открыть сайт просмотра'),
        el('a', {href: '/epgx/view/', target: '_blank', rel: 'noopener', className: 'button'}, 'Общий EPG-центр'),
        off.length ? action('Включить всё и разбить (' + off.length + ')', async () => {
          const prefix = prefixes.join(',');
          await api('/epgx/sources/bulk', 'POST', {enabled: true, prefix});
          let started = false;
          try { epgx = await api('/epgx/run', 'POST', {prefix}); started = true; } catch { /* нет скачанных файлов или уже идёт */ }
          tell(started ? 'Нарезаю и разбиваю в фоне с низким приоритетом. Через несколько минут сайт заработает' : 'Сначала скачайте файлы (кнопка «Обновить…» выше): нарезать пока нечего', !started);
          paint();
        }, true) : null),
      off.length ? el('p', {className: 'warn'}, 'Не подключено к сайту: ' + off.map(r => r.name).join(', ') + '. Пока источник не нарезан, ссылки на него не работают.') : ok('✓ Все источники подключены к сайту'));
  }

  function abcBox() {
    const rows = epgx.sources.filter(r => wanted(r.id) && r.abc);
    const busy = epgx.running && epgx.progress_info && epgx.progress_info.name.includes('по буквам');
    const parts = rows.map(r => {
      const a = r.abc, m = a.meta;
      return el('details', {className: 'abc-source', open: !!m && r.enabled},
        el('summary', {}, el('strong', {}, r.name), ' · ', !r.enabled ? 'выключен в «EPG для плеера»' : m ? ok('собрано ' + stamp(m.updated) + ' · групп ' + a.groups.length + ' · каналов ' + num(m.channels)) : 'ещё не собрано'),
        el('div', {className: 'stack'},
          a.error ? el('p', {}, bad('✗ ' + a.error)) : null,
          bar(action(r.enabled ? 'Разбить сейчас' : 'Включить и разбить', async () => {
            if (!r.enabled) await api('/epgx/source', 'PUT', {id: r.id, enabled: true});
            epgx = await api('/epgx/run', 'POST', {id: r.id});
            tell('Разбиваю в фоне с низким приоритетом: сначала нарезка, затем файлы по буквам');
            paint();
          }, !m),
          ...(r.enabled && m ? [el('a', {href: a.view, target: '_blank', rel: 'noopener', className: 'button'}, 'Открыть сайт просмотра'),
            el('a', {href: a.all_gz, target: '_blank', rel: 'noopener', className: 'button'}, 'Весь XML.GZ'),
            el('a', {href: a.all_xml, target: '_blank', rel: 'noopener', className: 'button'}, 'Весь XML')] : [])),
          m ? el('div', {className: 'abc-grid'}, a.groups.map(g => el('div', {className: 'abc-chip'},
            el('strong', {}, g.key === 'other' ? 'др.' : g.key.toUpperCase()), el('small', {className: 'muted'}, num(g.channels) + ' кан. · ' + bytes(g.size_gz)),
            el('span', {}, el('a', {href: g.xml, target: '_blank', rel: 'noopener'}, 'XML'), ' · ', el('a', {href: g.gz, target: '_blank', rel: 'noopener'}, 'GZ'))))) : null));
    });
    return card(el('h2', {}, 'Разбивка по первой цифре/букве ID канала'),
      muted('Каждый список режется на группы: 0–9, a–z и «др.» (ID не с латиницы). У каждой группы свой файл XML и XML.GZ — можно подключить в Stalker или плеер только нужную часть. Сайт просмотра показывает те же группы с кнопками. Файлы пересобираются сами после каждого нового файла источника (источник должен быть включён в разделе «EPG для плеера»).'),
      busy ? statusLine('wait', '⏳ ' + epgx.progress_info.name + ' — ' + epgx.progress_info.percent.toFixed(0) + '%') : null,
      ...(parts.length ? parts : [muted('Нет источников.')]));
  }

  function paint() {
    holder.replaceChildren(...(one ? [viewCard(), runBox(), scheduleBox(), viaBox(), filesBox('epgone'), abcBox()] : [viewCard(), keyBox(), runBox(), viaBox(), filesBox('iptvx'), statusBox(), filesBox('free'), siteBox(), abcBox()]).filter(Boolean));
    clearInterval(timer);
    if (data.running || epgx.running) {
      timer = setInterval(async () => {
        try { data = await api('/extepg/state'); epgx = await api('/epgx/state'); } catch { return; }
        if (!data.running && !epgx.running) clearInterval(timer);
        paint();
      }, 2500);
    }
  }
  paint();
  return {node: el('div', {className: 'stack'}, heading(one ? 'EPG.one' : 'IPTVX и IPTVX Free'),
    muted(one ? 'EPG.one — бесплатные XMLTV-файлы (ключ не нужен). Панель сама скачивает их два раза в день, раздаёт со своего адреса и режет по цифрам и буквам, как IPTVX. Для просмотра каналов включите нужные источники в разделе «EPG для плеера» или кнопкой «Включить и разбить» ниже.' : 'Внешние EPG, которые панель забирает у IPTVX и раздаёт со своего адреса. Ключ в Stalker и плеерах не нужен — используйте адреса панели.'), holder),
  dispose: () => clearInterval(timer)};
}

// ---------- EPG для плеера: нарезка на маленькие файлы ----------
async function epgxView() {
  let data = await api('/epgx/state');
  let files = {};
  async function loadFiles() {
    const [all, ml, pl] = await Promise.all([api('/stalker/epgall').catch(() => null), api('/extepg/mlist').catch(() => null), api('/epgx/player').catch(() => null)]);
    files = {all, ml, pl};
  }
  await loadFiles();
  const holder = el('div', {className: 'stack'});
  let timer = null;
  const toggle = row => action(row.enabled ? '⏻' : '○', async () => {
    data = await api('/epgx/source', 'PUT', {id: row.id, enabled: !row.enabled});
    paint();
  }, false, row.enabled ? 'Выключить источник' : 'Включить источник');
  const cut = row => action('✂', async () => {
    data = await api('/epgx/run', 'POST', {id: row.id});
    tell('Нарезаю в фоне с низким приоритетом');
    paint();
    watch();
  }, false, row.meta ? 'Нарезать сейчас (заново)' : 'Нарезать');
  const bulk = (enabled) => action(enabled ? 'Включить все' : 'Выключить все', async () => {
    data = await api('/epgx/sources/bulk', 'POST', {enabled});
    tell(enabled ? 'Включены все источники, у которых есть исходный файл: нарезка начнётся сама' : 'Все источники выключены');
    paint();
    if (data.running || enabled) watch();
  });
  const clock = t => new Date(t * 1000).toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit'});
  function statusBox() {
    const pi = data.progress_info;
    if (data.running) {
      const pct = pi ? pi.percent : 0;
      const eta = pi && pi.eta_at ? ' · закончит примерно в ' + clock(pi.eta_at) : ' · время окончания появится через минуту';
      return el('div', {className: 'stack'},
        statusLine('wait', '⏳ Режется: ' + (pi ? pi.name : data.progress) + ' — ' + pct.toFixed(0) + '%' + eta),
        el('progress', {value: pct, max: 100}),
        pi && pi.phase ? muted(pi.phase) : null);
    }
    const on = data.sources.filter(r => r.enabled).length;
    const waiting = data.sources.filter(r => r.enabled && !r.meta).length;
    return statusLine(on ? 'done' : 'late',
      on ? `Сейчас ничего не режется: все ${on} включённых источников актуальны` + (waiting ? ` (ещё не нарезано: ${waiting})` : '') + '. Сама начнёт, когда обновится исходный файл (IPTVX — в 9:00 и 18:00 по панели, ближайшая проверка около ' + clock(data.next_slot) + ').'
        : 'Ни один источник не включён — нарезать нечего. Нажмите «Включить все» или включите нужные.');
  }
  const kitCount = data.sources.filter(r => r.id.startsWith('kit-')).length;
  const hub = path => el('a', {className: 'button blue', href: path, target: '_blank', rel: 'noopener'}, 'Открыть в EPG-центре');
  const metaOf = id => (data.sources.find(r => r.id === id) || {}).meta;
  const st = v => v ? new Date(v * 1000).toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}) + ' · ' + ago(v) : '—';
  const meta = (label, value) => el('div', {className: 'fmeta'}, el('span', {}, label), el('b', {}, st(value)));
  const refresh = (text, path, title) => action(text, async () => {
    await api(path, 'POST');
    tell(title);
    await new Promise(r => setTimeout(r, 1500));
    await loadFiles();
    data = await api('/epgx/state');
    paint();
    if (data.running || (files.pl && files.pl.running)) watch();
  }, false, title);
  const copyBtn = url => el('button', {type: 'button', className: 'ibtn', title: 'Копировать адрес', onclick: () => copy(url).catch(e => tell(e.message, true))}, '⧉');
  const addr = (label, url) => el('div', {className: 'faddr'}, el('span', {className: 'flabel'}, label), el('code', {title: url}, url), copyBtn(url));
  const frow = (info, hubPath, addrs, acts) => el('div', {className: 'frow'}, el('div', {className: 'fmain'}, info),
    el('div', {className: 'fside'}, addrs, hubPath ? el('a', {className: 'fopen', href: hubPath, target: '_blank', rel: 'noopener'}, 'Открыть в EPG-центре →') : null),
    el('div', {className: 'facts'}, acts));
  function filesGrid() {
    const {all, ml, pl} = files;
    const cut = metaOf('stalker-all'), mcut = metaOf('mlist');
    const stats = pl && pl.stats;
    const rows = [];
    rows.push(frow([el('h3', {}, 'EPG Player — единый список каналов'),
        pl && pl.exists ? [meta('Список собран', pl.updated), meta('Общий файл программы собран', pl.xml_at)] : el('div', {className: 'fmeta'}, 'ещё не собран'),
        pl && pl.running ? el('div', {className: 'fmeta'}, '⏳ ' + (pl.phase || 'собираю')) : null,
        pl && pl.error ? el('div', {}, bad(pl.error)) : null,
        stats ? el('div', {className: 'fnote'}, `Каналов ${num(stats.total)}: из IPTVX ${num(stats.iptvx)} (с программой Stalker ${num(stats.stalker_linked)}), только в Stalker ${num(stats.only_stalker)}, кинозалов ${num(stats.cinemas)}, правок ${num(stats.edited || 0)}.`) : null,
        stats && stats.doubts ? el('div', {className: 'fnote warn'}, `⚠ Сомнительных совпадений: ${num(stats.doubts)} — `, el('a', {href: '#epg/playerlist'}, 'проверить')) : null,
        el('div', {className: 'fnote'}, 'Основа — IPTVX лайт (ID, названия, значки); названия Stalker дописываются, программа берётся из Stalker. mlist EPG не участвует.')],
      '/epgx/view/all/', [addr('список', location.origin + '/epgx/all/channels.json'), addr('XML.GZ', location.origin + '/epgx/file/player.xml.gz'), addr('нарезка', location.origin + '/epgx/player/channels.json')],
      [refresh('Собрать', '/epgx/player/rebuild', 'Собираю EPG Player в фоне'), el('a', {className: 'button', href: '#epg/playerlist'}, 'Каналы и сомнения')]));
    rows.push(frow([el('h3', {}, 'EPG сталкер портала отдельно'),
        all && all.error ? el('div', {}, bad(all.error)) : null,
        meta('Собран из базы Stalker', all && all.built_at), meta('Нарезан для EPG-центра', cut && cut.updated),
        all && all.window ? el('div', {className: 'fnote'}, 'Окно: ' + all.window + (all.programmes ? ' · ' + num(all.programmes) + ' передач' : '')) : null],
      '/epgx/view/stalker-all/', [addr('XML.GZ', location.origin + '/epgx/file/stalker-all.xml.gz')],
      [refresh('Собрать', '/stalker/epgall/rebuild', 'Собираю EPG Stalker в фоне, это занимает несколько минут')]));
    const copyInfo = ml && ml.copy;
    rows.push(frow([el('h3', {}, 'mlist EPG'), meta('Гид собран оператором', ml && ml.modified), meta('Копия на панели', copyInfo && copyInfo.at), meta('Нарезан для EPG-центра', mcut && mcut.updated),
        copyInfo && copyInfo.error ? el('div', {}, bad(copyInfo.error)) : null,
        el('div', {className: 'fnote'}, 'В EPG Player не участвует: там те же каналы, что и в IPTVX лайт.')],
      '/epgx/view/mlist/', [addr('XML.GZ', location.origin + '/epgx/file/mlist.xml.gz')],
      [refresh('Обновить', '/extepg/mlist/fetch', 'Скачиваю свежий гид оператора')]));
    rows.push(frow([el('h3', {}, 'Наборы EPG KIT (' + kitCount + ')'), el('div', {className: 'fnote'}, 'Уже нарезаны; время сборки каждого набора — в EPG-центре и в разделе EPG KIT.')], '/kit/view/', [], []));
    rows.push(frow([el('h3', {}, 'Все источники EPG-центра'), meta('Последняя нарезка', Math.max(0, ...data.sources.map(r => (r.meta && r.meta.updated) || 0)) || null)],
      '/epgx/view/', [addr('index', data.urls.index)], []));
    return el('div', {className: 'ftable'}, rows);
  }
  const schedCell = r => {
    const cur = r.sched || {mode: 'auto', times: []};
    const times = el('input', {className: 'stime', value: cur.times.join(', '), placeholder: '09:00, 18:00', size: 14, title: 'Время нарезки по времени панели, через запятую'});
    const mode = el('select', {className: 'smode', title: 'Когда нарезать этот источник'}, [['auto', 'Авто (после обновления файла)'], ['times', 'В указанное время'], ['manual', 'Только вручную']]
      .map(([v, t]) => el('option', {value: v, selected: cur.mode === v}, t)));
    const save = async () => {
      times.hidden = mode.value !== 'times';
      try {
        data = await api('/epgx/schedule', 'PUT', {id: r.id, mode: mode.value, times: times.value.split(/[\s,;]+/).filter(Boolean)});
        tell('Расписание «' + r.id + '» сохранено');
        paint();
      } catch (e) { tell(e.message, true); }
    };
    times.hidden = cur.mode !== 'times';
    mode.addEventListener('change', () => { times.hidden = mode.value !== 'times'; if (mode.value !== 'times') save(); else times.focus(); });
    times.addEventListener('change', save);
    return el('div', {className: 'ssched'}, mode, times);
  };
  const NEEDED = ['iptvx', 'stalker-all', 'player', 'own'];
  const onlyNeeded = () => action('Оставить только нужные', async () => {
    if (!confirm('Включить: IPTVX лайт, Stalker, EPG Player, наши каналы.\nВыключить: остальные источники (их можно снова включить кнопкой ⏻).\nСделать?')) return;
    for (const r of data.sources.filter(x => !x.id.startsWith('kit-'))) {
      const want = NEEDED.includes(r.id);
      if (want !== r.enabled && (want ? r.source_exists : true)) data = await api('/epgx/source', 'PUT', {id: r.id, enabled: want});
    }
    tell('Оставлены только нужные источники');
    paint();
  }, false, 'Включить IPTVX лайт, Stalker, EPG Player и наши; остальное выключить');
  let pageNo = 0;
  const PER_PAGE = 12;
  function paint() {
    // наборы EPG KIT уже нарезаны отдельно (EPG-центр → «Все наборы EPG KIT»): здесь их не дублируем
    const list = data.sources.filter(r => !r.id.startsWith('kit-'));
    const pages = Math.max(1, Math.ceil(list.length / PER_PAGE));
    pageNo = Math.min(pageNo, pages - 1);
    const rows = list.slice(pageNo * PER_PAGE, (pageNo + 1) * PER_PAGE).map(r => {
      const m = r.meta;
      const mine = data.running && data.progress_info && data.progress_info.id === r.id;
      return [el('div', {}, el('strong', {}, r.name), el('div', {className: 'muted'}, el('code', {}, r.id)), r.error ? el('div', {}, bad(r.error)) : null),
        mine ? el('span', {}, 'режется ' + data.progress_info.percent.toFixed(0) + '%') : r.enabled ? ok('включён') : 'выключен',
        r.source_exists ? stamp(r.source_at) + ' · ' + bytes(r.source_size) : bad('файла нет'),
        m ? stamp(m.updated) + ' · ' + num(m.channels) + ' кан. · ' + num(m.programmes) + ' перед.' : '—',
        schedCell(r),
        el('div', {className: 'icons'}, toggle(r), r.source_exists ? cut(r) : '',
          r.urls ? el('a', {href: r.urls.view, target: '_blank', rel: 'noopener', className: 'button', title: 'Смотреть каналы источника в EPG-центре'}, '👁') : '')];
    });
    holder.replaceChildren(
      bar(bulk(true), bulk(false), onlyNeeded()),
      statusBox(),
      card(el('h2', {}, 'Адреса для плеера'), table(['Что', 'Адрес'], [
        ['Список источников (index.json)', urlCell(data.urls.index)], ['Сайт просмотра', urlCell(data.urls.view)],
        ['Канал источника', el('code', {}, '<панель>/epgx/<источник>/channels.json'), ],
        ['Программа канала', el('code', {}, '<панель>/epgx/<источник>/epg/<id канала>.json')]])),
      card(el('h2', {}, 'Готовые файлы и EPG-центр'), filesGrid()),
      card(el('h2', {}, `Источники (${list.length})`),
        kitCount ? muted(`Наборов EPG KIT: ${kitCount} — они уже нарезаны и лежат в EPG-центре (/kit/view/), включать их здесь не нужно.`) : null,
        el('div', {className: 'epgx-table'}, table(['Источник', 'Статус', 'Исходный файл', 'Нарезка', 'Расписание нарезки', ''], rows)),
        pages > 1 ? el('div', {className: 'pager'},
          ...Array.from({length: pages}, (_, i) => el('button', {type: 'button', className: i === pageNo ? 'on' : '', onclick: () => { pageNo = i; paint(); }}, String(i + 1)))) : null),
      card(el('h2', {}, 'Когда нарезается'), el('ul', {}, data.rules.map(t => el('li', {}, t)))));
  }
  function watch() {
    clearInterval(timer);
    timer = setInterval(async () => {
      try { data = await api('/epgx/state'); await loadFiles(); } catch { return; }
      if (!data.running && !(files.pl && files.pl.running)) clearInterval(timer);
      paint();
    }, 3000);
  }
  paint();
  if (data.running || (files.pl && files.pl.running)) watch();
  return {node: el('div', {className: 'stack'}, heading('EPG Player'),
    muted('EPG Player: единый список каналов для плеера (IPTVX лайт + Stalker + кинозалы) и нарезка источников на маленькие файлы — плеер скачивает только нужный канал, а не весь XMLTV. У каждого источника своё расписание нарезки.'), holder),
  dispose: () => clearInterval(timer)};
}

async function stalkerView() {
  return {node: el('div', {className: 'stack'}, heading('EPG для Сталкер портала'), await stalkerEpgBlock())};
}

export function epgView(page) {
  const sub = page.split('/')[1] || '';
  if (sub === 'mlist') return mlistView();
  if (sub === 'iptvx') return iptvxView();
  if (sub === 'epgone') return iptvxView('epgone');
  if (sub === 'settings') return epgSettingsView();
  if (sub === 'calendar') return calendarView();
  if (sub === 'kit') return kitView(page);
  if (sub === 'epgx') return epgxView();
  if (sub === 'playerlist') return playerListView();
  if (sub === 'stalker') return stalkerView();
  return ownView();
}
