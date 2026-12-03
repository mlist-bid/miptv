const theme = document.querySelector('#theme');

function applyTheme(value) {
  const light = value === 'light';
  document.documentElement.dataset.theme = light ? 'light' : 'dark';
  theme?.setAttribute('aria-pressed', String(light));
}

try { applyTheme(localStorage.getItem('miptv-theme')); }
catch { applyTheme('dark'); }
theme?.addEventListener('click', () => {
  const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  applyTheme(next);
  try { localStorage.setItem('miptv-theme', next); } catch { /* Storage unavailable */ }
});

const menu = document.querySelector('#menu');
const sidebar = document.querySelector('#sidebar');
function toggleMenu(open) {
  sidebar.classList.toggle('is-open', open);
  menu.setAttribute('aria-expanded', String(open));
}

menu?.addEventListener('click', () => toggleMenu(!sidebar.classList.contains('is-open')));
sidebar?.addEventListener('click', event => {
  if (event.target.closest('a')) toggleMenu(false);
});
document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && sidebar?.classList.contains('is-open')) {
    toggleMenu(false);
    menu.focus();
  }
});
document.querySelector('.skip-link')?.addEventListener('click', event => {
  event.preventDefault();
  document.querySelector('#main').focus();
});


// Версия панели, которая реально работает на сервере (если здесь старый номер — обновление не применилось).
fetch('/api/health', {cache: 'no-store'}).then(r => r.json()).then(data => {
  const box = document.querySelector('#version');
  if (box) { box.textContent = 'v' + (data.version || '?'); box.addEventListener('click', () => { location.hash = '#news'; }); }
  const nav = document.querySelector('#nav-version');
  if (nav) nav.textContent = 'v' + (data.version || '?');
}).catch(() => {});



// Сворачиваемые группы меню («Кинозалы», «EPG», «Свои плейлисты», «Сталкер портал», «Приложение»):
// что оператор открыл или закрыл руками — запоминается в браузере; группа с открытой страницей разворачивается сама и не запоминается.
const FOLDS = 'miptv-nav-open';
const folds = () => { try { return JSON.parse(localStorage.getItem(FOLDS) || '{}'); } catch { return {}; } };
export function openGroup(box) {
  if (box && !box.open) { box.dataset.auto = '1'; box.open = true; }
}
document.querySelectorAll('details[data-fold]').forEach(box => {
  const saved = folds()[box.id];
  if (typeof saved === 'boolean') box.open = saved;
  box.addEventListener('toggle', () => {
    if (box.dataset.auto) { delete box.dataset.auto; return; }
    const now = folds();
    now[box.id] = box.open;
    try { localStorage.setItem(FOLDS, JSON.stringify(now)); } catch { /* Storage unavailable */ }
  });
});
