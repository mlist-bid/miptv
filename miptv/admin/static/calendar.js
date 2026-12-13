// «Календарь EPG»: неделя по дням, все плановые обновления панели, когда было последнее, сколько шло, нагрузка, сервер.
// Расписания здесь и в EPG KIT / внешних EPG / кинозалах — одни и те же: правка в одном месте видна в другом.
import {action, api, el, tell} from './common.js';

const DAYS = ['Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье'];
const SHORT = ['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'];
const KIND = {kit: 'EPG KIT', ext: 'Внешние EPG', films: 'Кинозал', scan: 'Каталог', stalker: 'Сталкер', event: 'Событие'};
const stamp = t => t ? new Date(t * 1000).toLocaleString('ru-RU', {day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit'}) : '—';
const dur = s => s == null ? '—' : s < 90 ? `${Math.round(s)} с` : s < 5400 ? `${Math.round(s / 60)} мин` : `${(s / 3600).toFixed(1)} ч`;
const pct = v => v == null ? '—' : `${Math.round(v)}%`;

export function calendarView() {
  const st = {data: null, group: '', hist: null};
  const root = el('div', {className: 'stack cal'});
  let timer;

  async function load() {
    st.data = await api('/calendar');
    paint();
  }

  const lastCell = job => {
    const l = job.last;
    if (!l) return el('span', {className: 'muted'}, 'ещё не запускалось');
    const when = l.finished || l.started || l.at;
    const badge = l.ok === true ? el('span', {className: 'badge success'}, 'ок') : l.ok === false ? el('span', {className: 'badge alert'}, 'сбой') : el('span', {className: 'badge'}, '—');
    return el('span', {title: l.note || ''}, badge, ' ', stamp(when), l.duration != null ? ` · ${dur(l.duration)}` : '', l.cpu_avg != null ? ` · CPU ${pct(l.cpu_avg)}` : '');
  };

  const slots = job => job.week.length ? job.week.map(w => `${SHORT[w.day - 1]} ${w.time}`).join(', ') : (job.event || 'расписания нет');

  function jobRow(job) {
    const serverSel = el('select', {onchange: async e => { try { await api('/calendar/server', 'PUT', {job: job.key, server: e.target.value}); tell('Сервер сохранён'); await load(); } catch (x) { tell(x.message, true); } }},
      ...st.data.servers.map(s => el('option', {value: s.id, selected: s.id === job.server}, s.name + (s.active ? '' : ' (не подключён)'))));
    return el('tr', {className: job.enabled ? '' : 'off'},
      el('td', {}, el('strong', {}, job.title), el('div', {className: 'muted'}, KIND[job.kind] || job.kind, job.enabled ? '' : ' · выключено')),
      el('td', {}, slots(job)),
      el('td', {}, lastCell(job)),
      el('td', {}, job.running_since ? el('span', {className: 'badge'}, 'идёт с ' + stamp(job.running_since)) : job.avg_duration != null ? `${dur(job.avg_duration)} · CPU ${pct(job.avg_cpu)}` : '—'),
      el('td', {}, serverSel),
      el('td', {className: 'bar'},
        job.runnable ? action('Запустить', async () => { await api('/calendar/run', 'POST', {job: job.key}); tell('Запущено'); setTimeout(load, 1500); }) : null,
        job.edit ? action('Расписание', () => editDialog(job)) : null,
        action('История', async () => { st.hist = {job, runs: (await api('/calendar/history?job=' + encodeURIComponent(job.key) + '&limit=40')).runs}; paint(); })));
  }

  function editDialog(job) {
    const days = new Set(job.week.length ? [] : []);
    const cur = new Set(job.edit.days ? String(job.edit.days).split(/[,+]/).map(Number).filter(Boolean) : (job.edit.type === 'kit' || job.edit.type === 'kitsrc' ? [1, 2, 3, 4, 5, 6, 7] : []));
    if (!cur.size) [1, 2, 3, 4, 5, 6, 7].forEach(d => cur.add(d));
    const boxes = SHORT.map((n, i) => el('label', {className: 'chip'}, el('input', {type: 'checkbox', checked: cur.has(i + 1), 'data-day': i + 1}), ' ' + n));
    const times = el('input', {type: 'text', value: job.edit.times || '', style: 'width:100%'});
    const auto = el('input', {type: 'checkbox', checked: job.enabled});
    const dialog = el('dialog', {className: 'card stack'},
      el('h2', {}, job.title),
      el('p', {className: 'muted'}, 'Дни недели и время (по времени ' + (job.tz || st.data.tz) + '). Время: «9» или «9:30», несколько через запятую. Для EPG KIT можно своё время на день: 1=9:30|2+5=10:30,16.'),
      el('div', {className: 'bar'}, boxes),
      el('label', {}, 'Время', times),
      job.edit.type === 'kit' || job.edit.type === 'ext' || job.edit.type === 'films' || job.edit.type === 'scan' ? el('label', {}, auto, ' включено') : null,
      el('div', {className: 'bar'},
        action('Сохранить', async () => {
          const chosen = boxes.map(b => b.querySelector('input')).filter(i => i.checked).map(i => Number(i.dataset.day));
          await api('/calendar/schedule', 'PUT', {job: job.key, days: chosen, times: times.value, auto: ['kit', 'ext', 'films', 'scan'].includes(job.edit.type) ? auto.checked : null});
          dialog.close(); dialog.remove(); tell('Расписание сохранено (то же и в EPG KIT / разделе задачи)'); await load();
        }, true),
        el('button', {type: 'button', onclick: () => { dialog.close(); dialog.remove(); }}, 'Отмена')));
    document.body.append(dialog);
    dialog.showModal();
  }

  function paint() {
    const d = st.data;
    if (!d) return;
    const groups = [...new Set(d.jobs.map(j => j.group))];
    const jobs = d.jobs.filter(j => !st.group || j.group === st.group);
    const keep = new Set(jobs.map(j => j.key));
    const todayIdx = (new Date().getDay() + 6) % 7;
    const weekTables = DAYS.map((name, i) => {
      const items = (d.week[i + 1] || []).filter(x => keep.has(x.job));
      return el('section', {className: 'card stack'},
        el('h3', {}, name, i === todayIdx ? el('span', {className: 'badge'}, 'сегодня') : null, el('span', {className: 'muted'}, ` · задач: ${items.length}`)),
        items.length ? el('table', {className: 'table'}, el('tbody', {}, items.map(x => el('tr', {},
          el('td', {}, el('strong', {}, x.time)), el('td', {}, x.title, el('div', {className: 'muted'}, x.group)),
          el('td', {}, x.running ? el('span', {className: 'badge'}, 'идёт') : lastCell({last: x.last})),
          el('td', {}, x.avg_duration != null ? dur(x.avg_duration) : '—'),
          el('td', {}, (d.servers.find(s => s.id === x.server) || {}).name || x.server))))) : el('p', {className: 'muted'}, 'Обновлений не запланировано'));
    });
    const histCard = st.hist ? el('section', {className: 'card stack'},
      el('div', {className: 'bar spread'}, el('h3', {}, 'История: ' + st.hist.job.title), el('button', {type: 'button', onclick: () => { st.hist = null; paint(); }}, 'Закрыть')),
      st.hist.runs.length ? el('table', {className: 'table'},
        el('thead', {}, el('tr', {}, ...['Начало', 'Длилось', 'Итог', 'CPU средн./пик', 'Load', 'Сервер', 'Запуск', 'Заметка'].map(h => el('th', {}, h)))),
        el('tbody', {}, st.hist.runs.map(r => el('tr', {},
          el('td', {}, stamp(r.started)), el('td', {}, dur(r.duration)),
          el('td', {}, r.ok == null ? 'идёт' : r.ok ? 'ок' : 'сбой'), el('td', {}, `${pct(r.cpu_avg)} / ${pct(r.cpu_max)}`), el('td', {}, r.load1 == null ? '—' : r.load1.toFixed(1)),
          el('td', {}, (d.servers.find(s => s.id === r.server) || {}).name || r.server), el('td', {}, r.scheduled ? 'по расписанию' : 'вручную'), el('td', {}, r.note || ''))))) : el('p', {className: 'muted'}, 'Запусков за это время нет (журнал ведётся с версии 1.173.0)')) : null;

    const lastAll = el('section', {className: 'card stack'}, el('h3', {}, 'Все задачи: расписание и последнее обновление'),
      el('table', {className: 'table'}, el('thead', {}, el('tr', {}, ...['Задача', 'Когда по расписанию', 'Последнее обновление', 'Обычно / нагрузка', 'Сервер', ''].map(h => el('th', {}, h)))),
        el('tbody', {}, jobs.map(jobRow))));

    root.replaceChildren(
      el('div', {className: 'bar spread'}, el('h1', {}, 'Календарь EPG'), el('span', {className: 'muted'}, `Время панели: ${d.tz}`),
        el('select', {onchange: e => { st.group = e.target.value; paint(); }}, el('option', {value: ''}, 'Все разделы'), ...groups.map(g => el('option', {value: g, selected: g === st.group}, g))),
        el('label', {className: 'muted'}, 'Все задачи на сервер: ',
          el('select', {onchange: async e => { await api('/calendar/server', 'PUT', {job: '', server: e.target.value}); tell('Сервер выбран для всех задач'); await load(); }},
            ...d.servers.map(s => el('option', {value: s.id, selected: s.id === d.default_server}, s.name + (s.active ? '' : ' (не подключён)'))))),
        action('Обновить', load)),
      el('p', {className: 'muted'}, 'Расписания общие с EPG KIT, внешними EPG, кинозалами и каталогом: правка тут и там — одно и то же. «Император» пока не подключён: выбор сохранится, задачи выполняет «Оператор».'),
      histCard, ...weekTables, lastAll);
  }

  load().catch(e => tell(e.message, true));
  timer = setInterval(() => { if (document.contains(root)) load().catch(() => {}); else clearInterval(timer); }, 30000);
  return {node: root, dispose: () => clearInterval(timer)};
}
