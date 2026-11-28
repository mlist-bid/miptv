// Переключатель языка интерфейса: русский (основной) и украинский. Переводит текст на лету по словарю uk.json.
let lang = 'ru';
try { lang = localStorage.getItem('miptv-lang') === 'uk' ? 'uk' : 'ru'; } catch { /* Storage unavailable */ }
document.documentElement.lang = lang;

const button = document.querySelector('#lang');
if (button) {
  button.textContent = lang === 'uk' ? 'UA' : 'RU';
  button.addEventListener('click', () => {
    try { localStorage.setItem('miptv-lang', lang === 'uk' ? 'ru' : 'uk'); } catch { /* Storage unavailable */ }
    location.reload();
  });
}

if (lang === 'uk') {
  const base = new URL(import.meta.url);
  const dictionary = await fetch(new URL('uk.json', base)).then(response => response.json()).catch(() => null);
  if (dictionary) start(dictionary);
}

function start({exact, fragments}) {
  const skip = new Set(['TEXTAREA', 'PRE', 'CODE', 'SCRIPT', 'STYLE']);
  const escape = text => text.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  const rules = Object.entries(fragments).sort((a, b) => b[0].length - a[0].length).map(([ru, uk]) => [
    new RegExp((/^[А-Яа-яЁё]/.test(ru) ? '(?<![А-Яа-яЁё])' : '') + escape(ru) + (/[А-Яа-яЁё]$/.test(ru) ? '(?![А-Яа-яЁё])' : ''), 'g'), uk]);
  const cache = new Map();
  function translate(text) {
    if (!/[А-Яа-яЁё]/.test(text)) return text;
    if (cache.has(text)) return cache.get(text);
    const trimmed = text.trim();
    let result;
    if (exact[trimmed]) result = text.replace(trimmed, exact[trimmed]);
    else {
      result = text;
      for (const [pattern, uk] of rules) result = result.replace(pattern, uk);
    }
    cache.set(text, result);
    return result;
  }
  function node(target) {
    if (target.nodeType === Node.TEXT_NODE) {
      if (target.parentElement && skip.has(target.parentElement.tagName)) return;
      const changed = translate(target.nodeValue);
      if (changed !== target.nodeValue) target.nodeValue = changed;
    } else if (target.nodeType === Node.ELEMENT_NODE && !skip.has(target.tagName)) {
      for (const name of ['placeholder', 'aria-label', 'title']) {
        const value = target.getAttribute(name);
        if (value) {
          const changed = translate(value);
          if (changed !== value) target.setAttribute(name, changed);
        }
      }
      target.childNodes.forEach(node);
    }
  }
  const observer = new MutationObserver(records => {
    for (const record of records) {
      if (record.type === 'characterData') node(record.target);
      else if (record.type === 'attributes') node(record.target);
      else record.addedNodes.forEach(node);
    }
  });
  const run = () => {
    document.title = translate(document.title);
    node(document.body);
    observer.observe(document.body, {childList: true, subtree: true, characterData: true,
      attributes: true, attributeFilter: ['placeholder', 'aria-label', 'title']});
  };
  if (document.body) run(); else document.addEventListener('DOMContentLoaded', run);
}
