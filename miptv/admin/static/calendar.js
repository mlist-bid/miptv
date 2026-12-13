// «Календарь EPG»: неделя по дням (пн–вс). В каждом дне — все плановые обновления панели со временем; у каждого видно, было ли оно
// именно в этот слот, сколько шло, сколько каналов/передач, нагрузку и сервер. Расписание правится здесь же и меняется в самом источнике (EPG KIT и др.).
import {action, api, el, tell} from './common.js';

const NAMES = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье'];
const SHORT = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];
const WD = ['вс', 'пн', 'вт', 'ср', 'чт', 'пт', 'сб'];
const STATE = {ok: ['✓', 'ok', 'выполнено'], fail: ['✕', 'fail', 'сбой'], running: ['●', 'run', 'идёт'], pending: ['○', 'wait', 'ждёт'], missed: ['–', 'miss', 'запуска не было'], nodata: ['·', 'wait', 'нет данных']};
let JOURNAL = '';
const GROUP_FROM = 4;      // одинаковые по времени строки одного раздела (например кинозалы) сворачиваются в одну
const fmt = t => { if (!t) return '—'; const d = new Date(t * 1000); return `${WD[d.getDay()]} ${String(d.getDate()).padStart(2, '0')}.${String(d.getMonth() + 1).padStart(2, '0')} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}`; };
const dur = s => s == null ? '' : s < 90 ? `${Math.round(s)} с` : s < 5400 ? `${Math.round(s / 60)} мин` : `${(s / 3600).toFixed(1)} ч`;
const num = v => v == null ? null : Number(v).toLocaleString('ru-RU');
const dm = iso => { const [, m, d] = iso.split('-'); return `${d}.${m}`; };

export function calendarView() {
  const st = {data: null, week: 0, group: '', open: new Set(), opened: false, sub: new Set(), hist: new Map()};
  const root = el('div', {className: 'cal stack'});
  let timer;

  async function load() { st.data = await api('/calendar?week=' + st.week); JOURNAL = fmt(st.data.journal_start); paint(); }
  const reload = () => load().catch(e => tell(e.message, true));

  const serverName = id => (st.data.servers.find(s => s.id === id) || {}).name || id || '—';

  function runInfo(item) {
    const r = item.run;
    const [icon, cls, label0] = STATE[item.state];
    const label = item.state === 'nodata' ? 'нет данных' : label0;
    const parts = [];
    if (r) {
      parts.push(fmt(r.started));
      if (r.channels != null) parts.push(num(r.channels) + ' кан.');
      if (r.programmes != null) parts.push(num(r.programmes) + ' передач');
    }
    const why = item.state === 'fail' ? (r && r.error) || 'причина не записана (запуск был до журнала причин)' : '';
    return el('span', {className: 'cal-run', title: (r && r.note) || ''}, el('span', {className: 'cal-state ' + cls, title: item.state === 'nodata' ? 'Журнал запусков ведётся с ' + JOURNAL : label}, icon + ' ' + label), parts.length ? ' ' + parts.join(' · ') : '',
      why ? el('div', {className: 'cal-why', title: why + (r && r.advice ? '\n\n💡 ' + r.advice : '')}, '⚠ ' + why) : null,
      why && r && r.advice ? el('div', {className: 'cal-tip', title: r.advice}, '💡 ' + r.advice) : null);
  }
  const durCell = item => item.run && item.run.duration != null ? el('span', {className: 'cal-dur', title: 'Сколько шло обновление на сервере'}, dur(item.run.duration) || '<1 с') : el('span', {className: 'muted'}, '—');
  const cpuCell = item => item.run && item.run.cpu_avg != null ? el('span', {title: 'Загрузка процессора сервера во время обновления: средняя (пик)'}, Math.round(item.run.cpu_avg) + '%' + (item.run.cpu_max != null ? ` (${Math.round(item.run.cpu_max)}%)` : '')) : el('span', {className: 'muted'}, '—');

  const iconBtn = (text, title, fn) => el('button', {type: 'button', className: 'cal-btn', title, onclick: async e => {
    e.stopPropagation(); const b = e.currentTarget; b.disabled = true;
    try { await fn(); } catch (x) { tell(x.message, true); } finally { b.disabled = false; }
  }}, text);

  const runNow = job => iconBtn('▶', 'Запустить обновление сейчас', async () => { await api('/calendar/run', 'POST', {job}); tell('Запущено'); setTimeout(reload, 2000); });
  const toggleBtn = (job, on) => iconBtn(on ? '⏸' : '⏵', on ? 'Выключить расписание' : 'Включить расписание', async () => { await api('/calendar/enabled', 'PUT', {job, enabled: !on}); await load(); });
  const centerBtn = url => el('a', {href: url, target: '_blank', rel: 'noopener', className: 'cal-btn cal-link', title: 'Открыть в EPG-центре (публичная страница каналов этого источника)', onclick: e => e.stopPropagation()}, '🌐');
  const editBtn = job => iconBtn('⚙', 'Расписание и сервер', () => editDialog(job));

  async function showHistory(job, box) {
    if (!st.hist.has(job)) st.hist.set(job, (await api('/calendar/history?job=' + encodeURIComponent(job) + '&limit=10')).runs);
    const runs = st.hist.get(job);
    box.replaceChildren(runs.length ? el('table', {className: 'cal-table cal-hist'}, ...runs.map(r => el('tr', {},
      el('td', {}, fmt(r.started)), el('td', {}, r.ok == null ? 'идёт' : r.ok ? '✓' : '✕'), el('td', {}, dur(r.duration)),
      el('td', {}, r.channels != null ? num(r.channels) + ' кан. / ' + num(r.programmes) + ' передач' : ''),
      el('td', {}, r.cpu_avg != null ? `CPU ${Math.round(r.cpu_avg)}% (пик ${Math.round(r.cpu_max)}%)` : ''),
      el('td', {}, r.server ? serverName(r.server) : ''), el('td', {}, r.scheduled == null ? '' : r.scheduled ? 'по расписанию' : 'вручную'), el('td', {className: 'muted'}, r.note || ''))))
      : el('span', {className: 'muted'}, 'Запусков пока нет'));
  }

  function itemRow(item) {
    const info = st.data.jobs[item.job] || {};
    const hist = el('div', {className: 'cal-histbox', hidden: true});
    const row = el('tr', {className: 'cal-row' + (item.enabled ? '' : ' off'), title: 'Нажмите — история запусков', onclick: async () => {
      hist.hidden = !hist.hidden; if (!hist.hidden) await showHistory(item.job, hist);
    }},
      el('td', {className: 'cal-time'}, item.time),
      el('td', {className: 'cal-name'}, info.link ? el('a', {href: info.link, title: 'Открыть этот источник', onclick: e => e.stopPropagation()}, item.title) : item.title, info.link2 ? el('a', {href: info.link2, className: 'cal-mini', title: 'Журнал сборов / настройки', onclick: e => e.stopPropagation()}, ' ↗') : null, el('small', {}, item.group)),
      el('td', {}, runInfo(item)),
      el('td', {className: 'cal-num'}, durCell(item)),
      el('td', {className: 'cal-num'}, cpuCell(item)),
      el('td', {className: 'cal-srv'}, serverName(item.server)),
      el('td', {className: 'cal-act'}, info.runnable ? runNow(item.job) : null, info.edit ? editBtn(item.job) : null, info.kind === 'stalker' ? null : toggleBtn(item.job, item.enabled), info.center ? centerBtn(info.center) : null));
    return [row, el('tr', {className: 'cal-hrow'}, el('td', {colspan: 7}, hist))];
  }

  function groupRows(items, dayKey) {
    const rows = [];
    const bucket = new Map();
    for (const it of items) { const k = it.time + '|' + it.group; (bucket.get(k) || bucket.set(k, []).get(k)).push(it); }
    const done = new Set();
    for (const it of items) {
      const k = it.time + '|' + it.group;
      const list = bucket.get(k);
      if (list.length < GROUP_FROM) { rows.push(...itemRow(it)); continue; }
      if (done.has(k)) continue;
      done.add(k);
      const id = dayKey + k, open = st.sub.has(id);
      const c = s => list.filter(x => x.state === s).length;
      const sum = [c('ok') && `✓ ${c('ok')}`, c('fail') && `✕ ${c('fail')}`, c('running') && `● ${c('running')}`, c('pending') && `○ ${c('pending')}`, c('missed') && `– ${c('missed')}`].filter(Boolean).join('   ');
      const lastRun = list.map(x => x.run && x.run.started).filter(Boolean).sort().at(-1);
      rows.push(el('tr', {className: 'cal-row cal-group', onclick: () => { open ? st.sub.delete(id) : st.sub.add(id); paint(); }},
        el('td', {className: 'cal-time'}, it.time),
        el('td', {className: 'cal-name'}, (open ? '▾ ' : '▸ ') + it.group, el('small', {}, `${list.length} каналов — нажмите, чтобы раскрыть`)),
        el('td', {}, el('span', {className: 'cal-run'}, sum, lastRun ? ' · последнее ' + fmt(lastRun) : '')),
        el('td', {}), el('td', {}), el('td', {className: 'cal-srv'}, serverName(it.server)), el('td', {})));
      if (open) for (const x of list) rows.push(...itemRow(x));
    }
    return rows;
  }

  function editDialog(key) {
    const info = st.data.jobs[key];
    const cur = new Set(String(info.edit.days || '').split(/[,+]/).map(Number).filter(Boolean));
    if (!cur.size) [1, 2, 3, 4, 5, 6, 7].forEach(d => cur.add(d));
    const boxes = SHORT.map((n, i) => el('label', {className: 'chip'}, el('input', {type: 'checkbox', checked: cur.has(i + 1), 'data-day': i + 1}), ' ' + n));
    const times = el('input', {type: 'text', value: info.edit.times || '', style: 'width:100%'});
    const hasAuto = ['kit', 'ext', 'films', 'scan'].includes(info.edit.type);
    const auto = el('input', {type: 'checkbox', checked: info.enabled});
    const server = el('select', {}, ...st.data.servers.map(s => el('option', {value: s.id, selected: s.id === info.server}, s.name + (s.active ? '' : ' (пока не подключён)'))));
    const dialog = el('dialog', {className: 'card stack'},
      el('h2', {}, info.title),
      el('p', {className: 'muted'}, `Дни и время — по времени ${info.tz}. Время: «9» или «9:30», несколько через запятую. Для EPG KIT можно своё время на день: 1=9:30|2+5=10:30,16. Изменения сразу записываются в сам источник (EPG KIT и т.д.).`),
      el('div', {className: 'bar'}, boxes),
      el('label', {}, 'Время', times),
      el('label', {}, 'Сервер, который обновляет по этому расписанию ', server),
      hasAuto ? el('label', {}, auto, ' расписание включено') : null,
      el('div', {className: 'bar'},
        action('Сохранить', async () => {
          const chosen = boxes.map(b => b.querySelector('input')).filter(i => i.checked).map(i => Number(i.dataset.day));
          await api('/calendar/schedule', 'PUT', {job: key, days: chosen, times: times.value, auto: hasAuto ? auto.checked : null, server: server.value});
          dialog.close(); dialog.remove(); tell('Сохранено'); st.hist.clear(); await load();
        }, true),
        el('button', {type: 'button', onclick: () => { dialog.close(); dialog.remove(); }}, 'Отмена')));
    document.body.append(dialog);
    dialog.showModal();
  }

  function modal(title, ...body) {
    const dialog = el('dialog', {className: 'card stack cal-modal'},
      el('div', {className: 'bar spread'}, el('h2', {}, title), el('button', {type: 'button', onclick: () => { dialog.close(); dialog.remove(); }}, '✕ Закрыть')), ...body);
    dialog.addEventListener('click', e => { if (e.target === dialog) { dialog.close(); dialog.remove(); } });
    document.body.append(dialog);
    dialog.showModal();
    return dialog;
  }

  async function openStats(days = 14) {
    const host = el('div', {className: 'stack'}, el('p', {className: 'muted'}, 'Загрузка…'));
    const dialog = modal('Статистика обновлений', host);
    const x = await api('/calendar/stats?days=' + days);
    const maxN = Math.max(1, ...x.days.map(d => d.ok + d.fail)), maxT = Math.max(1, ...x.days.map(d => d.seconds)), hmax = Math.max(1, ...x.hours);
    const tile = (n, t, bad) => el('div', {className: 'cal-tile' + (bad ? ' bad' : '')}, el('b', {}, n), el('small', {}, t));
    const sec = (title, ...n) => el('div', {className: 'cal-chart'}, el('h4', {}, title), ...n);
    const period = el('select', {onchange: async e => { dialog.close(); dialog.remove(); await openStats(Number(e.target.value)); }}, ...[1, 7, 14, 30, 60].map(n => el('option', {value: n, selected: n === days}, n === 1 ? 'сегодня' : `за ${n} дн.`)));
    const bars = (list, valueOf, labelOf, titleOf, cls = 'ok') => el('div', {className: 'cal-bars'}, ...list.map(d => el('div', {className: 'cal-bar', title: titleOf(d)}, el('div', {className: cls, style: `height:${valueOf(d)}%`}), el('span', {}, labelOf(d)))));
    host.replaceChildren(
      el('div', {className: 'bar'}, period, el('span', {className: 'muted'}, x.journal_start ? 'Журнал запусков с ' + fmt(x.journal_start) + '; запуски наборов EPG KIT — из их собственной истории.' : 'Запусков пока нет.')),
      el('div', {className: 'cal-tiles'}, tile(x.total, 'обновлений'), tile(x.failed, 'сбоев', x.failed > 0), tile(x.total ? Math.round(100 - x.failed * 100 / x.total) + '%' : '—', 'успешных'),
        tile(dur(x.seconds) || '0', 'всего времени сервера'), tile(x.total ? dur(x.seconds / x.total) : '—', 'в среднем на обновление'), tile(x.busiest_hour != null ? x.busiest_hour + ':00' : '—', 'самый загруженный час')),
      el('div', {className: 'cal-stats'},
        sec('Обновления по дням (зелёное — успех, красное — сбой)', el('div', {className: 'cal-bars'}, ...x.days.map(d => el('div', {className: 'cal-bar', title: `${dm(d.date)}: ✓ ${d.ok}, ✕ ${d.fail}`},
          el('div', {className: 'fail', style: `height:${d.fail / maxN * 100}%`}), el('div', {className: 'ok', style: `height:${d.ok / maxN * 100}%`}), el('span', {}, dm(d.date).slice(0, 2)))))),
        sec('Сколько времени сервер обновлял по дням', bars(x.days, d => d.seconds / maxT * 100, d => dm(d.date).slice(0, 2), d => `${dm(d.date)}: ${dur(d.seconds) || '0'}`, 'time')),
        sec(days === 1 ? 'Сегодня по часам (зелёное — успех, красное — сбой)' : 'В какие часы стартуют обновления', el('div', {className: 'cal-bars hours'}, ...x.hours_split.map((d, h) => el('div', {className: 'cal-bar', title: `${h}:00 — ✓ ${d.ok}, ✕ ${d.fail}`}, el('div', {className: 'fail', style: `height:${d.fail / hmax * 100}%`}), el('div', {className: 'ok', style: `height:${d.ok / hmax * 100}%`}), el('span', {}, h % 3 === 0 ? String(h) : ''))))),
        x.running.length ? sec('Идёт прямо сейчас', ...x.running.map(r => el('div', {className: 'cal-line'}, el('span', {}, (st.data.jobs[r.job] || {}).title || r.job), el('b', {}, 'с ' + fmt(r.since))))) : null,
        sec('Серверы', ...x.servers.map(r => el('div', {className: 'cal-line'}, el('span', {}, serverName(r.server)), el('b', {}, r.runs + ' запусков'), el('small', {}, `${dur(r.seconds) || '0'} работы${r.cpu != null ? ' · CPU в среднем ' + Math.round(r.cpu) + '%' : ''}`))))),
      sec('Последние сбои и их причины', ...(x.recent_failures.length ? x.recent_failures.map(f => el('div', {className: 'cal-fail'}, el('b', {}, f.title), el('small', {}, ` ${fmt(f.at)} · шло ${dur(f.duration) || '<1 с'}`), el('div', {className: 'cal-why wrap'}, '⚠ ' + f.reason), el('div', {className: 'cal-tip'}, '💡 ' + f.advice), f.link ? el('a', {href: f.link, className: 'cal-mini', onclick: () => document.querySelector('.cal-modal')?.close()}, 'Открыть источник →') : null)) : [el('span', {className: 'muted'}, 'Сбоев за период нет')])),
      sec(days === 1 ? 'Задачи за сегодня: время, сбои, нагрузка' : 'Все задачи: время, сбои, нагрузка', el('table', {className: 'cal-table'}, el('thead', {}, el('tr', {}, ...['Задача', 'Запусков', 'Сбоев', 'Среднее', 'Самое долгое', 'Всего', 'CPU', 'Причина и что делать'].map(h => el('th', {}, h)))),
        el('tbody', {}, ...[...x.heaviest, ...x.slowest.filter(a => !x.heaviest.some(b => b.job === a.job))].map(r => el('tr', {},
          el('td', {}, r.title), el('td', {}, r.runs), el('td', {className: r.fail ? 'bad' : ''}, r.fail), el('td', {}, dur(r.avg) || '<1 с'), el('td', {}, dur(r.max) || '<1 с'), el('td', {}, dur(r.total) || '<1 с'),
          el('td', {}, r.cpu != null ? Math.round(r.cpu) + '%' : '—'), el('td', {className: 'cal-why wrap'}, r.reason ? '⚠ ' + r.reason : '', r.advice ? el('div', {className: 'cal-tip'}, '💡 ' + r.advice) : null)))))));
  }

  async function openStalker() {
    const host = el('div', {className: 'stack'}, el('p', {className: 'muted'}, 'Читаю расписание Stalker…'));
    modal('Сталкер портал: источники ЭПГ', host);
    const x = await api('/calendar/stalker');
    const age = r => r.updated ? fmt(r.updated) + (r.age_hours != null ? ` (${r.age_hours < 48 ? Math.round(r.age_hours) + ' ч' : Math.round(r.age_hours / 24) + ' дн'} назад)` : '') : '—';
    const STATE_TXT = {fresh: ['свежий', 'ok'], aging: ['пора обновить', 'miss'], stale: ['давно не обновлялся', 'fail'], disabled: ['выключен', 'wait'], unknown: ['нет даты', 'wait']};
    host.replaceChildren(
      el('p', {className: 'muted'}, `Источников: ${x.sources.length}. Расписание Stalker (его cron, раз в минуту): ${x.table ? 'строк ' + x.cron_rows : 'таблица расписания не найдена — работает прежний способ'}. Время расписания — по времени панели.`),
      x.error ? el('p', {className: 'cal-why wrap'}, '⚠ Stalker ответил ошибкой: ' + x.error) : null,
      el('table', {className: 'cal-table'}, el('thead', {}, el('tr', {}, ...['Источник', 'Каналов', 'Обновлён в Stalker', 'Состояние', 'Расписание Stalker', 'Расписание панели', ''].map(h => el('th', {}, h)))),
        el('tbody', {}, ...x.sources.map(r => {
          const [txt, cls] = STATE_TXT[r.state] || ['—', 'wait'];
          return el('tr', {className: 'cal-row' + (r.disabled ? ' off' : '')},
            el('td', {className: 'cal-name'}, r.name, el('small', {}, (r.local ? 'из панели · ' : 'внешний · ') + r.uri.replace(/^https?:\/\//, '').slice(0, 60))),
            el('td', {}, r.channels ?? '—'), el('td', {}, age(r), r.pending ? el('div', {className: 'cal-run'}, '⏳ запрос отправлен') : null),
            el('td', {}, el('span', {className: 'cal-state ' + cls}, txt)),
            el('td', {}, r.cron.length ? r.cron.join(', ') : '—'), el('td', {}, r.panel_when.length ? r.panel_when.join(', ') : '—'),
            el('td', {className: 'cal-act'}, iconBtn('▶', 'Обновить источник в Stalker сейчас', async () => { await api('/calendar/run', 'POST', {job: 'stalkercron:' + r.id}); tell('Запрос отправлен — Stalker скачает файл в ближайшие 2–3 минуты'); }),
              r.center ? centerBtn(r.center) : null));
        }))));
  }

  function statsBlock() { return null; }

  function paint() {
    const d = st.data;
    if (!d) return;
    if (!st.opened) { st.open.add(d.today); st.opened = true; }
    const groups = [...new Set(Object.values(d.jobs).map(j => j.group))].sort();
    const week = d.days.map(day => ({...day, items: day.items.filter(i => !st.group || i.group === st.group)}));
    const sunday = week[6].date;
    const nav = el('div', {className: 'bar cal-nav'},
      el('button', {type: 'button', onclick: () => { st.week -= 1; reload(); }}, '←'),
      el('strong', {}, `${dm(week[0].date)} – ${dm(sunday)}`), el('span', {className: 'muted'}, st.week === 0 ? '(эта неделя)' : st.week < 0 ? '(прошлая)' : '(будущая)'),
      el('button', {type: 'button', onclick: () => { st.week += 1; reload(); }}, '→'),
      st.week !== 0 ? el('button', {type: 'button', onclick: () => { st.week = 0; reload(); }}, 'Сегодня') : null,
      el('select', {onchange: e => { st.group = e.target.value; paint(); }}, el('option', {value: ''}, 'Все разделы'), ...groups.map(g => el('option', {value: g, selected: g === st.group}, g))),
      el('label', {className: 'muted'}, 'Все задачи на сервер ',
        el('select', {onchange: async e => { try { await api('/calendar/server', 'PUT', {job: '', server: e.target.value}); tell('Сервер выбран для всех задач'); await load(); } catch (x) { tell(x.message, true); } }},
          ...d.servers.map(s => el('option', {value: s.id, selected: s.id === d.default_server}, s.name + (s.active ? '' : ' (пока не подключён)'))))),
      action('📊 Статистика за сегодня', () => openStats(1), false, 'Что сегодня обновлялось, сколько шло, где сбои и что с ними делать'),
      action('📊 Статистика', () => openStats(14), false, 'Графики, самые долгие обновления, сбои и их причины'),
      action('Обновить', load));

    const dayBlocks = week.map((day, i) => {
      const c = s => day.items.filter(x => x.state === s).length;
      const open = st.open.has(day.date);
      const box = el('details', {className: 'cal-day' + (day.date === d.today ? ' today' : ''), open, ontoggle: e => { e.target.open ? st.open.add(day.date) : st.open.delete(day.date); }},
        el('summary', {}, el('strong', {}, NAMES[i]), ` ${dm(day.date)}`, day.date === d.today ? el('span', {className: 'cal-today'}, 'сегодня') : null,
          el('span', {className: 'cal-sum'}, `${day.items.length} задач`, c('ok') ? ` · ✓ ${c('ok')}` : '', c('fail') ? ` · ✕ ${c('fail')}` : '', c('running') ? ` · ● ${c('running')}` : '', c('pending') ? ` · ○ ${c('pending')}` : '', c('missed') ? ` · – ${c('missed')}` : '')),
        day.items.length ? el('table', {className: 'cal-table'}, el('tbody', {}, ...groupRows(day.items, day.date))) : el('p', {className: 'muted cal-empty'}, 'Обновлений не запланировано'));
      return box;
    });

    const idle = d.idle.filter(x => !st.group || x.group === st.group);
    const idleBlock = idle.length ? el('details', {className: 'cal-day', open: st.group === 'Сталкер портал' || st.open.has('idle'), ontoggle: e => { e.target.open ? st.open.add('idle') : st.open.delete('idle'); }},
      el('summary', {}, el('strong', {}, 'Без расписания в календаре или выключено'), el('span', {className: 'cal-sum'}, `${idle.length}`)),
      el('table', {className: 'cal-table'}, el('tbody', {}, ...idle.map(x => {
        const j = st.data.jobs[x.job] || {};
        const bad = x.stale;
        return el('tr', {className: 'cal-row' + (x.enabled ? '' : ' off')},
          el('td', {className: 'cal-name'}, x.link ? el('a', {href: x.link}, x.title) : x.title, el('small', {}, x.group)),
          el('td', {}, x.last_at ? el('span', {className: 'cal-run'}, el('span', {className: 'cal-state ' + (bad ? 'miss' : 'ok')}, bad ? '! ' + (x.state_text || 'устарел') : '✓ ' + (x.state_text || 'обновлён')), ' ' + fmt(x.last_at)) : el('span', {className: 'muted'}, x.state_text || 'ещё не запускалось')),
          el('td', {className: 'cal-act'}, j.runnable ? iconBtn(x.kind === 'stalker' ? '⟳ Обновить принудительно' : '▶', x.kind === 'stalker' ? 'Попросить Stalker скачать источник сейчас (займёт 2–3 минуты)' : 'Запустить сейчас', async () => { await api('/calendar/run', 'POST', {job: x.job}); tell('Запрос отправлен'); setTimeout(reload, 2500); }) : null,
            j.edit ? editBtn(x.job) : null, (x.kind === 'stalker' || !j.edit) ? null : toggleBtn(x.job, x.enabled), x.center ? centerBtn(x.center) : null));
      })))) : null;

    const own = d.own_epg.built_at ? `Общий EPG панели (наши каналы) собран ${fmt(d.own_epg.built_at)}${d.own_epg.error ? ' · ошибка: ' + d.own_epg.error : ''}. EPG по каждому каналу отдельно здесь не показывается.` : '';
    root.replaceChildren(el('h1', {}, 'Календарь EPG'), nav,
      el('p', {className: 'muted cal-note'}, `Время панели: ${d.tz}. Расписание общее с EPG KIT, внешними EPG, кинозалами и каталогом: правка здесь меняет сам источник и наоборот. Нажмите на строку — история запусков. «Пока не подключён»: выбор сервера запоминается, работу выполняет «Оператор». ${own}`),
      ...dayBlocks, ...(idleBlock ? [idleBlock] : []));
  }

  reload();
  timer = setInterval(() => { if (document.contains(root)) reload(); else clearInterval(timer); }, 30000);
  return {node: root, dispose: () => clearInterval(timer)};
}
