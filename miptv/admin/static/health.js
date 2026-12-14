// Разделы «Битые фильмы» и «Связь и нагрузка».
import {action, api, bar, card, el, select, table, tell} from './common.js';

const FULL = {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'};
const stamp = value => value ? new Date(value * 1000).toLocaleString('ru-RU', FULL) : '—';
const hourName = value => new Date(value * 1000).toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}).replace(',', '');
const heading = (title, ...actions) => el('div', {className: 'bar spread'}, el('h1', {}, title), bar(...actions));
const num = (value, digits = 1) => value == null ? '—' : Number(value).toFixed(digits);

// ---------- Битые фильмы ----------
export async function brokenView() {
  const data = await api('/broken');
  const films = data.films;
  const active = films.filter(f => f.status !== 'cleared');
  const rows = films.map(f => {
    const cleared = f.status === 'cleared';
    const why = el('div', {className: 'stack'},
      el('strong', {className: cleared ? 'muted' : 'bad'}, f.reason),
      f.minute != null ? el('span', {className: 'muted'}, 'место сбоя: ' + f.minute + '-я минута' + (f.duration_min ? ' из ' + f.duration_min : '')) : '',
      f.advice ? el('span', {className: 'cal-tip'}, '💡 Что делать: ' + f.advice) : '',
      f.gone ? el('span', {className: 'muted'}, 'фильм уже убран из каталога «Сталкера»') : '',
      el('details', {}, el('summary', {}, 'Последние сбои (' + f.last.length + ')'),
        el('ul', {}, f.last.map(i => el('li', {}, stamp(i.at) + ' · ' + i.channel + ' · ' + i.kind_title
          + (i.minute != null ? ' · ' + i.minute + ' мин' : '') + (i.code != null ? ' · код ' + i.code : '')
          + (i.detail ? ' · ' + i.detail.slice(0, 160) : ''))))));
    const status = f.status === 'manual' ? el('span', {className: 'badge alert'}, 'помечен вручную')
      : cleared ? el('span', {className: 'badge'}, 'возвращён в эфир') : el('span', {className: 'badge alert'}, 'в красном списке');
    const back = action(cleared ? 'Снова не показывать' : 'Вернуть в эфир', async () => {
      await api('/broken/' + f.film_id + (cleared ? '/mark' : '/clear'), 'POST');
      tell(cleared ? 'Фильм снова исключён из эфира' : 'Фильм возвращён в эфир — если опять упадёт, попадёт в список снова');
      location.reload();
    });
    const row = [el('span', {className: cleared ? 'muted' : 'bad'}, f.title), status, why, String(f.incidents),
      stamp(f.last_at), back];
    return row;
  });
  return {node: el('div', {className: 'stack'},
    heading('Журнал', action('Пересмотреть список', async () => { const r = await api('/broken/recheck', 'POST'); tell('Возвращено в эфир: ' + r.freed); location.reload(); }), action('Обновить', () => location.reload())),
    auditTabs('audit/broken'),
    el('p', {className: 'muted'}, 'Сюда фильм попадает сам, когда он повторно падает на одном и том же месте, не принимается в эфир, '
      + 'зависает и пропускается или не открывается. Сбои в последние минуты фильма (серия закончилась и переключилась) фильм виноватым не делают — это нормальный конец. Разовые сбои тоже: нужны сбои в разных показах. Такие фильмы не ставятся в новые расписания и убираются из очереди: канал больше не '
      + 'теряет по 6 минут на заведомо битый файл, а программа (EPG) не уезжает от эфира. «Вернуть в эфир» — если файл починили или '
      + 'заменили; когда он снова упадёт, фильм вернётся в список. Список — по неделе сбоев; весь журнал сбоев хранится 180 дней.'),
    card(el('p', {}, 'В красном списке сейчас: ', el('strong', {className: active.length ? 'bad' : 'ok'}, String(active.length))),
      rows.length ? table(['Фильм', 'Статус', 'Причина', 'Сбоев', 'Последний сбой', ''], rows)
        : el('p', {className: 'empty'}, 'Битых фильмов нет — ни один не падал повторно с момента включения этого раздела.')))};
}

// ---------- Связь и нагрузка ----------
export async function healthView() {
  const days = Number(localStorage.getItem('miptv-health-days') || 3);
  const data = await api('/health?days=' + days);
  const pick = el('select', {});
  for (const d of [1, 3, 7, 14, 30]) pick.append(el('option', {value: String(d), selected: d === days}, d === 1 ? 'сутки' : d + ' дн.'));
  pick.addEventListener('change', () => { localStorage.setItem('miptv-health-days', pick.value); location.reload(); });
  const hours = data.hours.filter(h => h.incidents > 0 || (h.link_lost || 0) > 0 || h.stale_max > 0);
  const detail = el('div', {});
  const rows = hours.map(h => {
    const hot = h.incidents >= 3;
    const open = action('Сбои', async () => {
      const info = await api('/health/hour?at=' + h.hour);
      detail.replaceChildren(card(el('h2', {}, 'Сбои за час ' + hourName(h.hour)), info.incidents.length
        ? el('ul', {}, info.incidents.map(i => el('li', {}, new Date(i.at * 1000).toLocaleTimeString('ru-RU') + ' · ' + i.channel
          + ' · ' + i.kind_title + (i.title ? ' · «' + i.title + '»' : '') + (i.minute != null ? ' · ' + i.minute + ' мин' : '')
          + (i.code != null ? ' · код ' + i.code : '')))) : el('p', {className: 'empty'}, 'В этот час сбоев не записано')));
      detail.scrollIntoView({block: 'nearest'});
    });
    return [el('div', {className: 'stack nowrap'}, el('span', {className: hot ? 'bad' : ''}, hourName(h.hour)), open),
      el('span', {className: hot ? 'bad' : ''}, String(h.incidents)), String(h.mux),
      num(h.load_avg) + ' / ' + num(h.load_max), h.idle_min == null ? '—' : num(h.idle_min, 0) + '%',
      h.wait_max == null ? '—' : num(h.wait_max, 0) + '%', h.steal_max == null ? '—' : num(h.steal_max, 0) + '%',
      h.samples ? el('span', {}, h.link_lost ? el('span', {className: 'bad'}, 'потерь связи: ' + h.link_lost + ' · ') : '',
        num(h.link_avg, 0) + ' / ' + num(h.link_max, 0) + ' мс') : 'нет замеров',
      h.stale_max ? el('span', {className: 'bad'}, String(h.stale_max)) : '0',
      h.lag_max >= 20 ? el('span', {className: 'bad'}, num(h.lag_max, 0) + ' с') : h.samples ? 'нет' : '—',
      h.rx_max == null ? '—' : num(h.rx_max, 1) + ' / ' + num(h.tx_max, 1), h.ssh_max == null ? '—' : String(h.ssh_max),
      h.disk_min == null ? '—' : num(h.disk_min, 0) + '%', h.rss_max == null ? '—' : num(h.rss_max, 0) + ' МБ'];
  });
  return {node: el('div', {className: 'stack'},
    heading('Журнал', el('label', {}, 'Период: ', pick), action('Обновить', () => location.reload())),
    auditTabs('audit/health'),
    el('p', {className: 'muted'}, 'Раз в 30 секунд панель записывает нагрузку «Оператора», свободный процессор, ожидание диска, время, которое забирает хостер, '
      + 'и скорость соединения со «Сталкером»; рядом — сколько сбоев было в этот час. Так видно, из-за чего падают каналы по ночам: из-за связи между серверами, '
      + 'из-за перегрузки или из-за самих файлов. Замеры хранятся 30 суток. Ничего на серверах это не меняет.'),
    card(el('p', {}, el('strong', {}, 'Вывод: '), data.verdict), el('p', {className: 'muted'}, 'Замеров в базе: ' + data.total)),
    await timelineCard(Math.min(days, 7)),
    card(rows.length ? table(['Час', 'Сбоев', 'из них обрыв мультиплексора', 'Нагрузка средняя / макс.', 'Процессор свободен (мин.)',
      'Ожидание диска (макс.)', 'Забирает хостер (макс.)', 'Связь со «Сталкером»', 'Каналов стоит (макс.)', 'Замирание «Оператора» (макс.)', 'Сеть вход / выход, МБ/с (макс.)', 'ssh-сессий (макс.)', 'Диск свободно (мин.)', 'Память панели (макс.)'], rows)
      : el('p', {className: 'empty'}, 'За выбранный период сбоев и потерь связи нет (или замеры только начались).')),
    detail)};
}

// ---------- вкладки раздела «Журнал» ----------
export function auditTabs(active) {
  const tabs = [['audit', 'Действия'], ['audit/playlists', 'Изменения плейлистов'], ['audit/health', 'Связь и нагрузка'], ['audit/incidents', 'Все сбои'], ['audit/broken', 'Битые фильмы'], ['audit/collect', 'Что измеряется']];
  return el('nav', {className: 'bar', 'aria-label': 'Разделы журнала'}, tabs.map(([hash, title]) =>
    el('a', {href: '#' + hash, className: hash === active ? 'badge success' : 'badge', ...(hash === active ? {'aria-current': 'page'} : {})}, title)));
}

// ---------- график: сбои, нагрузка, связь по 10-минуткам ----------
const NS = 'http://www.w3.org/2000/svg';
const svg = (tag, attrs = {}, ...children) => {
  const node = document.createElementNS(NS, tag);
  for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
  node.append(...children);
  return node;
};

function chart(data) {
  const W = 1100, H = 260, L = 44, R = 10, T = 14, B = 34;
  const points = data.points;
  const span = Math.max(1, data.now - data.since);
  const x = t => L + (t - data.since) / span * (W - L - R);
  const bw = Math.max(1.5, (W - L - R) * data.bucket / span - 0.5);
  const maxInc = Math.max(5, ...points.map(p => p.inc));
  const maxLoad = Math.max(8, ...points.map(p => p.load || 0));
  const yInc = v => T + (1 - v / maxInc) * (H - T - B);
  const yLoad = v => T + (1 - v / maxLoad) * (H - T - B);
  const root = svg('svg', {viewBox: `0 0 ${W} ${H}`, width: '100%', role: 'img', 'aria-label': 'График сбоев и нагрузки'});
  root.append(svg('rect', {x: L, y: T, width: W - L - R, height: H - T - B, fill: 'none', stroke: 'currentColor', 'stroke-opacity': '.2'}));
  const step = span > 2 * 86400 ? 12 * 3600 : span > 86400 ? 6 * 3600 : 3600;
  for (let t = Math.ceil(data.since / step) * step; t < data.now; t += step) {
    const d = new Date(t * 1000);
    root.append(svg('line', {x1: x(t), x2: x(t), y1: T, y2: H - B, stroke: 'currentColor', 'stroke-opacity': '.12'}));
    const label = svg('text', {x: x(t), y: H - B + 14, 'text-anchor': 'middle', 'font-size': '10', fill: 'currentColor'});
    label.textContent = step >= 6 * 3600 ? d.toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', hour: '2-digit'}) + 'ч' : d.getHours() + ':00';
    root.append(label);
  }
  const scale = svg('text', {x: 2, y: T + 8, 'font-size': '10', fill: '#ef4444'});
  scale.textContent = maxInc + ' сбоев';
  const scale2 = svg('text', {x: 2, y: H - B, 'font-size': '10', fill: '#60a5fa'});
  scale2.textContent = 'load ' + maxLoad.toFixed(0);
  root.append(scale, scale2);
  for (const p of points) {
    if (p.rst) root.append(svg('rect', {x: x(p.t), y: H - B - 6, width: bw, height: 6, fill: '#94a3b8', opacity: '.9'},
      svg('title', {}, `${new Date(p.t * 1000).toLocaleString('ru-RU', FULL)}: перезапуск панели, из-за него оборвалось ${p.rst} потоков`)));
    if (p.inc) root.append(svg('rect', {x: x(p.t), y: yInc(p.inc), width: bw, height: H - B - yInc(p.inc), fill: p.mux > 2 ? '#dc2626' : '#f87171', opacity: '.85'},
      svg('title', {}, `${new Date(p.t * 1000).toLocaleString('ru-RU', FULL)}: сбоев ${p.inc}, из них обрывов мультиплексора ${p.mux}`)));
    if (p.lost) root.append(svg('rect', {x: x(p.t), y: T, width: bw, height: 6, fill: '#f59e0b'}, svg('title', {}, `связь со «Сталкером» не прошла ${p.lost} раз`)));
    if (p.lag >= 20) root.append(svg('rect', {x: x(p.t), y: T + 8, width: bw, height: 6, fill: '#a855f7'}, svg('title', {}, `замер опоздал на ${p.lag.toFixed(0)} с: панель или сервер замирали`)));
  }
  const line = (key, color, fn) => {
    const pts = points.filter(p => p[key] != null);
    if (pts.length < 2) return;
    root.append(svg('polyline', {points: pts.map(p => `${x(p.t).toFixed(1)},${fn(p[key]).toFixed(1)}`).join(' '), fill: 'none', stroke: color, 'stroke-width': '1.6'}));
  };
  line('load', '#60a5fa', yLoad);
  line('scpu', '#22c55e', v => T + (1 - v / 100) * (H - T - B));
  return root;
}

async function timelineCard(days) {
  const data = await api('/health/timeline?days=' + days);
  const legend = el('p', {className: 'muted'}, 'Красные столбики — сбои за 10 минут (тёмно-красный — массовый обрыв мультиплексора); серая полоска внизу — обрывы из-за перезапуска панели (не сбой); синяя линия — нагрузка «Оператора» (load); '
    + 'зелёная — процессор «Сталкера» (%); оранжевая метка сверху — связь со «Сталкером» не прошла; фиолетовая — замер опоздал (панель замирала). '
    + 'Наведи курсор на столбик, чтобы увидеть время.');
  return card(data.points.length ? chart(data) : el('p', {className: 'empty'}, 'Замеров пока нет'), legend);
}

// ---------- журнал: все сбои ----------
export async function incidentsView() {
  const days = Number(localStorage.getItem('miptv-inc-days') || 1);
  const kind = localStorage.getItem('miptv-inc-kind') || '';
  const channel = localStorage.getItem('miptv-inc-channel') || '';
  const data = await api('/health/incidents?days=' + days + '&kind=' + encodeURIComponent(kind) + '&channel=' + encodeURIComponent(channel) + '&limit=500');
  const mk = (name, options, current, store) => {
    const box = el('select', {});
    for (const [value, title] of options) box.append(el('option', {value, selected: value === current}, title));
    box.addEventListener('change', () => { localStorage.setItem(store, box.value); location.reload(); });
    return el('label', {}, name + ' ', box);
  };
  return {node: el('div', {className: 'stack'}, heading('Журнал', action('Обновить', () => location.reload())), auditTabs('audit/incidents'),
    card(bar(mk('Период', [['1', 'сутки'], ['3', '3 дня'], ['7', 'неделя'], ['30', 'месяц'], ['180', 'всё (180 дней)']], String(days), 'miptv-inc-days'),
      mk('Вид', [['', 'все'], ...data.counts.map(c => [c.kind, c.kind_title + ' (' + c.n + ')'])], kind, 'miptv-inc-kind'),
      mk('Канал', [['', 'все'], ...data.channels.map(c => [c, c])], channel, 'miptv-inc-channel')),
    el('p', {className: 'muted'}, 'Показано записей: ' + data.rows.length + (data.rows.length >= 500 ? ' (последние 500)' : '')),
    data.rows.length ? table(['Время', 'Канал', 'Фильм', 'Что случилось', 'Минута', 'Код', 'Подробности'], data.rows.map(r => [
      new Date(r.at * 1000).toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit'}),
      r.channel, r.title || '—', (r.cause === 'restart' || r.kind === 'restart')
        ? el('span', {className: 'muted', title: 'Поток оборвался из-за перезапуска панели (обновление или сбой панели) — это не сбой фильма и не сервера'},
            r.kind === 'restart' ? r.kind_title : 'перезапуск панели · ' + r.kind_title)
        : el('span', {className: r.kind === 'mux' ? '' : 'bad'}, r.kind_title), r.minute == null ? '—' : String(r.minute),
      r.code == null ? '—' : String(r.code), el('span', {className: 'muted'}, (r.detail || '').slice(0, 220))]))
      : el('p', {className: 'empty'}, 'За выбранный период сбоев нет')))};
}

// ---------- журнал: что измеряется ----------
export async function collectView() {
  const data = await api('/health/collect');
  const when = v => v ? new Date(v * 1000).toLocaleString('ru-RU', FULL) : '—';
  return {node: el('div', {className: 'stack'}, heading('Журнал', action('Обновить', () => location.reload())), auditTabs('audit/collect'),
    el('p', {className: 'muted'}, 'Всё, что панель сама замеряет и записывает для разбора сбоев, и сколько этого накопилось. Только чтение системы: на серверах эти замеры ничего не меняют.'),
    card(table(['Что', 'Что читает', 'Как часто', 'Сколько хранит', 'Записей', 'Первая', 'Последняя'],
      data.items.map(i => [el('div', {}, el('strong', {}, i.name), el('div', {className: 'muted'}, i.table)), i.reads, i.every, i.keep, String(i.rows), when(i.first), when(i.last)]))),
    card(el('h2', {}, 'Правила'), el('ul', {}, data.rules.map(r => el('li', {}, r)))))};
}
