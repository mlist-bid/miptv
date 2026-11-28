import {action, api, bar, card, displayTime, el, table} from './common.js';

const minutes = seconds => seconds >= 3600 ? `${Math.floor(seconds / 3600)} ч ${Math.floor(seconds % 3600 / 60)} мин` : `${Math.max(1, Math.round(seconds / 60))} мин`;
const mark = {problem: '⚠ ', restart: '↻ ', info: ''};

// Журнал и проблемы: что идёт сейчас, поиск по названию фильма или каналу, проблемы за 1–3 суток.
export async function journalView() {
  const channels = await api('/channels');
  const query = el('input', {placeholder: 'Название фильма или текст', maxlength: 100, autocomplete: 'off'});
  const choice = el('select', {}, el('option', {value: ''}, 'Все каналы'), ...channels.map(item => el('option', {value: item.id}, item.name)));
  const period = el('select', {}, el('option', {value: 24}, 'За сутки'), el('option', {value: 48}, 'За 2 суток'), el('option', {value: 72}, 'За 3 суток'));
  const problems = el('input', {type: 'checkbox'});
  const output = el('div', {});
  const summary = el('p', {className: 'muted'});
  async function load() {
    const params = new URLSearchParams({q: query.value, channel_id: choice.value, hours: period.value, problems: problems.checked});
    const rows = await api('/logs/search?' + params);
    const bad = rows.filter(row => row.kind === 'problem').length, restarts = rows.filter(row => row.kind === 'restart').length;
    summary.textContent = `Записей: ${rows.length}. Проблем: ${bad}. Перезапусков (обновление панели, мультиплексор): ${restarts}.`;
    output.replaceChildren(rows.length ? table(['Время', 'Канал', 'Событие'], rows.map(row => [displayTime(row.at), row.name || row.channel, mark[row.kind] + row.message]))
      : el('p', {className: 'muted'}, 'Ничего не найдено.'));
  }
  const live = channels.filter(item => item.state !== 'stopped' || item.current);
  const now = card(el('h2', {}, 'Сейчас в эфире'),
    live.length ? table(['Канал', 'Идёт', 'Осталось', 'Дальше', 'Состояние'], live.map(item => [item.name, item.current || '—',
      item.current ? minutes(item.seconds_left) : '—', item.next || '—', item.error ? '⚠ ' + item.error : item.state]))
      : el('p', {className: 'muted'}, 'Каналы сейчас остановлены.'));
  query.addEventListener('keydown', event => { if (event.key === 'Enter') load(); });
  for (const control of [choice, period, problems]) control.addEventListener('change', load);
  await load();
  return {node: el('div', {className: 'stack'}, el('h1', {}, 'Журнал и проблемы'), now, card(el('h2', {}, 'Поиск по журналу'),
    el('p', {className: 'muted'}, 'Поиск по названию фильма или тексту события, период до 3 суток. ⚠ — проблема (пропуск, зависание, ошибка), ↻ — перезапуск канала (например, после обновления панели): фильм при этом продолжается с того же места.'),
    bar(el('label', {}, 'Поиск: ', query), el('label', {}, 'Канал: ', choice), el('label', {}, 'Период: ', period),
      el('label', {}, problems, ' только проблемы'), action('Найти', load)), summary, output))};
}
