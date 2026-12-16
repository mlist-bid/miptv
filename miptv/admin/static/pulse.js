// Шапка: зелёный значок «что сейчас обновляется» и значок «кто онлайн» (IP и раздел панели). Только показ, ничего не меняет.
import {api, el} from './common.js';

const id = (() => {
  try {
    let value = sessionStorage.getItem('miptv-tab');
    if (!value) { value = Math.random().toString(36).slice(2) + Date.now().toString(36); sessionStorage.setItem('miptv-tab', value); }
    return value;
  } catch { return Math.random().toString(36).slice(2); }
})();

const browserId = (() => {   // общий для всех вкладок одного браузера: так вкладки одного человека склеиваются в одну строку
  try {
    let value = localStorage.getItem('miptv-browser');
    if (!value) { value = Math.random().toString(36).slice(2) + Date.now().toString(36); localStorage.setItem('miptv-browser', value); }
    return value;
  } catch { return id; }
})();

const since = t => { const s = Math.max(0, Math.round(Date.now() / 1000 - t)); return s < 90 ? s + ' с' : s < 5400 ? Math.round(s / 60) + ' мин' : Math.round(s / 3600) + ' ч'; };

export function startPulse() {
  const actions = document.querySelector('.topbar-actions');
  if (!actions || actions.querySelector('#busy-chip')) return;
  const busyChip = el('button', {type: 'button', id: 'busy-chip', className: 'pulse-chip busy', hidden: true, 'aria-expanded': 'false', 'aria-controls': 'pulse-pop'});
  const onlineChip = el('button', {type: 'button', id: 'online-chip', className: 'pulse-chip online', 'aria-expanded': 'false', 'aria-controls': 'pulse-pop', title: 'Кто сейчас в панели'}, '● 1');
  const pop = el('div', {id: 'pulse-pop', className: 'pulse-pop', hidden: true, role: 'region', 'aria-label': 'Состояние панели', 'aria-live': 'polite'});
  const loadChip = el('button', {type: 'button', id: 'load-chip', className: 'pulse-chip load', 'aria-expanded': 'false', 'aria-controls': 'pulse-pop', title: 'Нагрузка сервера: процессор и сеть'}, '⚙ …');
  actions.prepend(loadChip, busyChip, onlineChip);
  let draft = '';
  const origTitle = document.title;
  document.querySelector('.topbar').append(pop);
  let open = '', data = {busy: [], online: [], load: null, inbox: [], sent: []}, composeTo = '';

  const level = pct => pct == null ? '' : pct >= 85 ? 'bad' : pct >= 60 ? 'warn' : 'good';
  const meter = (label, pct, text) => el('div', {className: 'pulse-row'}, el('b', {}, label), el('progress', {value: pct ?? 0, max: 100, className: level(pct)}), el('small', {className: 'muted'}, text));
  const mbit = v => v == null ? '—' : v.toLocaleString('ru-RU', {maximumFractionDigits: 1}) + ' Мбит/с';

  function drawLoad() {
    const l = data.load;
    if (!l || l.cpu_pct == null) { loadChip.hidden = !l; loadChip.textContent = '⚙ …'; return; }
    loadChip.hidden = false;
    loadChip.textContent = '⚙ ' + Math.round(l.cpu_pct) + '% · ↓' + Math.round(l.rx_mbit) + ' ↑' + Math.round(l.tx_mbit) + ' Мбит/с';
    loadChip.className = 'pulse-chip load ' + level(Math.max(l.cpu_pct, l.mem_pct || 0));
  }

  function loadPop() {
    const l = data.load;
    if (!l) return [el('p', {className: 'muted'}, 'Нет данных о нагрузке.')];
    const downFree = l.down_cap_mbit ? Math.max(0, l.down_cap_mbit - (l.rx_mbit || 0)) : null, upFree = l.up_cap_mbit ? Math.max(0, l.up_cap_mbit - (l.tx_mbit || 0)) : null;
    return [el('strong', {}, 'Нагрузка панели оператора'),
      meter('Процессор', l.cpu_pct, (l.cpu_pct ?? '—') + '% из 100% (' + l.cores + ' ядра) · нагрузка за минуту ' + l.load1 + (l.load1 > l.cores * 1.5 ? ' — выше числа ядер: каналы могут зависать' : '')),
      meter('Память', l.mem_pct, (l.mem_pct ?? '—') + '% занято, свободно ' + (l.mem_free_mb ?? '—') + ' МБ'),
      el('div', {className: 'pulse-row'}, el('b', {}, 'Сеть'),
        el('small', {}, 'Скачивание: занято ' + mbit(l.rx_mbit) + (downFree != null ? ', свободно ' + mbit(downFree) + ' из ' + mbit(l.down_cap_mbit) : '')),
        el('small', {}, 'Отдача: занято ' + mbit(l.tx_mbit) + (upFree != null ? ', свободно ' + mbit(upFree) + ' из ' + mbit(l.up_cap_mbit) : '')),
        l.down_cap_mbit ? null : el('small', {className: 'muted'}, 'Ёмкость канала не замерена: панель → EPG → Настройки EPG → «Замерить скорость».')),
      meter('Диск', l.disk_pct, (l.disk_pct ?? '—') + '% занято, свободно ' + (l.disk_free_gb ?? '—') + ' ГБ'),
      el('small', {className: 'muted'}, 'Сбору EPG разрешено не больше ' + l.epg_cpu_cap + '% одного ядра (меняется в EPG → Настройки EPG).')];
  }

  // статус для отправителя: на скольких вкладках получателя сообщение показано и закрыто ли оно кнопкой «Прочитал»
  const tabsWord = n => n + (n % 10 === 1 && n % 100 !== 11 ? ' вкладке' : ' вкладках');
  function sentStatus(m) {
    if (m.seen_at) return '✓✓ прочитано в ' + new Date(m.seen_at * 1000).toLocaleTimeString('ru-RU') + ' (нажали «Прочитал»)';
    if (m.shown) return '✓ увидели на ' + tabsWord(m.shown) + ' из ' + m.tabs + ', ещё не закрыли';
    return 'отправлено на ' + tabsWord(m.tabs) + ', на экране ещё не показано';
  }

  // Звук нового сообщения (как в мессенджерах): два тона, повторяется, пока сообщение не закрыто. Браузер разрешает звук
  // только после первого клика на странице — поэтому слушаем первый клик/клавишу и «будим» звук заранее.
  let audio = null, chimeTimer = 0, chimes = 0;
  const wake = () => {
    try { audio = audio || new (window.AudioContext || window.webkitAudioContext)(); if (audio.state === 'suspended') audio.resume(); } catch { /* звука нет */ }
  };
  ['pointerdown', 'keydown', 'touchstart'].forEach(ev => document.addEventListener(ev, wake, {passive: true}));
  function chime() {
    wake();
    if (!audio || audio.state !== 'running') return false;
    const t0 = audio.currentTime;
    [[880, 0], [1320, 0.18], [1760, 0.36]].forEach(([freq, at]) => {
      const osc = audio.createOscillator(), gain = audio.createGain();
      osc.type = 'sine'; osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, t0 + at); gain.gain.exponentialRampToValueAtTime(0.35, t0 + at + 0.02); gain.gain.exponentialRampToValueAtTime(0.0001, t0 + at + 0.5);
      osc.connect(gain).connect(audio.destination); osc.start(t0 + at); osc.stop(t0 + at + 0.55);
    });
    return true;
  }
  function startAlert() {
    stopAlert(); chimes = 0;
    const tick = () => { chime(); if (++chimes >= 8) stopAlert(); };
    tick(); chimeTimer = setInterval(tick, 7000);
  }
  function stopAlert() { clearInterval(chimeTimer); chimeTimer = 0; }

  async function sendMessage(to, text) {
    try { await api('/admin-message', 'POST', {client: id, to, text}); composeTo = ''; draft = ''; beat(); }
    catch (e) { alert(e.message); }
  }

  function inboxOverlay() {
    let box = document.getElementById('pulse-inbox');
    const msg = data.inbox?.[0];
    if (!msg) { box?.remove(); stopAlert(); if (document.title.startsWith('✉')) document.title = origTitle; return; }
    if (box?.dataset.id === String(msg.id)) return;
    box?.remove();
    const done = el('button', {type: 'button', className: 'primary'}, 'Прочитал');
    box = el('div', {id: 'pulse-inbox', className: 'pulse-inbox', role: 'alertdialog', 'aria-modal': 'true', 'aria-label': 'Сообщение от администратора', 'data-id': String(msg.id)},
      el('div', {className: 'pulse-inbox-card'}, el('h2', {}, 'Сообщение от ' + msg.who), el('p', {className: 'pulse-inbox-text'}, msg.text), done));
    done.addEventListener('click', async () => { box.remove(); stopAlert(); document.title = origTitle; try { await api('/admin-message/seen', 'POST', {client: id, id: msg.id}); } catch { /* повторим на следующем пульсе */ } beat(); });
    document.body.append(box);
    done.focus();
    document.title = '✉ Новое сообщение — miptv';
    startAlert();
    api('/admin-message/shown', 'POST', {client: id, id: msg.id}).catch(() => { /* отметим при следующем показе */ });
  }

  function draw() {
    const jobs = data.busy, people = data.online;
    drawLoad();
    inboxOverlay();
    busyChip.hidden = !jobs.length;
    busyChip.textContent = jobs.length ? (jobs.length === 1 ? '⟳ ' + jobs[0].title : '⟳ Обновляется: ' + jobs.length) : '';
    busyChip.title = jobs.map(j => j.title + (j.detail ? ' — ' + j.detail : '')).join('\n');
    onlineChip.textContent = '● ' + (people.length || 1);
    onlineChip.setAttribute('aria-label', 'Сейчас в панели: ' + (people.length || 1));
    onlineChip.classList.toggle('many', people.length > 1);
    loadChip.setAttribute('aria-expanded', String(open === 'load'));
    busyChip.setAttribute('aria-expanded', String(open === 'busy'));
    onlineChip.setAttribute('aria-expanded', String(open === 'online'));
    if (open === 'online' && composeTo && pop.contains(document.activeElement) && document.activeElement.tagName === 'TEXTAREA') return;  // не сбивать набор текста
    pop.hidden = !open;
    if (!open) return;
    if (open === 'load') {
      pop.replaceChildren(...loadPop());
    } else if (open === 'busy') {
      pop.replaceChildren(el('strong', {}, 'Сейчас обновляется'), ...(jobs.length ? jobs.map(j => el('div', {className: 'pulse-row'},
        el('b', {}, j.title), j.detail ? el('small', {className: 'muted'}, j.detail) : null,
        j.percent != null ? el('progress', {value: j.percent, max: 100}) : null,
        j.hint ? el('small', {className: 'muted'}, j.hint) : null,
        j.page ? (() => { const a = el('a', {className: 'button', href: '/admin/' + j.page}, 'Открыть, где это идёт →'); a.addEventListener('click', () => { open = ''; draw(); }); return a; })() : null)) : [el('p', {className: 'muted'}, 'Сейчас ничего не обновляется.')]),
      el('small', {className: 'muted'}, 'Пока что-то обновляется, панель может отвечать медленнее.'));
    } else {
      pop.replaceChildren(el('strong', {}, 'Сейчас в панели: ' + people.length), ...people.map(p => el('div', {className: 'pulse-row'},
        el('b', {}, (p.me ? 'Вы' : 'Другой человек') + ' · ' + (p.ip || 'IP неизвестен')),
        el('small', {className: 'muted'}, (p.title || p.page || 'раздел не определён') + (p.hidden ? ' (вкладка в фоне)' : '') + (p.tabs > 1 ? ' · вкладок: ' + p.tabs : '') + ' · в панели ' + since(p.since)),
        p.me ? null : (composeTo === p.client ? (() => {
          const area = el('textarea', {rows: '3', maxlength: '500', 'aria-label': 'Сообщение', placeholder: 'Что передать этому человеку? Сообщение появится на всех его открытых вкладках со звуком.'}, draft);
          area.addEventListener('input', () => { draft = area.value; });
          const send = el('button', {type: 'button', className: 'primary'}, 'Отправить');
          send.addEventListener('click', () => draft.trim() && sendMessage(p.client, draft.trim()));
          setTimeout(() => area.focus(), 0);
          return el('div', {className: 'pulse-compose'}, area, send);
        })() : (() => { const b = el('button', {type: 'button'}, 'Отправить сообщение'); b.addEventListener('click', () => { composeTo = p.client; draw(); }); return b; })()))),
      ...(data.sent?.length ? [el('strong', {}, 'Ваши сообщения'), ...data.sent.map(m => el('small', {className: m.seen_at ? 'ok' : 'muted'}, '«' + m.text.slice(0, 60) + '» — ' + sentStatus(m)))] : []),
      ...(people.length > 1 ? [el('small', {className: 'muted'}, 'Вы работаете под одним логином вдвоём: смотрите раздел соседа, чтобы не менять одно и то же.')] : []));
    }
  }

  const toggle = name => () => { open = open === name ? '' : name; draw(); };
  busyChip.addEventListener('click', toggle('busy'));
  loadChip.addEventListener('click', toggle('load'));
  onlineChip.addEventListener('click', toggle('online'));
  document.addEventListener('click', event => { if (open && !event.target.closest('.pulse-chip, .pulse-pop')) { open = ''; draw(); } });
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && open) { open = ''; draw(); } });

  let timer = 0;
  async function beat() {
    const link = document.querySelector('nav a[aria-current=page] span');
    try {
      if (open === 'online' && composeTo) { clearTimeout(timer); timer = setTimeout(beat, 5000); }
      data = await api('/pulse', 'POST', {client: id, browser: browserId, page: location.hash.replace(/^#/, ''), title: (link?.textContent || document.querySelector('h1')?.textContent || '').trim().slice(0, 80), hidden: document.hidden});
      draw();
    } catch { /* панель на секунду недоступна — следующий пульс подхватит */ }
    clearTimeout(timer);
    timer = setTimeout(beat, document.hidden ? 25000 : 5000);
  }
  document.addEventListener('visibilitychange', () => { clearTimeout(timer); beat(); });
  window.addEventListener('hashchange', () => setTimeout(beat, 300));
  beat();
}
