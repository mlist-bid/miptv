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
      if (r.duration != null) parts.push(dur(r.duration));
      if (r.channels != null) parts.push(num(r.channels) + ' кан.');
      if (r.programmes != null) parts.push(num(r.programmes) + ' передач');
      if (r.cpu_avg != null) parts.push('CPU ' + Math.round(r.cpu_avg) + '%' + (r.cpu_max != null ? ' (пик ' + Math.round(r.cpu_max) + '%)' : ''));
    }
    const why = item.state === 'fail' ? (r && r.error) || 'причина не записана (запуск был до журнала причин)' : '';
    return el('span', {className: 'cal-run', title: (r && r.note) || ''}, el('span', {className: 'cal-state ' + cls, title: item.state === 'nodata' ? 'Журнал запусков ведётся с ' + JOURNAL : label}, icon + ' ' + label), parts.length ? ' ' + parts.join(' · ') : '',
      why ? el('div', {className: 'cal-why', title: why}, '⚠ ' + why) : null);
  }

  const iconBtn = (text, title, fn) => el('button', {type: 'button', className: 'cal-btn', title, onclick: async e => {
    e.stopPropagation(); const b = e.currentTarget; b.disabled = true;
    try { await fn(); } catch (x) { tell(x.message, true); } finally { b.disabled = false; }
  }}, text);

  const runNow = job => iconBtn('▶', 'Запустить обновление сейчас', async () => { await api('/calendar/run', 'POST', {job}); tell('Запущено'); setTimeout(reload, 2000); });
  const toggleBtn = (job, on) => iconBtn(on ? '⏸' : '⏵', on ? 'Выключить расписание' : 'Включить расписание', async () => { await api('/calendar/enabled', 'PUT', {job, enabled: !on}); await load(); });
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
      el('td', {className: 'cal-srv'}, serverName(item.server)),
      el('td', {className: 'cal-act'}, info.runnable ? runNow(item.job) : null, info.edit ? editBtn(item.job) : null, toggleBtn(item.job, item.enabled)));
    return [row, el('tr', {className: 'cal-hrow'}, el('td', {colspan: 5}, hist))];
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
        el('td', {className: 'cal-srv'}, serverName(it.server)), el('td', {})));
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

  function statsBlock() {
    const box = el('details', {className: 'cal-day', ontoggle: async e => {
      if (!e.target.open || box.dataset.ready) return;
      box.dataset.ready = '1';
      const x = await api('/calendar/stats?days=14');
      const max = Math.max(1, ...x.days.map(d => d.ok + d.fail));
      const hmax = Math.max(1, ...x.hours);
      const sec = (title, ...n) => el('div', {className: 'cal-chart'}, el('h4', {}, title), ...n);
      box.append(el('div', {className: 'cal-stats'},
        sec(`Обновления по дням (14 дн.): всего ${x.total}, сбоев ${x.failed}`, el('div', {className: 'cal-bars'}, ...x.days.map(d => el('div', {className: 'cal-bar', title: `${dm(d.date)}: ✓ ${d.ok}, ✕ ${d.fail}`},
          el('div', {className: 'fail', style: `height:${d.fail / max * 100}%`}), el('div', {className: 'ok', style: `height:${d.ok / max * 100}%`}), el('span', {}, dm(d.date).slice(0, 2)))))),
        sec('В какие часы стартуют обновления', el('div', {className: 'cal-bars hours'}, ...x.hours.map((n, h) => el('div', {className: 'cal-bar', title: `${h}:00 — запусков: ${n}`}, el('div', {className: 'ok', style: `height:${n / hmax * 100}%`}), el('span', {}, h % 3 === 0 ? String(h) : ''))))),
        sec('Самые долгие (среднее)', ...(x.slowest.length ? x.slowest.map(r => el('div', {className: 'cal-line'}, el('span', {}, r.title), el('b', {}, dur(r.avg)), el('small', {}, `пик ${dur(r.max)}${r.cpu != null ? ' · CPU ' + Math.round(r.cpu) + '%' : ''}`))) : [el('span', {className: 'muted'}, 'Данных пока нет')])),
        sec('Чаще всего сбоят', ...(x.failing.length ? x.failing.map(r => el('div', {className: 'cal-line'}, el('span', {}, r.title), el('b', {className: 'bad'}, `${r.fail} из ${r.runs}`))) : [el('span', {className: 'muted'}, 'Сбоев за период нет')]))));
    }}, el('summary', {}, el('strong', {}, 'Статистика и графики'), el('span', {className: 'cal-sum'}, 'нажмите, чтобы открыть')));
    return box;
  }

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
    const idleBlock = idle.length ? el('details', {className: 'cal-day'}, el('summary', {}, el('strong', {}, 'Без расписания или выключено'), el('span', {className: 'cal-sum'}, `${idle.length}`)),
      el('table', {className: 'cal-table'}, el('tbody', {}, ...idle.map(x => el('tr', {className: 'cal-row off'}, el('td', {className: 'cal-name'}, x.title, el('small', {}, x.group)),
        el('td', {className: 'cal-act'}, st.data.jobs[x.job].runnable ? runNow(x.job) : null, st.data.jobs[x.job].edit ? editBtn(x.job) : null, toggleBtn(x.job, x.enabled))))))) : null;

    const own = d.own_epg.built_at ? `Общий EPG панели (наши каналы) собран ${fmt(d.own_epg.built_at)}${d.own_epg.error ? ' · ошибка: ' + d.own_epg.error : ''}. EPG по каждому каналу отдельно здесь не показывается.` : '';
    root.replaceChildren(el('h1', {}, 'Календарь EPG'), nav,
      el('p', {className: 'muted cal-note'}, `Время панели: ${d.tz}. Расписание общее с EPG KIT, внешними EPG, кинозалами и каталогом: правка здесь меняет сам источник и наоборот. Нажмите на строку — история запусков. «Пока не подключён»: выбор сервера запоминается, работу выполняет «Оператор». ${own}`),
      statsBlock(), ...dayBlocks, ...(idleBlock ? [idleBlock] : []));
  }

  reload();
  timer = setInterval(() => { if (document.contains(root)) reload(); else clearInterval(timer); }, 30000);
  return {node: root, dispose: () => clearInterval(timer)};
}
