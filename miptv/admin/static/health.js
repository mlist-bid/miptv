// Разделы «Битые фильмы» и «Связь и нагрузка».
import {action, api, bar, card, el, table, tell} from './common.js';

const FULL = {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'};
const stamp = value => value ? new Date(value * 1000).toLocaleString('ru-RU', FULL) : '—';
const hourName = value => new Date(value * 1000).toLocaleString('ru-RU', {day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}).replace(',', '');
const heading = (title, ...actions) => el('div', {className: 'bar spread'}, el('h1', {}, title), bar(...actions));
const num = (value, digits = 1) => value == null ? '—' : Number(value).toFixed(digits);

// ---------- Битые фильмы ----------
export async function brokenView() {
  const data = await api('/broken');
  const films = data.films;
  const active = films.filter(f => f.status !== 'cleared');
  const rows = films.map(f => {
    const cleared = f.status === 'cleared';
    const why = el('div', {className: 'stack'},
      el('strong', {className: cleared ? 'muted' : 'bad'}, f.reason),
      f.minute != null ? el('span', {className: 'muted'}, 'место сбоя: ' + f.minute + '-я минута') : '',
      f.gone ? el('span', {className: 'muted'}, 'фильм уже убран из каталога «Сталкера»') : '',
      el('details', {}, el('summary', {}, 'Последние сбои (' + f.last.length + ')'),
        el('ul', {}, f.last.map(i => el('li', {}, stamp(i.at) + ' · ' + i.channel + ' · ' + i.kind_title
          + (i.minute != null ? ' · ' + i.minute + ' мин' : '') + (i.code != null ? ' · код ' + i.code : '')
          + (i.detail ? ' · ' + i.detail.slice(0, 160) : ''))))));
    const status = f.status === 'manual' ? el('span', {className: 'badge alert'}, 'помечен вручную')
      : cleared ? el('span', {className: 'badge'}, 'возвращён в эфир') : el('span', {className: 'badge alert'}, 'в красном списке');
    const back = action(cleared ? 'Снова не показывать' : 'Вернуть в эфир', async () => {
      await api('/broken/' + f.film_id + (cleared ? '/mark' : '/clear'), 'POST');
      tell(cleared ? 'Фильм снова исключён из эфира' : 'Фильм возвращён в эфир — если опять упадёт, попадёт в список снова');
      location.reload();
    });
    const row = [el('span', {className: cleared ? 'muted' : 'bad'}, f.title), status, why, String(f.incidents),
      stamp(f.last_at), back];
    return row;
  });
  return {node: el('div', {className: 'stack'},
    heading('Битые фильмы', action('Обновить', () => location.reload())),
    el('p', {className: 'muted'}, 'Сюда фильм попадает сам, когда он повторно падает на одном и том же месте, не принимается в эфир, '
      + 'зависает и пропускается или не открывается. Такие фильмы не ставятся в новые расписания и убираются из очереди: канал больше не '
      + 'теряет по 6 минут на заведомо битый файл, а программа (EPG) не уезжает от эфира. «Вернуть в эфир» — если файл починили или '
      + 'заменили; когда он снова упадёт, фильм вернётся в список. Список — по неделе сбоев; весь журнал сбоев хранится 180 дней.'),
    card(el('p', {}, 'В красном списке сейчас: ', el('strong', {className: active.length ? 'bad' : 'ok'}, String(active.length))),
      rows.length ? table(['Фильм', 'Статус', 'Причина', 'Сбоев', 'Последний сбой', ''], rows)
        : el('p', {className: 'empty'}, 'Битых фильмов нет — ни один не падал повторно с момента включения этого раздела.')))};
}

// ---------- Связь и нагрузка ----------
export async function healthView() {
  const days = Number(localStorage.getItem('miptv-health-days') || 3);
  const data = await api('/health?days=' + days);
  const pick = el('select', {});
  for (const d of [1, 3, 7, 14, 30]) pick.append(el('option', {value: String(d), selected: d === days}, d === 1 ? 'сутки' : d + ' дн.'));
  pick.addEventListener('change', () => { localStorage.setItem('miptv-health-days', pick.value); location.reload(); });
  const hours = data.hours.filter(h => h.incidents > 0 || (h.link_lost || 0) > 0 || h.stale_max > 0);
  const detail = el('div', {});
  const rows = hours.map(h => {
    const hot = h.incidents >= 3;
    const open = action('Сбои', async () => {
      const info = await api('/health/hour?at=' + h.hour);
      detail.replaceChildren(card(el('h2', {}, 'Сбои за час ' + hourName(h.hour)), info.incidents.length
        ? el('ul', {}, info.incidents.map(i => el('li', {}, new Date(i.at * 1000).toLocaleTimeString('ru-RU') + ' · ' + i.channel
          + ' · ' + i.kind_title + (i.title ? ' · «' + i.title + '»' : '') + (i.minute != null ? ' · ' + i.minute + ' мин' : '')
          + (i.code != null ? ' · код ' + i.code : '')))) : el('p', {className: 'empty'}, 'В этот час сбоев не записано')));
      detail.scrollIntoView({block: 'nearest'});
    });
    return [el('div', {className: 'stack nowrap'}, el('span', {className: hot ? 'bad' : ''}, hourName(h.hour)), open),
      el('span', {className: hot ? 'bad' : ''}, String(h.incidents)), String(h.mux),
      num(h.load_avg) + ' / ' + num(h.load_max), h.idle_min == null ? '—' : num(h.idle_min, 0) + '%',
      h.wait_max == null ? '—' : num(h.wait_max, 0) + '%', h.steal_max == null ? '—' : num(h.steal_max, 0) + '%',
      h.samples ? el('span', {}, h.link_lost ? el('span', {className: 'bad'}, 'потерь связи: ' + h.link_lost + ' · ') : '',
        num(h.link_avg, 0) + ' / ' + num(h.link_max, 0) + ' мс') : 'нет замеров',
      h.stale_max ? el('span', {className: 'bad'}, String(h.stale_max)) : '0',
      h.lag_max >= 20 ? el('span', {className: 'bad'}, num(h.lag_max, 0) + ' с') : h.samples ? 'нет' : '—'];
  });
  return {node: el('div', {className: 'stack'},
    heading('Связь и нагрузка', el('label', {}, 'Период: ', pick), action('Обновить', () => location.reload())),
    el('p', {className: 'muted'}, 'Раз в 30 секунд панель записывает нагрузку «Оператора», свободный процессор, ожидание диска, время, которое забирает хостер, '
      + 'и скорость соединения со «Сталкером»; рядом — сколько сбоев было в этот час. Так видно, из-за чего падают каналы по ночам: из-за связи между серверами, '
      + 'из-за перегрузки или из-за самих файлов. Замеры хранятся 30 суток. Ничего на серверах это не меняет.'),
    card(el('p', {}, el('strong', {}, 'Вывод: '), data.verdict), el('p', {className: 'muted'}, 'Замеров в базе: ' + data.total)),
    card(rows.length ? table(['Час', 'Сбоев', 'из них обрыв мультиплексора', 'Нагрузка средняя / макс.', 'Процессор свободен (мин.)',
      'Ожидание диска (макс.)', 'Забирает хостер (макс.)', 'Связь со «Сталкером»', 'Каналов стоит (макс.)', 'Замирание «Оператора» (макс.)'], rows)
      : el('p', {className: 'empty'}, 'За выбранный период сбоев и потерь связи нет (или замеры только начались).')),
    detail)};
}
