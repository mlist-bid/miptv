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
  if (box) box.textContent = 'v' + (data.version || '?');
}).catch(() => {});

