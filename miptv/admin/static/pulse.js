// Шапка: зелёный значок «что сейчас обновляется» и значок «кто онлайн» (IP и раздел панели). Только показ, ничего не меняет.
import {api, el} from './common.js';

const id = (() => {
  try {
    let value = sessionStorage.getItem('miptv-tab');
    if (!value) { value = Math.random().toString(36).slice(2) + Date.now().toString(36); sessionStorage.setItem('miptv-tab', value); }
    return value;
  } catch { return Math.random().toString(36).slice(2); }
})();

const since = t => { const s = Math.max(0, Math.round(Date.now() / 1000 - t)); return s < 90 ? s + ' с' : s < 5400 ? Math.round(s / 60) + ' мин' : Math.round(s / 3600) + ' ч'; };

export function startPulse() {
  const actions = document.querySelector('.topbar-actions');
  if (!actions || actions.querySelector('#busy-chip')) return;
  const busyChip = el('button', {type: 'button', id: 'busy-chip', className: 'pulse-chip busy', hidden: true, 'aria-expanded': 'false', 'aria-controls': 'pulse-pop'});
  const onlineChip = el('button', {type: 'button', id: 'online-chip', className: 'pulse-chip online', 'aria-expanded': 'false', 'aria-controls': 'pulse-pop', title: 'Кто сейчас в панели'}, '● 1');
  const pop = el('div', {id: 'pulse-pop', className: 'pulse-pop', hidden: true, role: 'region', 'aria-label': 'Состояние панели', 'aria-live': 'polite'});
  actions.prepend(busyChip, onlineChip);
  document.querySelector('.topbar').append(pop);
  let open = '', data = {busy: [], online: []};

  function draw() {
    const jobs = data.busy, people = data.online;
    busyChip.hidden = !jobs.length;
    busyChip.textContent = jobs.length ? (jobs.length === 1 ? '⟳ ' + jobs[0].title : '⟳ Обновляется: ' + jobs.length) : '';
    busyChip.title = jobs.map(j => j.title + (j.detail ? ' — ' + j.detail : '')).join('\n');
    onlineChip.textContent = '● ' + (people.length || 1);
    onlineChip.setAttribute('aria-label', 'Сейчас в панели: ' + (people.length || 1));
    onlineChip.classList.toggle('many', people.length > 1);
    busyChip.setAttribute('aria-expanded', String(open === 'busy'));
    onlineChip.setAttribute('aria-expanded', String(open === 'online'));
    pop.hidden = !open;
    if (!open) return;
    if (open === 'busy') {
      pop.replaceChildren(el('strong', {}, 'Сейчас обновляется'), ...(jobs.length ? jobs.map(j => el('div', {className: 'pulse-row'},
        el('b', {}, j.title), j.detail ? el('small', {className: 'muted'}, j.detail) : null,
        j.percent != null ? el('progress', {value: j.percent, max: 100}) : null)) : [el('p', {className: 'muted'}, 'Сейчас ничего не обновляется.')]),
      el('small', {className: 'muted'}, 'Пока что-то обновляется, панель может отвечать медленнее.'));
    } else {
      pop.replaceChildren(el('strong', {}, 'Сейчас в панели: ' + people.length), ...people.map(p => el('div', {className: 'pulse-row'},
        el('b', {}, (p.me ? 'Вы' : 'Другой человек') + ' · ' + (p.ip || 'IP неизвестен')),
        el('small', {className: 'muted'}, (p.title || p.page || 'раздел не определён') + (p.hidden ? ' (вкладка в фоне)' : '') + ' · в панели ' + since(p.since)))),
      people.length > 1 ? el('small', {className: 'muted'}, 'Вы работаете под одним логином вдвоём: смотрите раздел соседа, чтобы не менять одно и то же.') : null);
    }
  }

  const toggle = name => () => { open = open === name ? '' : name; draw(); };
  busyChip.addEventListener('click', toggle('busy'));
  onlineChip.addEventListener('click', toggle('online'));
  document.addEventListener('click', event => { if (open && !event.target.closest('.pulse-chip, .pulse-pop')) { open = ''; draw(); } });
  document.addEventListener('keydown', event => { if (event.key === 'Escape' && open) { open = ''; draw(); } });

  let timer = 0;
  async function beat() {
    const link = document.querySelector('nav a[aria-current=page] span');
    try {
      data = await api('/pulse', 'POST', {client: id, page: location.hash.replace(/^#/, ''), title: (link?.textContent || document.querySelector('h1')?.textContent || '').trim().slice(0, 80), hidden: document.hidden});
      draw();
    } catch { /* панель на секунду недоступна — следующий пульс подхватит */ }
    clearTimeout(timer);
    timer = setTimeout(beat, document.hidden ? 25000 : 5000);
  }
  document.addEventListener('visibilitychange', () => { clearTimeout(timer); beat(); });
  window.addEventListener('hashchange', () => setTimeout(beat, 300));
  beat();
}
