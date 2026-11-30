import {action, api, bar, card, el, form, submit, table, tell} from './common.js';
import {epgImportBox, listChannelBox} from './epgimport.js';

const plural = (n, one, few, many) => {
  const mod10 = n % 10, mod100 = n % 100;
  return mod10 === 1 && mod100 !== 11 ? one : mod10 >= 2 && mod10 <= 4 && (mod100 < 10 || mod100 >= 20) ? few : many;
};

const seasonsLine = show => [show.years, `${show.seasons.length} ${plural(show.seasons.length, 'сезон', 'сезона', 'сезонов')}`,
  `${show.episodes} ${plural(show.episodes, 'серия', 'серии', 'серий')}`].filter(Boolean).join(' · ');

// Поиск на портале: найденные сериалы показываются списком, у каждого можно отметить «брать» и сезоны.
// Одним нажатием берётся всё отмеченное — заново искать для каждого сериала не нужно.
// toolbar(take) возвращает кнопки над результатами; take() отдаёт строки [{base,title,item_id,season,episodes,year}] отмеченных сезонов.
function seriesSearch({toolbar}) {
  const results = el('div', {className: 'stack'});
  const query = el('input', {name: 'q', placeholder: 'Например: ходячие', maxlength: 100, autocomplete: 'off', required: true});
  let cards = [];  // [{show, take, boxes:[{season, input}]}]
  const take = () => cards.filter(card_ => card_.take.checked).flatMap(({show, boxes}) => boxes.filter(box => box.input.checked).map(({season}) => ({
    base: show.base, title: show.title, item_id: season.item_id, season: season.season, episodes: season.episodes, year: season.year || '', name: season.name})));
  const showCard = show => {
    const take_ = el('input', {type: 'checkbox', checked: true});
    const boxes = show.seasons.map(season => ({season, input: el('input', {type: 'checkbox', checked: true})}));
    const dim = () => { for (const box of boxes) box.input.disabled = !take_.checked; };
    take_.addEventListener('change', dim);
    const item = card(
      el('h2', {}, el('label', {}, take_, ' ' + show.title)), el('p', {className: 'muted'}, seasonsLine(show)),
      show.channel ? el('p', {}, 'Канал уже есть: ', el('a', {href: '#channel/' + encodeURIComponent(show.channel.id)}, show.channel.name)) : null,
      el('div', {className: 'stack'}, boxes.map(({season, input}) => el('label', {}, input,
        ` Сезон ${season.season} · ${season.episodes} ${plural(season.episodes, 'серия', 'серии', 'серий')}${season.year ? ' · ' + season.year : ''}`))));
    cards.push({show, take: take_, boxes});
    return item;
  };
  const setAll = on => { for (const c of cards) { c.take.checked = on; for (const box of c.boxes) { box.input.checked = on; box.input.disabled = !on; } } };
  const form_ = form(async data => {
    const q = String(data.get('q') || '').trim();
    results.replaceChildren(el('p', {className: 'muted', role: 'status'}, 'Ищу на портале…'));
    cards = [];
    try {
      const found = await api('/series/search?q=' + encodeURIComponent(q));
      if (!found.length) { results.replaceChildren(el('p', {className: 'empty'}, 'Сериалов с таким названием на портале нет. Для обычных фильмов есть «Каталог фильмов».')); return; }
      const nodes = found.map(showCard);
      results.replaceChildren(
        card(el('p', {}, `Найдено сериалов: ${found.length}. Отметьте нужные (по умолчанию отмечено всё) и добавьте одним нажатием — искать заново не нужно.`),
          bar(action('Отметить все', () => setAll(true)), action('Снять все', () => setAll(false)), ...toolbar(take, () => results.replaceChildren()))),
        ...nodes);
    } catch (error) { results.replaceChildren(); throw error; }
  }, el('label', {}, 'Название сериала или мультсериала', query), submit('Найти на портале'));
  return {form: form_, results, query};
}

const BASKET = 'miptv.series.list2';
const yearOf = row => parseInt(row.year, 10) || 9999;

// Каналы из сериалов: ищем («ходячие»), отмечаем всё нужное, добавляем одним нажатием в список «Порядок эфира»,
// расставляем порядок (стрелки, номер или «по году»), создаём один канал. Серии идут в этом порядке и по кругу.
export async function seriesView() {
  let rows = [];  // порядок эфира: по одному сезону в строке
  try { rows = JSON.parse(localStorage.getItem(BASKET) || '[]'); } catch (error) { rows = []; }
  const listBox = el('div', {className: 'stack'});
  let channels = [], lastTarget = '';

  const remember = () => { try { localStorage.setItem(BASKET, JSON.stringify(rows)); } catch (error) { /* хранилище недоступно */ } };
  // Закреплённые строки стоят на своих местах: стрелки, номер и «по году» двигают только незакреплённые.
  const freeSlots = () => rows.map((row, index) => row.pinned ? -1 : index).filter(index => index >= 0);
  const refill = free => { const slots = freeSlots(); const next = rows.slice(); slots.forEach((slot, i) => { next[slot] = free[i]; }); rows = next; };
  const move = (from, to) => {  // to — желаемый номер (с нуля) в общем списке; занятое закреплённым место пропускается
    const slots = freeSlots(), free = slots.map(slot => rows[slot]);
    const at = slots.indexOf(from);
    if (at < 0) return;
    let target = slots.findIndex(slot => slot >= to);
    if (target < 0) target = slots.length - 1;
    free.splice(target, 0, free.splice(at, 1)[0]);
    refill(free);
    paint();
  };
  const step = (from, delta) => {
    const slots = freeSlots(), at = slots.indexOf(from), next = slots[at + delta];
    if (next === undefined) return;
    const free = slots.map(slot => rows[slot]);
    free.splice(at + delta, 0, free.splice(at, 1)[0]);
    refill(free);
    paint();
  };
  const isFilm = row => row.kind === 'film';
  const seasonRows = () => rows.filter(row => !isFilm(row));
  const rowLabel = row => isFilm(row) ? `🎬 Фильм: ${row.title}${row.year ? ' · ' + row.year : ''}${row.minutes ? ' · ' + Math.round(row.minutes) + ' мин' : ''}` : `${row.title} · сезон ${row.season}${row.year ? ' · ' + row.year : ''} · ${row.episodes} ${plural(row.episodes, 'серия', 'серии', 'серий')}`;

  function paint() {
    remember();
    if (!rows.length) { listBox.replaceChildren(); return; }
    const NEW = '__new__';
    const choose = el('select', {name: 'channel'}, el('option', {value: NEW}, '+ Новый канал'),
      ...channels.map(item => el('option', {value: item.id}, `${item.name} (${item.shows.join(', ')})`)));
    const fresh = el('input', {name: 'name', value: rows[0].title.split(':')[0], maxlength: 120, autocomplete: 'off'});
    const freshLabel = el('label', {}, 'Название нового канала', fresh);
    choose.addEventListener('change', () => { freshLabel.hidden = choose.value !== NEW; });
    const start = el('input', {type: 'checkbox', checked: true});
    const note = el('p', {className: 'muted'});
    const years = rows.map(yearOf).filter(y => y < 9999);
    const showsCount = new Set(seasonRows().map(row => row.base)).size;
    const make = action(`Создать канал / добавить в канал (сезонов: ${seasonRows().length}, фильмов: ${rows.filter(isFilm).length})`, async () => {
      if (!seasonRows().length) throw new Error('Добавьте хотя бы один сезон сериала: фильмы вставляются между сезонами');
      const bases = [...new Set(seasonRows().map(row => row.base))];
      let target = lastTarget || (choose.value === NEW ? '' : choose.value);
      const append = !lastTarget && choose.value !== NEW;
      for (const [index, base] of bases.entries()) {
        const mine = seasonRows().filter(row => row.base === base);
        note.textContent = `Добавляю «${mine[0].title}» (${index + 1} из ${bases.length})… до минуты на сериал, портал не торопим`;
        try {
          const done = await api('/series/channel', 'POST', {base, item_ids: mine.map(row => row.item_id), name: fresh.value, start: false, channel_id: target});
          target = done.id; lastTarget = append ? '' : done.id;
        } catch (error) {
          throw new Error(`«${mine[0].title}»: ${error.message}. Нажмите кнопку ещё раз — уже добавленное повторно не задвоится.`);
        }
      }
      note.textContent = 'Расставляю порядок сезонов…';
      await api('/series/channel/' + encodeURIComponent(target) + '/order', 'POST',
        {order: seasonRows().map(row => ['Сериал: ' + row.title, row.season]), append, start: start.checked});
      if (rows.some(isFilm)) {
        note.textContent = 'Ставлю фильмы между сезонами…';
        await api('/series/channel/' + encodeURIComponent(target) + '/films', 'POST',
          {items: rows.map(row => isFilm(row) ? {film: row.film_id} : {season: ['Сериал: ' + row.title, row.season]})});
      }
      rows = []; lastTarget = ''; paint();
      tell('Готово: сезоны идут в выбранном порядке и по кругу. EPG обновится сам.');
      listBox.append(el('p', {}, '✔ Канал готов: ', el('a', {href: '#channel/' + encodeURIComponent(target)}, 'открыть канал')));
      api('/series/channels').then(found => { channels = found; }).catch(() => {});
    }, true);
    const byYear = action('Упорядочить по году выхода (кроме закреплённых)', () => {
      const free = freeSlots().map(slot => rows[slot]).map((row, i) => [row, i]).sort((a, b) => yearOf(a[0]) - yearOf(b[0]) || a[1] - b[1]).map(x => x[0]);
      refill(free); paint();
    });
    const clear = action('Очистить список', () => { rows = []; paint(); });
    const pinAll = action('Закрепить все', () => { rows.forEach(row => { row.pinned = true; }); paint(); });
    const unpinAll = action('Открепить все', () => { rows.forEach(row => { row.pinned = false; }); paint(); });
    const lines = rows.map((row, index) => {
      const number = el('input', {type: 'number', min: 1, max: rows.length, value: index + 1, 'aria-label': 'Номер в эфире', disabled: !!row.pinned});
      number.addEventListener('change', () => move(index, (parseInt(number.value, 10) || index + 1) - 1));
      const up = action('↑', () => step(index, -1)), down = action('↓', () => step(index, 1));
      up.disabled = down.disabled = !!row.pinned;
      const pin = action(row.pinned ? '✔ Закреплено' : 'Закрепить', () => { row.pinned = !row.pinned; paint(); });
      pin.title = row.pinned ? 'Нажмите, чтобы открепить и снова двигать' : 'Закрепить на этом месте: строка не сдвинется, пока не открепите';
      const line = el('div', {className: 'order-row' + (row.pinned ? ' pinned' : '')},
        number, el('span', {}, (row.pinned ? '✔ ' : '') + rowLabel(row)), up, down, pin, action('Убрать', () => { rows.splice(index, 1); paint(); }));
      if (row.pinned) pin.classList.add('pin-on');
      return line;
    });
    listBox.replaceChildren(card(
      el('h3', {}, 'Порядок эфира'),
      el('p', {className: 'muted'}, `Сериалов: ${showsCount}, сезонов: ${seasonRows().length}, фильмов: ${rows.filter(isFilm).length}, серий: ${seasonRows().reduce((n, row) => n + row.episodes, 0)}` +
        (years.length ? `, годы ${Math.min(...years)}–${Math.max(...years)}` : '') + `, закреплено: ${rows.filter(row => row.pinned).length}.`),
      el('p', {className: 'muted'}, 'Поставьте строку на нужное место (номер или стрелки) и нажмите «Закрепить»: она станет зелёной и останется на месте, пока не открепите. Незакреплённые двигаются вокруг неё. Так всё и пойдёт в эфире.'),
      bar(byYear, pinAll, unpinAll, clear), el('div', {className: 'stack'}, lines),
      el('label', {}, 'В какой канал добавить', choose), freshLabel, el('label', {}, start, ' Сразу запустить канал'), bar(make), note));
  }

  const found = seriesSearch({
    toolbar: (take, clearResults) => [action('Добавить отмеченное в порядок эфира', () => {
      const add = take();
      if (!add.length) throw new Error('Ничего не отмечено');
      for (const row of add) {
        const index = rows.findIndex(x => x.item_id === row.item_id);
        if (index >= 0) rows[index] = row; else rows.push(row);
      }
      paint();
      tell(`Добавлено сезонов: ${add.length}. Ниже — «Порядок эфира». Можно искать следующий сериал.`);
    }, true)]});
  const filmQuery = el('input', {type: 'search', placeholder: 'Название фильма (например, «Побег»)', maxlength: 100, autocomplete: 'off'});
  const filmOut = el('div', {className: 'stack'});
  const findFilm = async () => {
    const text = filmQuery.value.trim();
    if (text.length < 2) throw new Error('Введите хотя бы 2 буквы названия');
    const answer = await api('/franchise/search?q=' + encodeURIComponent(text));
    filmOut.replaceChildren(...(answer.films.length ? answer.films.slice(0, 40).map(film => el('div', {className: 'bar found-row'},
      el('span', {}, `${film.year || '—'} · ${film.title}${film.minutes ? ' · ' + Math.round(film.minutes) + ' мин' : ''}`),
      action('Добавить в порядок эфира', () => {
        if (rows.some(row => isFilm(row) && row.film_id === film.id)) throw new Error('Этот фильм уже в списке');
        rows.push({kind: 'film', film_id: film.id, item_id: 'film' + film.id, title: film.title, year: film.year || '', minutes: film.minutes, episodes: 0, season: 0, base: ''});
        paint();
        tell(`«${film.title}» добавлен в порядок эфира. Поставьте его на нужное место: номер или стрелки.`);
      }))) : [el('p', {className: 'muted'}, 'В каталоге не нашлось. Попробуйте другое слово.')]));
  };
  filmQuery.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); findFilm().catch(error => tell(error.message, true)); } });
  const filmCard = card(el('h2', {}, 'Фильмы к сериалу'),
    el('p', {className: 'muted'}, 'Нужен фильм между сезонами или после последнего (например, «Побег» и его финальный фильм)? Найдите его здесь и добавьте в «Порядок эфира», затем поставьте на нужное место.'),
    bar(filmQuery, action('Найти фильм в каталоге', findFilm, true)), filmOut);
  paint();
  api('/series/channels').then(list => { channels = list; paint(); }).catch(() => {});

  return {node: el('div', {className: 'stack'}, el('h1', {}, 'Каналы из сериалов'),
    card(el('p', {}, 'Как это работает: 1) введите часть названия («ходячие») и нажмите «Найти на портале» — покажутся все подходящие сериалы; ' +
      '2) оставьте отмеченным нужное (можно снять сериал или отдельные сезоны) и нажмите «Добавить отмеченное в порядок эфира»; ' +
      '3) ниже в «Порядке эфира» расставьте сезоны по порядку (номер, стрелки или «по году выхода»); 4) создайте один канал. ' +
      'Серии идут по порядку сезонов, потом всё снова по кругу.'), found.form),
    filmCard, listBox, found.results)};
}

// Отдельный раздел меню: каналы из своих списков фильмов (франшизы, «Катастрофы», комедии…) и импорт из чужого EPG.
export async function franchisesView() {
  return {node: el('div', {className: 'stack'}, el('h1', {}, 'Кинофраншизы и свои списки'),
    card(el('p', {className: 'muted'}, 'Здесь собираются каналы из своих списков фильмов: ищете в базе (по названию, актёру, режиссёру, году, жанру, рейтингу), расставляете порядок — канал идёт строго по нему и по кругу. ' +
      'Незавершённые списки лежат в «Заготовках» и не пропадают. Дополнять уже созданные каналы можно здесь же или на странице канала.')),
    listChannelBox().node, epgImportBox().node, franchiseBox().node)};
}

// На странице канала-сериала: найти сериалы и добавить отмеченное в конец этого канала.
export function seriesAddBox({channel, onAdded = null}) {
  const note = el('p', {className: 'muted'});
  const found = seriesSearch({
    toolbar: take => [action('Добавить отмеченное в этот канал (в конец)', async () => {
      const add = take();
      if (!add.length) throw new Error('Ничего не отмечено');
      const bases = [...new Set(add.map(row => row.base))];
      for (const [index, base] of bases.entries()) {
        const mine = add.filter(row => row.base === base);
        note.textContent = `Добавляю «${mine[0].title}» (${index + 1} из ${bases.length})… до минуты на сериал`;
        try { await api('/series/channel', 'POST', {base, item_ids: mine.map(row => row.item_id), start: false, channel_id: channel.id}); }
        catch (error) { note.textContent = ''; throw new Error(`«${mine[0].title}»: ${error.message}`); }
      }
      await api('/series/channel/' + encodeURIComponent(channel.id) + '/order', 'POST', {order: add.map(row => ['Сериал: ' + row.title, row.season]), append: true});
      note.textContent = `✔ Добавлено сезонов: ${add.length}. Они идут в конце, после уже имеющихся, EPG обновится сам.`;
      tell('Сериалы добавлены в конец канала');
      if (onAdded) await onAdded();
    }, true)]});
  return {node: el('div', {className: 'stack'},
    card(el('h2', {}, 'Добавить ещё сериалы в этот канал'),
      el('p', {className: 'muted'}, 'Введите часть названия («шелдон»), отметьте нужное и добавьте: сезоны встанут в конец, после идущих сейчас, и всё пойдёт по кругу.'),
      found.form, note), found.results)};
}

// Кинофраншизы: ищем фильмы по названию, отмечаем нужные и добавляем в «Порядок эфира». Одна строка = один фильм (ничего не склеивается),
// у строки номер, стрелки и «Закрепить». Если выбран уже существующий канал, его фильмы подгружаются в этот же список —
// новые можно поставить между ними где угодно (хронология Marvel и т. п.). Кнопка внизу сохраняет канал ровно в этом порядке.
export function franchiseBox({channel = null, onAdded = null} = {}) {
  const NEW = '__new__';
  // Черновик у каждого места свой: «новый канал» и каждый существующий канал хранят несохранённый список отдельно,
  // чтобы фильмы будущего канала не попадали в список другого канала.
  // Заготовок несколько (для нового канала): «franchise» — основная, остальные «fr-…». Свой черновик есть и у каждого существующего канала.
  let draftName = channel ? ('franchise-' + channel.id).toLowerCase().replace(/[^a-z0-9_.-]/g, '_').slice(0, 40) : 'franchise';
  let draftTitle = '';
  const keepKey = () => channel ? 'miptv.franchise.list2.' + channel.id : 'miptv.franchise.list2' + (draftName === 'franchise' ? '' : '.' + draftName);
  const readDraft = raw => {   // старый формат — просто массив строк, новый — {title, rows}
    try {
      const data = JSON.parse(raw || '[]');
      return Array.isArray(data) ? {title: '', rows: data} : {title: data.title || '', rows: Array.isArray(data.rows) ? data.rows : []};
    } catch (error) { return {title: '', rows: []}; }
  };
  let rows = [];  // [{id,title,year,minutes,category,pinned,inChannel}]
  try { const local = readDraft(localStorage.getItem(keepKey())); rows = local.rows; draftTitle = local.title; } catch (error) { rows = []; }
  let saveTimer = null;
  const packDraft = () => JSON.stringify(channel ? rows.filter(row => !row.inChannel) : {title: draftTitle, rows: rows.filter(row => !row.inChannel)});
  const remember = () => {
    const keep = packDraft(), name = draftName;
    try { localStorage.setItem(keepKey(), keep); localStorage.setItem(keepKey() + '.ts', String(Date.now())); } catch (error) { /* хранилище недоступно */ }
    // тот же черновик хранится на сервере: список не пропадёт при смене браузера/устройства и очистке кэша
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => { api('/drafts/' + name, 'PUT', {data: keep}).catch(() => {}); }, 600);
  };
  const draftBox = el('div', {className: 'stack'});
  let drafts = [];
  const slotName = item => item.title || (item.name === 'franchise' ? 'Основная заготовка' : 'Без названия');
  async function paintDrafts() {
    if (channel) return;
    try { drafts = await api('/drafts'); } catch (error) { drafts = []; }
    if (!drafts.some(item => item.name === 'franchise')) drafts.unshift({name: 'franchise', title: '', count: 0});
    const mine = drafts.find(item => item.name === draftName);
    if (mine) { mine.title = draftTitle || mine.title; mine.count = rows.filter(row => !row.inChannel).length; }
    const pick = el('select', {}, ...drafts.map(item => el('option', {value: item.name}, `${slotName(item)} · фильмов: ${item.count}`)));
    pick.value = draftName;
    pick.addEventListener('change', () => switchDraft(pick.value));
    const nameInput = el('input', {placeholder: 'Название заготовки, например «Комедия»', maxlength: 60, autocomplete: 'off', value: draftTitle});
    draftBox.replaceChildren(card(el('h3', {}, 'Заготовки списков'),
      el('p', {className: 'muted'}, 'Каждая заготовка — отдельный незавершённый список для нового канала. Они хранятся на сервере и не пропадают. Можно вести несколько сразу и переключаться.'),
      bar(pick), bar(nameInput,
        action('Переименовать', () => { draftTitle = nameInput.value.trim().slice(0, 60); remember(); paintDrafts(); }),
        action('Новая заготовка', async () => {
          await api('/drafts/' + draftName, 'PUT', {data: packDraft()});
          const title = nameInput.value.trim().slice(0, 60);
          if (!title) throw new Error('Впишите название новой заготовки');
          const name = 'fr-' + Date.now().toString(36);
          await api('/drafts/' + name, 'PUT', {data: JSON.stringify({title, rows: []})});
          await switchDraft(name);
        }),
        action('Удалить заготовку', async () => {
          if (draftName === 'franchise') { rows = []; draftTitle = ''; remember(); paint(); await paintDrafts(); return; }
          await api('/drafts/' + draftName, 'DELETE'); await switchDraft('franchise');
        }))));
  }
  async function switchDraft(name) {
    clearTimeout(saveTimer);
    await api('/drafts/' + draftName, 'PUT', {data: packDraft()}).catch(() => {});
    draftName = name;
    const draft = await api('/drafts/' + name).catch(() => ({data: ''}));
    const saved = readDraft(draft.data);
    rows = saved.rows; draftTitle = saved.title; loadedFor = null;
    try { localStorage.setItem(keepKey(), packDraft()); localStorage.setItem(keepKey() + '.ts', String(Date.now())); } catch (error) { /* хранилище недоступно */ }
    paint(); await paintDrafts();
  }
  const results = el('div', {className: 'stack'});
  const listBox = el('div', {className: 'stack'});
  const log = el('div', {className: 'stack'});
  const query = el('input', {name: 'q', placeholder: 'Например: Железный человек, Мстители, Бэтмен', maxlength: 100, autocomplete: 'off'});
  const personInput = el('input', {name: 'person', placeholder: 'Например: Чарли Шин или имя режиссёра', maxlength: 100, autocomplete: 'off'});
  const yearInput = el('input', {name: 'year', type: 'number', min: 1900, max: 2100, placeholder: 'с года, например 1991'});
  const yearToInput = el('input', {name: 'year_to', type: 'number', min: 1900, max: 2100, placeholder: 'по год, например 2000'});
  const genreSel = el('select', {name: 'genre'}, el('option', {value: ''}, 'любой жанр'));
  const ratingInput = el('input', {name: 'rating', type: 'number', min: 0, max: 10, step: '0.1', placeholder: 'от, например 7'});
  const ratingToInput = el('input', {name: 'rating_to', type: 'number', min: 0, max: 10, step: '0.1', placeholder: 'до, например 9'});
  const ratingSrc = el('select', {name: 'rating_src'}, el('option', {value: ''}, 'IMDb или Кинопоиск'), el('option', {value: 'imdb'}, 'IMDb'), el('option', {value: 'kp'}, 'Кинопоиск'));
  let genreIds = {};
  api('/catalog/stats').then(stats => {
    genreIds = Object.fromEntries(stats.genres.map(g => [g.name, g.id]));
    genreSel.replaceChildren(el('option', {value: ''}, 'любой жанр'), ...stats.genres.map(g => el('option', {value: String(g.id)}, `${g.name} (${g.films})`)));
  }).catch(() => {});
  let channels = [], loadedFor = null, loading = Promise.resolve(), cards = [];
  let selected = channel ? channel.id : '';   // '' — новый канал (по умолчанию); существующий выбирается вручную
  const choose = channel ? null : el('select', {name: 'channel'}, el('option', {value: NEW}, '+ Новый канал франшиз'));
  const fillChoose = () => {
    if (!choose) return;
    choose.replaceChildren(el('option', {value: NEW}, '+ Новый канал франшиз'),
      ...channels.map(item => el('option', {value: item.id}, 'Добавить в существующий канал: ' + item.name)));
    choose.value = selected || NEW;
  };
  choose?.addEventListener('change', () => { selected = choose.value === NEW ? '' : choose.value; loadChannel(selected); });

  const label = row => `${row.year || '—'} · ${row.title}${row.minutes ? ' · ' + Math.round(row.minutes) + ' мин' : ''}`;
  const freeSlots = () => rows.map((row, index) => row.pinned ? -1 : index).filter(index => index >= 0);
  const refill = free => { const next = rows.slice(); freeSlots().forEach((slot, i) => { next[slot] = free[i]; }); rows = next; };
  const move = (from, to) => {
    const slots = freeSlots(), free = slots.map(slot => rows[slot]), at = slots.indexOf(from);
    if (at < 0) return;
    let target = slots.findIndex(slot => slot >= to);
    if (target < 0) target = slots.length - 1;
    free.splice(target, 0, free.splice(at, 1)[0]);
    refill(free); paint();
  };
  const step = (from, delta) => {
    const slots = freeSlots(), at = slots.indexOf(from);
    if (slots[at + delta] === undefined) return;
    const free = slots.map(slot => rows[slot]);
    free.splice(at + delta, 0, free.splice(at, 1)[0]);
    refill(free); paint();
  };

  // Подгрузить фильмы выбранного канала в начало списка (или убрать их, если выбран новый канал)
  function loadChannel(id) {
    if (loadedFor === id) return loading;
    loadedFor = id;
    rows = rows.filter(row => !row.inChannel);
    if (!id) { paint(); return Promise.resolve(); }
    loading = api('/franchise/channel/' + encodeURIComponent(id) + '/films').then(films => {
      if (loadedFor !== id) return;
      const have = new Set(rows.map(row => row.id));
      rows = [...films.filter(film => !have.has(film.id)).map(film => ({...film, inChannel: true})), ...rows.map(row => have.has(row.id) ? row : row)];
      paint();
    }).catch(error => { loadedFor = null; tell('Не удалось загрузить фильмы канала: ' + error.message); });
    return loading;
  }

  const target0 = () => channel || channels.find(item => item.id === selected);

  function paint() {
    remember();
    if (!rows.length && !selected && !channel) { listBox.replaceChildren(); return; }
    const fresh = el('input', {name: 'name', value: 'miptv Кинофраншизы', maxlength: 120, autocomplete: 'off'});
    const freshLabel = el('label', {}, 'Название нового канала', fresh);
    freshLabel.hidden = !!target0();
    const start = el('input', {type: 'checkbox', checked: true});
    const target = target0();
    const make = action(channel ? `Сохранить порядок канала (${rows.length})` : `Создать канал / сохранить в канал (${rows.length})`, async () => {
      if (!rows.length) throw new Error('Список пуст');
      await loading;
      const name = target ? target.name : fresh.value;
      const done = await api('/franchise/channel', 'POST', {film_ids: rows.map(row => row.id), name, ordered: true, replace: !!target,
        start: channel ? false : start.checked});
      log.prepend(el('p', {}, '✔ ' + (done.created ? 'Канал создан. ' : 'Канал сохранён. ') + 'Фильмов в канале: ' + done.total + ' · ',
        el('a', {href: '#channel/' + encodeURIComponent(done.id)}, 'открыть канал')));
      tell('Готово. Фильмы идут в этом порядке и по кругу. EPG обновится сам.');
      rows = []; loadedFor = null;
      if (!channel && draftName !== 'franchise') { const finished = draftName; draftName = 'franchise'; draftTitle = ''; api('/drafts/' + finished, 'DELETE').catch(() => {}); api('/drafts/franchise').then(d => { rows = readDraft(d.data).rows; draftTitle = readDraft(d.data).title; paint(); paintDrafts(); }).catch(() => {}); }
      selected = done.id;
      api('/franchise/channels').then(found => { channels = found; fillChoose(); loadChannel(selected); }).catch(() => paint());
      if (onAdded) await onAdded();
    }, true);
    const years = rows.map(row => row.year).filter(Boolean);
    const byYear = action('Упорядочить по году выпуска (кроме закреплённых)', () => {
      refill(freeSlots().map(slot => rows[slot]).map((row, i) => [row, i]).sort((a, b) => (a[0].year || 9999) - (b[0].year || 9999) || a[1] - b[1]).map(x => x[0]));
      paint();
    });
    const lines = rows.map((row, index) => {
      const number = el('input', {type: 'number', min: 1, max: rows.length, value: index + 1, 'aria-label': 'Номер в эфире', disabled: !!row.pinned});
      number.addEventListener('change', () => move(index, (parseInt(number.value, 10) || index + 1) - 1));
      const up = action('↑', () => step(index, -1)), down = action('↓', () => step(index, 1));
      up.disabled = down.disabled = !!row.pinned;
      const pin = action(row.pinned ? '✔ Закреплено' : 'Закрепить', () => { row.pinned = !row.pinned; paint(); });
      if (row.pinned) pin.classList.add('pin-on');
      return el('div', {className: 'order-row' + (row.pinned ? ' pinned' : '')},
        number, el('span', {}, (row.pinned ? '✔ ' : '') + label(row), row.inChannel ? el('span', {className: 'muted'}, ' · уже в канале') : null,
          row.missing ? el('span', {className: 'muted'}, ' · сейчас недоступен') : null),
        up, down, pin, action('Убрать', () => { rows.splice(index, 1); paint(); }));
    });
    listBox.replaceChildren(card(
      el('h3', {}, 'Порядок эфира: ' + rows.length + ' ' + plural(rows.length, 'фильм', 'фильма', 'фильмов')),
      el('p', {className: 'muted'}, (years.length ? `Годы ${Math.min(...years)}–${Math.max(...years)}. ` : '') + `Закреплено: ${rows.filter(row => row.pinned).length}. ` +
        'Каждый фильм — отдельная строка, ничего не склеивается. Номер или стрелки двигают строку, «Закрепить» оставляет её на месте (зелёная). Фильм, который уже в канале, тоже можно двигать или убрать.'),
      bar(byYear, action('Закрепить все', () => { rows.forEach(row => { row.pinned = true; }); paint(); }),
        action('Открепить все', () => { rows.forEach(row => { row.pinned = false; }); paint(); }),
        action('Убрать новые (не из канала)', () => { rows = rows.filter(row => row.inChannel); paint(); })),
      el('div', {className: 'stack'}, lines),
      el('p', {className: 'muted'}, target ? 'Сохраняю в канал: ' + target.name : 'Будет создан новый канал.'),
      freshLabel, channel ? null : el('label', {}, start, ' Сразу запустить канал'), bar(make)));
  }

  const inList = id => rows.some(row => row.id === id);
  const setAll = on => { for (const c of cards) if (!c.input.disabled) c.input.checked = on; };
  const PAGE = 50;
  let last = null;   // параметры последнего поиска — по ним листаем страницы
  async function showPage(page) {
    const {q, person, year, yearTo, genre, rating, ratingTo, src} = last;
    const params = '&q=' + encodeURIComponent(q) + '&person=' + encodeURIComponent(person) +
      (year ? '&year_min=' + year : '') + (yearTo ? '&year_max=' + yearTo : '') + (genre ? '&genre=' + genre : '') +
      (rating !== '' ? '&min_rating=' + rating : '') + (ratingTo !== '' ? '&max_rating=' + ratingTo : '') +
      ((rating !== '' || ratingTo !== '') ? '&rating_src=' + src : '') + '&usable=true';
    results.replaceChildren(el('p', {className: 'muted', role: 'status'}, 'Ищу в каталоге…'));
    cards = [];
    try {
      const [films, count] = await Promise.all([
        api('/catalog?by_year=true&limit=' + PAGE + '&offset=' + (page * PAGE) + params), api('/catalog/count?' + params.slice(1))]);
      const total = count.total, pages = Math.max(1, Math.ceil(total / PAGE));
      if (!films.length) { results.replaceChildren(el('p', {className: 'empty'}, 'В каталоге таких фильмов нет. Проверьте написание или отсканируйте нужную категорию.')); return; }
      cards = films.map(film => ({film, input: el('input', {type: 'checkbox', checked: !inList(film.id), disabled: inList(film.id)})}));
      const addPicked = () => {
        const picked = cards.filter(c => c.input.checked && !c.input.disabled).map(c => c.film);
        rows.push(...picked.map(film => ({id: film.id, title: film.title, year: film.year, minutes: film.minutes, category: film.category})));
        for (const c of cards) if (picked.includes(c.film)) { c.input.checked = false; c.input.disabled = true; }
        paint();
        return picked.length;
      };
      const add = action('Добавить отмеченное в порядок эфира', () => {
        const count = addPicked();
        if (!count) throw new Error('Отметьте хотя бы один фильм');
        tell(`Добавлено фильмов: ${count}. Они в конце списка «Порядок эфира» — поставьте на нужные места.`);
      }, true);
      const nav = () => {
        const prev = action('← Назад', () => showPage(page - 1)), next = action('Дальше →', () => showPage(page + 1));
        const both = action('Добавить отмеченное и дальше →', async () => { const count = addPicked(); if (count) tell(`Добавлено фильмов: ${count}.`); await showPage(page + 1); }, true);
        prev.disabled = page <= 0; next.disabled = both.disabled = page >= pages - 1;
        return bar(prev, el('span', {className: 'muted'}, `Страница ${page + 1} из ${pages}`), next, both);
      };
      const label = [q, person, year || yearTo ? `годы ${year || '…'}–${yearTo || '…'}` : '', genre ? genreSel.selectedOptions[0].textContent.replace(/ \(\d+\)$/, '') : '',
        rating !== '' || ratingTo !== '' ? `рейтинг ${rating !== '' ? 'от ' + rating : ''} ${ratingTo !== '' ? 'до ' + ratingTo : ''}`.trim() : ''].filter(Boolean).map(x => ' «' + x + '»').join('');
      results.replaceChildren(card(
        el('h3', {}, `Найдено${label}: ${total} · показаны ${page * PAGE + 1}–${page * PAGE + films.length}`),
        el('p', {className: 'muted'}, 'Фильмы идут по годам. Снимите галочки с лишнего. Уже добавленные отмечены серым. Листайте страницы: отмеченное на этой странице добавляйте кнопкой «Добавить отмеченное и дальше». Список порядка сохраняется.'),
        bar(action('Отметить все', () => setAll(true)), action('Снять все', () => setAll(false)), add),
        nav(),
        el('div', {className: 'stack'}, cards.map(({film, input}) => el('div', {className: 'stack found-row' + (input.disabled ? ' found-in' : '')}, el('label', {}, input,
          ` ${film.year || '—'} · ${film.title}${film.minutes ? ' · ' + Math.round(film.minutes) + ' мин' : ''} · ${film.category || ''}`,
          input.disabled ? el('strong', {}, '  ✔ уже в списке') : null),
          peopleChips(film)))),
        nav()));
      paint();
    } catch (error) { results.replaceChildren(); throw error; }
  }
  const search = form(async data => {
    last = {q: String(data.get('q') || '').trim(), person: String(data.get('person') || '').trim(), year: parseInt(data.get('year'), 10) || '',
      yearTo: parseInt(data.get('year_to'), 10) || '', genre: String(data.get('genre') || ''),
      rating: data.get('rating') === '' ? '' : parseFloat(data.get('rating')), ratingTo: data.get('rating_to') === '' ? '' : parseFloat(data.get('rating_to')),
      src: String(data.get('rating_src') || '')};
    if (Number.isNaN(last.rating)) last.rating = '';
    if (Number.isNaN(last.ratingTo)) last.ratingTo = '';
    if (!last.q && !last.person && !last.year && !last.yearTo && !last.genre && last.rating === '' && last.ratingTo === '') throw new Error('Введите название, актёра/режиссёра, год или выберите жанр/рейтинг');
    await showPage(0);
  }, el('label', {}, 'Название фильма или франшизы (часть названия)', query),
    el('label', {}, 'Актёр или режиссёр (необязательно)', personInput),
    el('label', {}, 'Год выпуска: с года (необязательно; один и тот же год в обоих полях — ровно этот год)', yearInput),
    el('label', {}, 'Год выпуска: по год (необязательно)', yearToInput),
    el('label', {}, 'Жанр (необязательно)', genreSel),
    el('label', {}, 'Рейтинг от (необязательно)', ratingInput), el('label', {}, 'Рейтинг до (необязательно)', ratingToInput),
    el('label', {}, 'Какой рейтинг', ratingSrc),
    submit('Найти в каталоге'));

  // Под фильмом: год, жанры, рейтинг, режиссёр и актёры. Любое можно нажать — поиск пойдёт уже по нему.
  function searchBy({person = '', year = '', genre = ''}) {
    query.value = ''; personInput.value = person; yearInput.value = year; yearToInput.value = year; genreSel.value = genre; ratingInput.value = ''; ratingToInput.value = '';
    search.requestSubmit();
  }
  function peopleChips(film) {
    const directors = new Set(String(film.director || '').split(',').map(name => name.trim()).filter(Boolean));
    const names = [...new Set([...directors, ...String(film.actors || '').split(',').map(name => name.trim()).filter(Boolean)])].slice(0, 12);
    const chip = (text, title, go, extra = '') => {
      const node = el('button', {type: 'button', className: 'chip' + extra, title}, text);
      node.addEventListener('click', go);
      return node;
    };
    const genres = String(film.genres || '').split(',').map(g => g.trim()).filter(Boolean);
    const rating = [film.rating_imdb ? 'IMDb ' + film.rating_imdb : '', film.rating_kp ? 'КП ' + Math.round(film.rating_kp * 10) / 10 : ''].filter(Boolean).join(' · ');
    return el('div', {className: 'chips'},
      film.year ? chip('📅 ' + film.year, 'Все фильмы этого года', () => searchBy({year: film.year})) : null,
      ...genres.map(g => chip(g, 'Все фильмы этого жанра', () => searchBy({genre: String(genreIds[g] || '')}))),
      rating ? el('span', {className: 'muted'}, rating) : null,
      ...names.map(name => chip((directors.has(name) ? '🎬 ' : '') + name, directors.has(name) ? 'Режиссёр: показать все его фильмы' : 'Показать все фильмы этого человека',
        () => searchBy({person: name}), directors.has(name) ? ' chip-director' : '')),
      names.length ? null : el('span', {className: 'muted'}, 'актёры и режиссёр появятся после сканирования каталога'));
  }

  paint();
  // Черновик с сервера: если он новее сохранённого в этом браузере — берём его (список продолжается с того же места)
  api('/drafts/' + draftName).then(draft => {
    let localTs = 0;
    try { localTs = Number(localStorage.getItem(keepKey() + '.ts') || 0); } catch (error) { localTs = 0; }
    if (!draft || !draft.data || draft.updated * 1000 <= localTs) return;
    const saved = readDraft(draft.data);
    if (saved.rows.length) { const have = new Set(rows.map(row => row.id)); rows = [...saved.rows.filter(row => !have.has(row.id)), ...rows]; if (!draftTitle) draftTitle = saved.title; paint(); paintDrafts(); }
  }).catch(() => {});
  if (channel) loadChannel(channel.id);
  api('/franchise/channels').then(found => {
    channels = found;
    fillChoose();
    paint();
  }).catch(() => {});
  paintDrafts();
  document.addEventListener('miptv-find', event => { if (search.isConnected) { query.value = event.detail || ''; personInput.value = ''; yearInput.value = ''; yearToInput.value = ''; genreSel.value = ''; ratingInput.value = ''; ratingToInput.value = ''; search.scrollIntoView(); } });
  return {node: el('div', {className: 'stack'}, draftBox,
    card(el('h2', {}, channel ? 'Добавить фильмы в этот канал' : 'Собрать канал из своего списка фильмов'),
      el('p', {className: 'muted'}, 'Как это работает: 1) введите часть названия («Железный человек») и нажмите «Найти в каталоге»; 2) отметьте нужные фильмы и нажмите «Добавить отмеченное в порядок эфира»; ' +
        '3) ищите дальше (Мстители, Тор…) — всё копится в одном списке; 4) расставьте порядок: номер, стрелки, «Закрепить»; фильмы выбранного канала уже в списке, новые можно ставить между ними; ' +
        '5) нажмите кнопку внизу: канал сохранится ровно в этом порядке, всё по кругу.'),
      choose ? el('label', {}, 'Куда сохранить', choose) : null,
      search), results, listBox, log)};
}

// Канал-сериал: вставить свой фильм (например, финальный фильм сериала) между сериями или в конец — после выбранной серии.
export function filmIntoSeriesBox({channel, onAdded}) {
  const path = '/channels/' + encodeURIComponent(channel.id);
  const query = el('input', {type: 'search', placeholder: 'Название фильма (например, «Побег»)', maxlength: 100, autocomplete: 'off'});
  const anchor = el('select', {});
  const out = el('div', {className: 'stack'});
  const loadAnchors = async () => {
    const items = [];
    for (let offset = 0; offset < 5000; offset += 500) {
      const page = await api(path + '/pool?limit=500&offset=' + offset);
      items.push(...page.items);
      if (items.length >= page.total) break;
    }
    anchor.replaceChildren(el('option', {value: ''}, 'в самый конец (после последней серии)'),
      ...items.map(item => el('option', {value: item.id}, `после ${item.n}. ${item.title}${item.year ? ' (' + item.year + ')' : ''}`)));
  };
  const search = async () => {
    const text = query.value.trim();
    if (text.length < 2) throw new Error('Введите хотя бы 2 буквы названия');
    const answer = await api('/franchise/search?q=' + encodeURIComponent(text));
    out.replaceChildren(...(answer.films.length ? answer.films.slice(0, 40).map(film => el('div', {className: 'bar found-row'},
      el('span', {}, `${film.year || '—'} · ${film.title}${film.minutes ? ' · ' + Math.round(film.minutes) + ' мин' : ''}`),
      action('Вставить после выбранной серии', async () => {
        await api(path + '/pool', 'POST', {film_ids: [film.id], after: anchor.value ? Number(anchor.value) : null});
        tell(`«${film.title}» вставлен в сериал. EPG пересоберётся через 2–3 минуты — потом обновите плейлист в плеере.`);
        await loadAnchors();
        if (onAdded) await onAdded();
      }))) : [el('p', {className: 'muted'}, 'В каталоге не нашлось. Попробуйте другое слово.')]));
  };
  query.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); search().catch(error => tell(error.message, true)); } });
  loadAnchors().catch(() => {});
  return {node: card(el('h2', {}, 'Вставить фильм в сериал'),
    el('p', {className: 'muted'}, 'Например, финальный фильм после последнего сезона или фильм между сезонами. Сначала выберите, после какой серии вставить, потом найдите фильм.'),
    anchor, bar(query, action('Найти в каталоге', search, true)), out)};
}


// Состав канала прямо в «Изменить»: сезоны и сериалы (выключить/удалить), поиск и «Убрать» у любого фильма, возврат убранного.
// Убранное исчезает из очереди и EPG сразу; если оно идёт в эфире — эфир переходит к следующему.
export function compositionBox({channel, onChanged = null}) {
  const id = channel.id, path = '/channels/' + encodeURIComponent(id);
  const seasonsOut = el('div', {className: 'stack'});
  const filmsOut = el('div', {className: 'stack'});
  const goneOut = el('div', {className: 'stack'});
  const query = el('input', {type: 'search', placeholder: 'Поиск по названию среди фильмов канала', maxlength: 100, autocomplete: 'off'});
  let offset = 0;
  const put = (box, ...kids) => box.replaceChildren(...kids.flat(Infinity).filter(Boolean));
  const repaint = async () => { await Promise.all([paintSeasons(), paintFilms(), paintGone()]); };
  const remove = async (body, what) => {
    if (!window.confirm(`Убрать ${what} из канала? Из очереди и EPG пропадёт сразу; если это идёт в эфире сейчас, эфир перейдёт к следующему. Вернуть можно в блоке «Убранные из канала».`)) return;
    const done = await api(path + '/remove', 'POST', body);
    tell(`Убрано из канала: ${done.removed}. EPG обновится через 2–3 минуты — потом обновите плейлист в плеере.`);
    await repaint();
    if (onChanged) await onChanged();
  };
  async function paintSeasons() {
    const info = await api(path + '/seasons');
    const groups = new Map();
    for (const row of info.seasons) {
      if (!groups.has(row.series)) groups.set(row.series, {title: row.title, series: row.series, rows: []});
      groups.get(row.series).rows.push(row);
    }
    put(seasonsOut, groups.size ? el('div', {className: 'stack'}, el('h3', {}, 'Сериалы и сезоны в канале (по порядку)'),
      ...[...groups.values()].map(group => {
        const years = group.rows.map(row => row.year).filter(Boolean);
        const label = group.title + (years.length ? ' · ' + Math.min(...years) + (Math.max(...years) !== Math.min(...years) ? '–' + Math.max(...years) : '') : '');
        return el('div', {className: 'stack'},
          bar(el('strong', {}, label), action('Убрать сериал целиком', async () => remove({series: group.series}, `сериал «${label}»`))),
          ...group.rows.map(row => bar(el('span', {}, `Сезон ${row.season ?? '—'} · ${row.episodes} серий${row.year ? ' · ' + row.year : ''}`),
            action('Убрать сезон', async () => remove({series: group.series, season: row.season}, `«${group.title}», сезон ${row.season}`)))));
      })) : null);
  }
  async function paintFilms() {
    const found = await api(path + '/pool?' + new URLSearchParams({q: query.value.trim(), offset, limit: 50}));
    const previous = action('Назад', async () => { offset -= 50; await paintFilms(); });
    const next = action('Дальше', async () => { offset += 50; await paintFilms(); });
    previous.disabled = offset === 0;
    next.disabled = offset + 50 >= found.total;
    put(filmsOut, el('p', {className: 'muted'}, 'Фильмов и серий в канале: ' + found.total + '. Найдите нужное по названию и нажмите «Убрать».'),
      found.items.length ? table(['Название', 'Год', ''], found.items.map(film => [(found.ordered ? film.n + '. ' : '') + film.title, String(film.year ?? '—'),
        action('Убрать', async () => remove({film_ids: [film.id]}, `«${film.title}»`))])) : el('p', {className: 'muted'}, 'Ничего нет'),
      bar(previous, el('span', {}, 'Страница ' + (offset / 50 + 1)), next));
  }
  async function paintGone() {
    const gone = await api(path + '/excluded');
    put(goneOut, gone.length ? el('div', {className: 'stack'}, el('h3', {}, 'Убранные из канала'),
      el('p', {className: 'muted'}, 'Сами не вернутся, даже если подходят под правила. «Вернуть» — канал снова берёт фильм.'),
      ...gone.map(film => bar(el('span', {}, film.title + (film.year ? ' (' + film.year + ')' : '')),
        action('Вернуть', async () => { await api(path + '/restore', 'POST', {film_ids: [film.id]}); tell('Возвращено'); await repaint(); if (onChanged) await onChanged(); })))) : null);
  }
  query.addEventListener('input', () => { offset = 0; paintFilms().catch(error => tell(error.message, true)); });
  repaint().catch(() => {});
  return {node: el('details', {open: true, className: 'filters'}, el('summary', {}, 'Состав канала: убрать фильм, сезон или сериал'),
    el('div', {className: 'stack'}, seasonsOut, el('details', {open: !!channel.rules?.sequential && (channel.rules?.categories || []).some(c => c.startsWith('Сериал: ')) ? false : true},
      el('summary', {}, 'Все фильмы и серии канала: поиск и «Убрать»'), query, filmsOut), goneOut)), repaint};
}
