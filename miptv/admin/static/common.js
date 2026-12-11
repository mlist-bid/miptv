let csrf;
let noticeTimer;

export function setCsrf(value) { csrf = value; }

export async function api(path, method = 'GET', body) {
  const headers = {'X-Panel-Page': (location.hash || '#').slice(1, 80)};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  if (method !== 'GET' && csrf) headers['X-CSRF-Token'] = csrf;
  const response = await fetch('/api/admin' + path, {
    method, headers, body: body === undefined ? undefined : JSON.stringify(body), cache: 'no-store',
  });
  if (response.status === 204) return null;
  const result = await response.json();
  if (!response.ok) {
    if (response.status === 401 && path !== '/login') location.assign('/admin/');
    throw new Error(typeof result.detail === 'string' ? result.detail : 'Запрос не выполнен');
  }
  return result;
}

export async function upload(path, file) {
  const headers = {'Content-Type': 'application/octet-stream'};
  if (csrf) headers['X-CSRF-Token'] = csrf;
  const response = await fetch('/api/admin' + path, {method: 'POST', headers, body: file, cache: 'no-store'});
  const result = await response.json();
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Файл не загружен');
  return result;
}

export function el(tag, options = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(options)) {
    if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
    else if (key === 'className' || key === 'value' || key === 'checked' || key === 'disabled') node[key] = value;
    else if (value !== false && value != null) node.setAttribute(key, value === true ? '' : value);
  }
  for (const child of children.flat(Infinity)) {
    if (child !== null && child !== undefined) node.append(child);
  }
  return node;
}

export function tell(message, error = false) {
  const notice = [...document.querySelectorAll('dialog[open] .dialog-notice')].at(-1)
    || document.querySelector('#notice');
  notice.textContent = message;
  notice.dataset.error = error;
  notice.hidden = !message;
  clearTimeout(noticeTimer);
  for (const other of document.querySelectorAll('#notice, .dialog-notice')) {
    if (other !== notice) other.hidden = true;
  }
  if (message) noticeTimer = setTimeout(() => { notice.hidden = true; }, 6500);
}

export function action(text, handler, primary = false, title = '') {
  return el('button', { type: 'button', className: primary ? 'primary' : '', title, onclick: async event => {
    const button = event.currentTarget;
    button.disabled = true;
    try { await handler(); }
    catch (error) { tell(error.message, true); }
    finally { button.disabled = false; }
  } }, text);
}

export function field(label, name, value = '', attrs = {}) {
  const input = el('input', {name, value: value ?? '', ...attrs});
  return el('label', {}, label, input);
}

export function check(label, name, checked) {
  return el('label', {}, el('input', {type: 'checkbox', name, checked: Boolean(checked)}), label);
}

export function select(label, name, options, selected, multiple = false) {
  return el('label', {}, label, el('select', {name, multiple}, options.map(([value, title, ...rest]) =>
    el('option', {value, disabled: Boolean(rest[0]), selected: multiple ? selected.includes(value) : selected === value}, title))));
}

export function form(save, ...children) {
  return el('form', {onsubmit: async event => {
    event.preventDefault();
    const target = event.currentTarget;
    const submit = event.submitter;
    if (submit) submit.disabled = true;
    try { await save(new FormData(target), target); }
    catch (error) { tell(error.message, true); }
    finally { if (submit) submit.disabled = false; }
  }}, children);
}

export function submit(text = 'Сохранить') {
  return el('button', {type: 'submit', className: 'primary'}, text);
}

export function table(headings, rows) {
  return el('div', {className: 'scroll', tabindex: '0', role: 'region', 'aria-label': 'Таблица с прокруткой'}, el('table', {className: 'table'},
    el('thead', {}, el('tr', {}, headings.map(title => el('th', {scope: 'col'}, title)))),
    el('tbody', {}, rows.map(row => el('tr', {}, row.map(value => el('td', {}, value)))))));
}

export const displayTime = seconds => new Date(seconds * 1000).toLocaleString(localStorage.getItem('miptv-lang') === 'uk' ? 'uk-UA' : 'ru-RU', {
  day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit',
});
export const states = {stopped: 'Остановлен', starting: 'Запускается', playing: 'В эфире', error: 'Ошибка'};

export async function copy(text) {
  if (navigator.clipboard) await navigator.clipboard.writeText(text);
  else {
    const input = el('textarea', {readonly: true, value: text});
    document.body.append(input);
    input.select();
    const success = document.execCommand('copy');
    input.remove();
    if (!success) throw new Error('Скопируйте данные вручную');
  }
  tell('Скопировано');
}

export const card = (...nodes) => el('section', {className: 'card stack'}, nodes);
export const bar = (...nodes) => el('div', {className: 'bar'}, nodes);
export const grid = (...nodes) => el('div', {className: 'grid'}, nodes);
