import {action, api, bar, card, el, tell} from './common.js';

const day = value => new Date(value * 1000).toLocaleDateString('ru-RU');

// «Новые фильмы в каталоге»: что добавилось после сканирования, в какие каналы попало само, что ни в один не подошло.
// Отсюда же можно отправить отмеченные фильмы в свой канал (франшизы и т. п.) или создать новый канал.
export function recentFilmsCard() {
  const box = el('div', {className: 'stack'});
  const period = el('select', {}, ...[[7, 'за 7 дней'], [14, 'за 14 дней'], [30, 'за 30 дней'], [90, 'за 90 дней']].map(([value, label]) => el('option', {value}, label)));
  period.value = '14';
  const list = el('div', {className: 'list-box'});
  const summary = el('p', {className: 'muted'});
  const target = el('select', {});
  const nameInput = el('input', {value: 'ShowTime Новинки', maxlength: 120, autocomplete: 'off'});
  const suggest = el('div', {className: 'stack'});
  let films = [];
  const checks = new Map();
  const chosen = () => films.filter(film => checks.get(film.id)?.checked).map(film => film.id);

  const paint = async () => {
    films = await api('/catalog/recent?days=' + period.value);
    const channels = await api('/channels');
    target.replaceChildren(el('option', {value: ''}, 'Выберите канал…'), ...channels.map(item => el('option', {value: item.id}, item.name)));
    checks.clear();
    const free = films.filter(film => !film.channels.length);
    summary.textContent = films.length
      ? `Новых фильмов ${period.options[period.selectedIndex].textContent}: ${films.length}. Сами попали в каналы по правилам: ${films.length - free.length}, ни в один канал не подошли: ${free.length}.`
      : 'За выбранный период новых фильмов нет.';
    list.replaceChildren(...films.map(film => {
      const box = el('input', {type: 'checkbox'});
      checks.set(film.id, box);
      return el('div', {className: 'found-row' + (film.channels.length ? ' found-in' : '')},
        el('label', {}, box, ` ${film.title}${film.year ? ' (' + film.year + ')' : ''}`),
        el('span', {className: 'muted'}, ` · добавлен ${day(film.added)} · ${film.genres || 'без жанра'}${film.rating ? ' · ★ ' + film.rating : ''} · ${film.category}`),
        el('div', {}, film.channels.length ? '→ попал в: ' + film.channels.map(item => item.name).join(', ') : 'в каналы по правилам не попал (или ещё не распределён)'));
    }));
    // Предложения новых каналов: фильмы без канала по основному жанру
    // Фильмы из категорий без своего канала («Кино для взрослых» и т.п.): один канал на всю категорию
    const byCategory = new Map();
    for (const film of free) byCategory.set(film.category, [...(byCategory.get(film.category) || []), film]);
    const lonely = [...byCategory.entries()].filter(([category]) => category && category !== 'Мировое кино');
    const lonelyIds = new Set(lonely.flatMap(([, items]) => items.map(item => item.id)));
    const groups = new Map();
    for (const film of free.filter(item => !lonelyIds.has(item.id))) {
      const genre = (film.genres || 'Разное').split(',')[0].trim();
      groups.set(genre, [...(groups.get(genre) || []), film]);
    }
    const categoryBars = lonely.map(([category, items]) => el('div', {className: 'bar'},
      el('span', {}, `Категория «${category}» без своего канала: ${items.length}`),
      action(`Создать канал «${category} (всё)»`, async () => {
        await api('/channels/preset-category', 'POST', {category});
        tell(`Канал «${category} (всё)» создан. Он не запущен: проверьте и запустите в «ТВ-кинозалах».`);
        await paint();
      })));
    suggest.replaceChildren(...categoryBars, ...(groups.size ? [el('h3', {}, 'Можно создать новые каналы из фильмов, которым не нашлось канала'),
      ...[...groups.entries()].map(([genre, items]) => el('div', {className: 'bar'},
        el('span', {}, `${genre}: ${items.length}`),
        action(`Создать канал «ShowTime ${genre}»`, async () => {
          await api('/franchise/channel', 'POST', {film_ids: items.map(item => item.id), name: 'ShowTime ' + genre, start: false, ordered: true, shuffle: true});
          tell(`Канал «ShowTime ${genre}» создан (${items.length} фильмов, вперемешку). Он не запущен: проверьте и запустите в «ТВ-кинозалах».`);
          await paint();
        })))] : []));
  };

  box.replaceChildren(card(el('h2', {}, 'Новые фильмы в каталоге'),
    el('p', {className: 'muted'}, 'После каждого сканирования (ручного или по расписанию) новые фильмы сами добавляются в каналы, которым они подходят по правилам, и EPG этих каналов пересобирается. Каналы со своим списком и сериалы не меняются — туда добавляете вы.'),
    bar(period, action('Показать', paint), action('Распределить по каналам сейчас', async () => {
      const done = await api('/catalog/recent/distribute?days=' + period.value, 'POST');
      const count = Object.keys(done.channels).length;
      tell(`Фильмов в периоде: ${done.films}. Каналов, куда попали новинки: ${count}. EPG этих каналов пересоберётся.`);
      await paint();
    })), summary, list,
    el('h3', {}, 'Добавить отмеченные в свой канал'),
    bar(target, action('Добавить отмеченное в канал', async () => {
      const ids = chosen();
      if (!ids.length) throw new Error('Отметьте фильмы в списке');
      if (!target.value) throw new Error('Выберите канал');
      await api('/channels/' + encodeURIComponent(target.value) + '/pool', 'POST', {film_ids: ids});
      tell(`Добавлено в канал: ${ids.length}. EPG пересоберётся через 2–3 минуты — потом обновите плейлист в плеере.`);
    }, true)),
    el('div', {className: 'bar'}, nameInput, action('Создать новый канал из отмеченных', async () => {
      const ids = chosen();
      const name = nameInput.value.trim();
      if (!ids.length) throw new Error('Отметьте фильмы в списке');
      if (name.length < 2) throw new Error('Введите название канала');
      await api('/franchise/channel', 'POST', {film_ids: ids, name, start: false, ordered: true, shuffle: true});
      tell(`Канал «${name}» создан (${ids.length} фильмов). Он не запущен.`);
    })), suggest));
  paint().catch(error => tell(error.message, true));
  return box;
}

// «Фильмы вне каналов и несовместимые»: всё, что есть в базе, но не входит ни в один канал, и что отбраковала проверка пригодности.
export function orphanFilmsCard() {
  const box = el('div', {className: 'stack'});
  const category = el('select', {});
  const search = el('input', {placeholder: 'Поиск по названию', maxlength: 120, autocomplete: 'off'});
  const summary = el('p', {className: 'muted'});
  const list = el('div', {className: 'list-box'});
  const target = el('select', {});
  const unsuitable = el('div', {className: 'list-box'});
  const checks = new Map();
  let films = [];
  const label = name => name === '-' ? 'Без категории' : name;
  const paint = async () => {
    const found = await api('/catalog/orphans?limit=500&category=' + encodeURIComponent(category.value) + '&q=' + encodeURIComponent(search.value));
    films = found.films;
    const keep = category.value;
    category.replaceChildren(el('option', {value: ''}, 'Все категории'),
      ...found.categories.map(item => el('option', {value: item.name}, `${label(item.name)} (${item.films})`)));
    category.value = keep;
    const channels = await api('/channels');
    const picked = target.value;
    target.replaceChildren(el('option', {value: ''}, 'Выберите канал…'), ...channels.map(item => el('option', {value: item.id}, item.name)));
    target.value = picked;
    checks.clear();
    summary.textContent = `Фильмов вне каналов: ${found.total}` + (found.total > films.length ? ` (показано ${films.length}, сузьте поиск или категорию)` : '') + '.';
    list.replaceChildren(...films.map(film => {
      const box = el('input', {type: 'checkbox'});
      checks.set(film.id, box);
      return el('div', {className: 'found-row'}, el('label', {}, box, ` ${film.title}${film.year ? ' (' + film.year + ')' : ''}`),
        el('span', {className: 'muted'}, ` · ${film.category || 'без категории'} · ${film.genres || 'без жанра'}${film.rating ? ' · ★ ' + film.rating : ''}`));
    }));
  };
  const chosen = () => films.filter(film => checks.get(film.id)?.checked).map(film => film.id);
  const showUnsuitable = async () => {
    const rows = await api('/catalog/unsuitable');
    unsuitable.replaceChildren(...(rows.length ? rows.map(film => el('div', {className: 'found-row'},
      el('span', {}, `${film.title}${film.year ? ' (' + film.year + ')' : ''}`),
      el('span', {className: 'muted'}, ` · ${film.category || 'без категории'}`))) : [el('p', {className: 'muted'}, 'Несовместимых фильмов нет.')]));
  };
  box.replaceChildren(card(el('h2', {}, 'Фильмы вне каналов'),
    el('p', {className: 'muted'}, 'Все фильмы базы, которые не входят ни в один канал: ни по правилам, ни добавленные вручную. Отметьте нужные и добавьте в любой уже созданный канал (драма, комедия, эротика…).'),
    bar(category, search, action('Показать', paint)), summary, list,
    bar(action('Отметить все показанные', async () => { for (const item of checks.values()) item.checked = true; }),
      action('Снять отметки', async () => { for (const item of checks.values()) item.checked = false; })),
    bar(target, action('Добавить отмеченное в канал', async () => {
      const ids = chosen();
      if (!ids.length) throw new Error('Отметьте фильмы в списке');
      if (!target.value) throw new Error('Выберите канал');
      await api('/channels/' + encodeURIComponent(target.value) + '/pool', 'POST', {film_ids: ids});
      tell(`Добавлено в канал: ${ids.length}. EPG пересоберётся через 2–3 минуты.`);
      await paint();
    }, true)),
    el('h3', {}, 'Несовместимые фильмы'),
    el('p', {className: 'muted'}, 'Проверка пригодности признала их негодными для эфира (формат, кодеки, ошибка файла) — в каналы они не попадают.'),
    bar(action('Показать список несовместимых', showUnsuitable)), unsuitable));
  paint().catch(error => tell(error.message, true));
  return box;
}
