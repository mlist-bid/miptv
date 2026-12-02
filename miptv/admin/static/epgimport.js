import {action, api, bar, card, el, tell} from './common.js';

const when = seconds => seconds ? new Date(seconds * 1000).toLocaleString('ru-RU', {day: 'numeric', month: 'long', hour: '2-digit', minute: '2-digit'}) : '—';
const LAST = 'miptv.epgimport.url';

// Импорт канала из любого EPG (XMLTV) или M3U-плейлиста: вставили ссылку → выбрали канал → увидели фильмы,
// которые нашлись в нашей базе → добавили в новый или уже созданный канал. Повторный запуск дописывает только новое.
export function epgImportBox() {
  const status = el('p', {className: 'muted', role: 'status'});
  const urlInput = el('input', {name: 'url', placeholder: 'Ссылка на EPG (xml / xml.gz) или на плейлист m3u', maxlength: 1000, autocomplete: 'off'});
  try { urlInput.value = localStorage.getItem(LAST) || ''; } catch (error) { /* хранилище недоступно */ }
  const recent = el('select', {});
  const channelFilter = el('input', {type: 'search', placeholder: 'Найти канал по названию', autocomplete: 'off'});
  const channelSelect = el('select', {size: 8});
  const count = el('p', {className: 'muted'});
  const resultBox = el('div', {className: 'stack'});
  const linksBox = el('div', {className: 'stack'});
  let source = null, channelList = [], poolChannels = [], known = [];
  const stop = action('Остановить загрузку', async () => { await api('/epg-import/cancel', 'POST'); tell('Останавливаю…'); });
  stop.hidden = true;
  const LASTCH = 'miptv.epgimport.channel';

  const fillRecent = async () => {
    const info = await api('/epg-import/sources');
    known = info.sources;
    recent.replaceChildren(el('option', {value: ''}, info.sources.length ? 'Ранее загруженные источники…' : 'Пока ничего не загружали'),
      ...info.sources.map(item => el('option', {value: item.id}, `${item.url} · ${item.channels} кан. · ${when(item.fetched)}`)));
    const byChannel = new Map();
    for (const link of info.links) byChannel.set(link.channel, [...(byChannel.get(link.channel) || []), link]);
    linksBox.replaceChildren(...(byChannel.size ? [card(el('h3', {}, 'Каналы, созданные из EPG'),
      el('p', {className: 'muted'}, 'Нажмите «Обновить из EPG»: файл скачается заново, в таблице отмечены только новые фильмы. Автообновление по дням настраивается на странице канала.'),
      el('div', {className: 'stack'}, [...byChannel.values()].map(group => el('div', {className: 'stack'},
        el('a', {href: '#channel/' + encodeURIComponent(group[0].channel)}, group[0].channel_name),
        ...group.map(link => el('div', {className: 'bar'}, el('span', {className: 'muted'}, ` ← ${link.epg_name || link.epg_channel} · ${link.url}`),
          action('Обновить из EPG', async () => { urlInput.value = link.url; await load(link.epg_channel, link.channel); }))))))) ] : []));
  };
  // Уже скачанный источник открывается из базы за секунду, без повторной загрузки
  async function openStored(item) {
    urlInput.value = item.url;
    source = item.id;
    try { localStorage.setItem(LAST, item.url); } catch (error) { /* хранилище недоступно */ }
    channelList = await api('/epg-import/channels?source=' + source);
    paintChannels();
    let last = '';
    try { last = localStorage.getItem(LASTCH) || ''; } catch (error) { last = ''; }
    if (last && channelList.some(entry => entry.channel_id === last)) channelSelect.value = last;
    status.textContent = `✔ Открыт ранее загруженный источник (скачан ${when(item.fetched)}), каналов с фильмами: ${channelList.length}. Выберите канал и нажмите «Показать фильмы». Скачать свежий файл — кнопка «Скачать заново».`;
  }
  recent.addEventListener('change', async () => {
    const item = known.find(entry => String(entry.id) === recent.value);
    if (item) { resultBox.replaceChildren(); await openStored(item).catch(error => tell(error.message)); }
  });

  const paintChannels = () => {
    const q = channelFilter.value.trim().toLowerCase();
    const shown = channelList.filter(item => !q || item.name.toLowerCase().includes(q) || item.channel_id.toLowerCase().includes(q));
    count.textContent = `Показано каналов: ${shown.length} из ${channelList.length}`;
    channelSelect.replaceChildren(...shown.map(item => el('option', {value: item.channel_id}, `${item.name} · разных фильмов: ${item.titles ?? item.films} · показов в эфире: ${item.films}`)));
  };
  channelFilter.addEventListener('input', paintChannels);

  async function load(preselect = null, targetChannel = null) {
    const url = urlInput.value.trim();
    if (!url) throw new Error('Вставьте ссылку');
    try { localStorage.setItem(LAST, url); } catch (error) { /* хранилище недоступно */ }
    status.textContent = 'Скачиваю и читаю файл. Большой EPG — до пары минут…';
    resultBox.replaceChildren();
    await api('/epg-import/load', 'POST', {url});
    await waitLoad(preselect, targetChannel);
  }

  async function waitLoad(preselect = null, targetChannel = null) {
    stop.hidden = false;
    try {
    for (;;) {
      await new Promise(resolve => setTimeout(resolve, 2000));
      if (!status.isConnected) return;
      const state = await api('/epg-import/status');
      if (state.status === 'running') { if (state.message) status.textContent = state.message; continue; }
      if (state.status === 'idle') { status.textContent = ''; return; }
      if (state.status === 'error') { status.textContent = ''; throw new Error(state.message || 'Не удалось загрузить'); }
      source = state.source;
      break;
    }
    } finally { stop.hidden = true; }
    channelList = await api('/epg-import/channels?source=' + source);
    status.textContent = `✔ Загружено. Каналов с фильмами: ${channelList.length}. Выберите канал и нажмите «Показать фильмы».`;
    paintChannels();
    await fillRecent();
    if (preselect) { channelSelect.value = preselect; await show(targetChannel); }
  }

  async function show(targetChannel = null) {
    const id = channelSelect.value;
    if (!source || !id) throw new Error('Выберите канал из списка');
    try { localStorage.setItem(LASTCH, id); } catch (error) { /* хранилище недоступно */ }
    const name = (channelList.find(item => item.channel_id === id) || {}).name || id;
    resultBox.replaceChildren(el('p', {className: 'muted'}, 'Ищу фильмы в нашей базе…'));
    const found = await api('/epg-import/match?source=' + source + '&channel_id=' + encodeURIComponent(id));
    poolChannels = await api('/channels');
    const target = el('select', {}, el('option', {value: ''}, '+ Новый канал'), ...poolChannels.map(item => el('option', {value: item.id}, 'Добавить в канал: ' + item.name)));
    const nameInput = el('input', {value: 'ShowTime ' + name.replace(/^BKU\s+/i, ''), maxlength: 120, autocomplete: 'off'});
    const shuffleBox = el('input', {type: 'checkbox'});
    const autoBox = el('input', {type: 'checkbox', checked: true});
    const have = new Set();
    const loadHave = async () => {
      have.clear();
      if (target.value) for (const filmId of await api('/channels/' + encodeURIComponent(target.value) + '/pool-ids')) have.add(filmId);
    };
    if (targetChannel) { target.value = targetChannel; await loadHave(); }
    let order = 'air', shownKind = 'all';
    const lines = found.map(item => {
      const pick = el('select', {}, ...(item.status === 'ambiguous' || item.status === 'similar' ? [el('option', {value: ''}, item.status === 'similar' ? '— похожее название, выберите —' : '— выберите нужный фильм —')] : []),
        ...item.candidates.map(film => el('option', {value: film.id}, `${film.year || '—'} · ${film.title}`)));
      if (item.status === 'found') pick.value = String(item.candidates[0].id);
      const box = el('input', {type: 'checkbox', checked: item.status === 'found', disabled: item.status === 'none'});
      pick.addEventListener('change', () => { box.checked = !!pick.value; });
      return {item, pick, box, row: null};
    });
    const rowClass = line => 'found-row' + (have.has(Number(line.pick.value)) ? ' found-in' : '');
    const paint = () => {
      const kindOf = line => line.item.status === 'found' ? 'found' : line.item.status === 'none' ? 'none' : 'unsure';
      const view = lines.filter(line => shownKind === 'all' || kindOf(line) === shownKind);
      if (order === 'year') view.sort((a, b) => (a.item.candidates[0]?.year || 9999) - (b.item.candidates[0]?.year || 9999));
      for (const line of lines) {
        if (have.has(Number(line.pick.value))) { line.box.checked = false; line.box.disabled = true; } else line.box.disabled = line.item.status === 'none';
      }
      const count = lines.filter(line => line.item.status !== 'none').length;
      const ready = lines.filter(line => line.box.checked && !line.box.disabled).length;
      list.replaceChildren(...view.map(line => el('div', {className: 'stack ' + rowClass(line)},
        el('label', {}, line.box, ` ${line.item.title}`, el('span', {className: 'muted'}, ` · показов: ${line.item.count}`),
          have.has(Number(line.pick.value)) ? el('strong', {}, '  ✔ уже в канале') : null),
        line.item.status === 'none' ? el('span', {className: 'muted'}, 'В вашей базе не найден. ' ) : line.pick,
        line.item.status === 'none' ? action('Искать вручную', () => manual(line)) : null,
        line.manualBox || null)));
      const airings = lines.reduce((sum, line) => sum + line.item.count, 0);
      const exact = lines.filter(line => line.item.status === 'found').length;
      const unsure = lines.filter(line => kindOf(line) === 'unsure').length;
      const missing = lines.filter(line => line.item.status === 'none').length;
      const merged = lines.reduce((sum, line) => sum + Math.max(0, (line.item.titles || 1) - 1), 0);
      summary.textContent = `В программе канала: показов в эфире ${airings}, разных фильмов ${lines.length}` + (merged ? ` (одинаковые названия с годом и без объединены: ${merged})` : '') +
        `. В вашей базе: точно найдено ${exact}, похожих (надо выбрать) ${unsure}, нет в базе ${missing}. Отмечено к добавлению: ${ready}. Показано в списке: ${view.length}.`;
    };
    // Ручной поиск: найденный фильм становится строкой ЭТОГО ЖЕ списка (не отдельным каналом)
    const manual = line => {
      if (line.manualBox) { line.manualBox = null; paint(); return; }
      const query = el('input', {value: line.item.title.replace(/\(.*?\)|\[.*?\]/g, '').trim(), maxlength: 100, autocomplete: 'off'});
      const out = el('div', {className: 'stack'});
      const search = async () => {
        const text = query.value.trim();
        if (text.length < 2) throw new Error('Введите хотя бы 2 буквы');
        const answer = await api('/franchise/search?q=' + encodeURIComponent(text));
        out.replaceChildren(...(answer.films.length ? answer.films.slice(0, 30).map(film => el('div', {className: 'bar'},
          el('span', {}, `${film.year || '—'} · ${film.title}`),
          action('Взять вместо этого', async () => {
            line.item.candidates = [film]; line.item.status = 'found';
            line.pick = el('select', {}, el('option', {value: film.id}, `${film.year || '—'} · ${film.title}`));
            line.pick.value = String(film.id);
            line.box.disabled = false; line.box.checked = true; line.manualBox = null;
            paint();
          }))) : [el('p', {className: 'muted'}, 'В базе ничего не нашлось. Попробуйте другое слово.')]));
      };
      query.addEventListener('keydown', event => { if (event.key === 'Enter') { event.preventDefault(); search().catch(error => tell(error.message)); } });
      line.manualBox = el('div', {className: 'stack'}, bar(query, action('Найти', search, true)), out);
      paint();
    };
    const summary = el('p', {className: 'muted'});
    const list = el('div', {className: 'stack'});
    target.addEventListener('change', async () => { await loadHave(); nameInput.hidden = !!target.value; paint(); });
    nameInput.hidden = !!target.value;
    const sorter = el('select', {}, el('option', {value: 'air'}, 'Порядок: как шли в эфире'), el('option', {value: 'year'}, 'Порядок: по году выпуска'));
    sorter.addEventListener('change', () => { order = sorter.value; paint(); });
    const kinds = el('select', {}, el('option', {value: 'all'}, 'Показать: все фильмы'), el('option', {value: 'found'}, 'Показать: найденные в базе'),
      el('option', {value: 'unsure'}, 'Показать: похожие (выбрать вручную)'), el('option', {value: 'none'}, 'Показать: нет в базе'));
    kinds.addEventListener('change', () => { shownKind = kinds.value; paint(); });
    const add = action('Добавить отмеченное', async () => {
      const chosen = lines.filter(line => line.box.checked && !line.box.disabled && line.pick.value);
      const ordered = (order === 'year' ? chosen.slice().sort((a, b) => (a.item.candidates.find(c => String(c.id) === a.pick.value)?.year || 9999) - (b.item.candidates.find(c => String(c.id) === b.pick.value)?.year || 9999)) : chosen)
        .map(line => Number(line.pick.value));
      if (!ordered.length) throw new Error('Нечего добавлять: отметьте фильмы');
      let channelId = target.value;
      if (channelId) await api('/channels/' + encodeURIComponent(channelId) + '/pool', 'POST', {film_ids: ordered});
      else {
        const done = await api('/franchise/channel', 'POST', {film_ids: ordered, name: nameInput.value.trim() || 'miptv ' + name, ordered: true, replace: false, start: false, shuffle: shuffleBox.checked});
        channelId = done.id;
      }
      await api('/epg-import/link', 'POST', {channel: channelId, source, epg_channel: id, epg_name: name, auto: autoBox.checked});
      tell(`Добавлено фильмов: ${ordered.length}. Канал не запускался сам — запустите его на странице канала.`);
      await fillRecent();
      await show(channelId);
    }, true);
    resultBox.replaceChildren(card(el('h3', {}, `Канал «${name}»`), summary,
      el('p', {className: 'muted'}, 'Где фильм в базе встретился несколько раз (ремейки, разные годы), выберите нужный вариант. Если названия нет в базе, нажмите «Искать вручную» — найдёте его через поиск по актёру или режиссёру.'),
      bar(target, nameInput, sorter, kinds),
      el('label', {}, shuffleBox, ' Перемешать (каждый фильм раз за круг вместо порядка списка; можно переключить позже на странице канала)'),
      el('label', {}, autoBox, ' Раз в неделю сам дописывать новые фильмы из этого EPG (дни и час — на странице канала)'),
      bar(add, action('Сохранить как заготовку', async () => {
        const rowsOut = lines.filter(line => line.pick.value && !have.has(Number(line.pick.value))).map(line => {
          const film = line.item.candidates.find(c => String(c.id) === line.pick.value);
          return film ? {id: film.id, title: film.title, year: film.year, minutes: film.minutes, category: film.category} : null;
        }).filter(Boolean);
        if (!rowsOut.length) throw new Error('В списке нет выбранных фильмов');
        await api('/drafts/fr-imp' + Date.now().toString(36), 'PUT', {data: JSON.stringify({title: nameInput.value.trim() || name, rows: rowsOut})});
        tell(`Заготовка сохранена (${rowsOut.length} фильмов). Откройте её ниже, в блоке «Кинофраншизы», выбрав из списка заготовок: можно добавлять свои фильмы и создать канал позже.`);
      })), list));
    paint();
  }

  // При открытии страницы: если загрузка уже идёт — подключаемся к ней; иначе открываем последний использованный источник из базы
  (async () => {
    await fillRecent();
    const state = await api('/epg-import/status');
    if (state.status === 'running') { urlInput.value = state.url || urlInput.value; status.textContent = state.message || 'Скачиваю…'; await waitLoad(); return; }
    const item = known.find(entry => entry.url === urlInput.value.trim()) || null;
    if (item) { recent.value = String(item.id); await openStored(item); }
  })().catch(() => {});
  return {node: card(el('h2', {}, 'Фильмы из чужого EPG или плейлиста'),
    el('p', {className: 'muted'}, 'Вставьте ссылку на любой EPG (XMLTV, можно xml.gz) или на M3U-плейлист с ссылкой на EPG. Из программы канала возьмутся названия фильмов, они ищутся в вашей базе. ' +
      'Чужие потоки не используются. Для встроенного источника: https://iptvx.one/EPG_LITE'),
    bar(urlInput), bar(recent, action('Скачать заново', () => load(), true), stop), status, channelFilter, count, channelSelect,
    bar(action('Показать фильмы канала', () => show())), resultBox, linksBox), mount: null};
}


const DAYS = [['1', 'Пн'], ['2', 'Вт'], ['3', 'Ср'], ['4', 'Чт'], ['5', 'Пт'], ['6', 'Сб'], ['7', 'Вс']];

// Выбор дней недели и часа автообновления (общий для сохранённых источников и для добавления нового).
export function scheduleControls(days = '1', hour = 3) {
  const boxes = DAYS.map(([value, label]) => ({value, box: el('input', {type: 'checkbox', checked: days.includes(value)}), label}));
  const select = el('select', {}, ...Array.from({length: 24}, (_, h) => el('option', {value: h}, String(h).padStart(2, '0') + ':00')));
  select.value = String(hour);
  return {node: el('div', {className: 'bar'}, ...boxes.map(day => el('label', {}, day.box, ' ' + day.label + '  ')), select),
    read: () => ({days: boxes.filter(day => day.box.checked).map(day => day.value).join(''), hour: Number(select.value)})};
}

// Блок на странице канала со своим списком: откуда берутся названия фильмов (EPG-источники), когда обновлялось,
// сколько фильмов добавлено, автообновление по дням, добавление нового источника.
export function epgAutoCard(channel) {
  const path = '/channels/' + encodeURIComponent(channel.id);
  const box = el('div', {className: 'stack'});
  const paint = async () => {
    const info = await api(path + '/epg-sources');
    const parts = [];
    parts.push(info.links.length ? el('div', {className: 'stack'}, ...info.links.map(link => el('div', {className: 'stack found-row'},
      el('strong', {}, link.epg_name || link.epg_channel),
      el('span', {className: 'muted'}, link.url),
      el('span', {}, `Файл EPG у нас скачан: ${when(link.fetched)} · проверяли канал: ${when(link.checked)}`),
      el('span', {}, `Фильмов в программе источника: ${link.films ?? '—'} · добавлено в наш список из него: ${link.added}` + (link.last_added ? ` (последний раз ${when(link.last_added)})` : '')),
      action('Отвязать', async () => { await api('/epg-import/link?channel_id=' + encodeURIComponent(channel.id) + '&source=' + link.source + '&epg_channel=' + encodeURIComponent(link.epg_channel), 'DELETE'); await paint(); }))))
      : el('p', {className: 'muted'}, 'Сохранённых источников пока нет. Добавьте ниже: канал будет сам пополняться новыми фильмами из этой программы.'));
    if (info.links.length) {
      const enabled = el('input', {type: 'checkbox', checked: info.auto.enabled});
      const schedule = scheduleControls(info.auto.days, info.auto.hour);
      parts.push(el('label', {}, enabled, ` Сам обновлять список из источников (время сервера: ${info.timezone})`), schedule.node,
        el('p', {className: 'muted'}, 'Отметьте дни недели (хоть один, хоть все) и час. В эти дни после этого часа файл EPG скачивается заново, и однозначно найденные новые фильмы дописываются в конец списка. Неоднозначные и ненайденные не добавляются, их число — в результате. Свои фильмы можно добавлять в любое время, и пока канал идёт.'),
        el('p', {}, info.auto.last_run ? `Последнее автообновление: ${when(info.auto.last_run)} — ${info.auto.last_result}` : 'Автообновление ещё не запускалось.'),
        bar(action('Сохранить расписание', async () => {
          const chosen = schedule.read();
          if (enabled.checked && !chosen.days) throw new Error('Выберите хотя бы один день');
          await api(path + '/epg-auto', 'PUT', {enabled: enabled.checked, days: chosen.days || '1', hour: chosen.hour});
          tell('Расписание автообновления сохранено');
        }, true), action('Добавить новые фильмы из источников сейчас', async () => {
          await api(path + '/epg-auto/run', 'POST');
          tell('Обновление запущено в фоне (низкий приоритет). Результат появится здесь через минуту-две.');
        })));
    }
    if (info.franchise) parts.push(bar(action('Перемешать заново', async () => { await api(path + '/reshuffle', 'POST'); tell('Очередь и EPG пересобраны'); })));
    parts.push(addSource(channel, paint));
    box.replaceChildren(el('details', {open: true, className: 'filters epg-sources'}, el('summary', {}, `Источники фильмов (EPG) и автообновление · сохранено источников: ${info.links.length}`), ...parts));
  };
  paint().catch(error => box.replaceChildren(el('p', {className: 'muted'}, 'Источники EPG не загрузились: ' + error.message)));
  return box;
}

// Добавление источника: файл EPG (скачанный раньше или новый) → канал в нём → «Сохранить источник».
// Сохранённый источник сам дописывает новые фильмы по расписанию; добавить прямо сейчас — отдельная кнопка.
function addSource(channel, repaint) {
  const path = '/channels/' + encodeURIComponent(channel.id);
  const recent = el('select', {});
  const urlInput = el('input', {placeholder: 'Ссылка на другой EPG (xml / xml.gz), если нужного файла нет в списке', maxlength: 1000, autocomplete: 'off'});
  const filter = el('input', {type: 'search', placeholder: 'Найти канал в этом EPG по названию', autocomplete: 'off'});
  const count = el('p', {className: 'muted'});
  const select = el('select', {size: 7});
  const status = el('p', {className: 'muted', role: 'status'});
  let known = [], list = [], source = null;
  const preview = el('div', {className: 'stack'});
  const stop = action('Остановить загрузку', async () => { await api('/epg-import/cancel', 'POST'); });
  stop.hidden = true;
  const paintList = () => {
    const q = filter.value.trim().toLowerCase();
    const shown = list.filter(item => !q || item.name.toLowerCase().includes(q) || item.channel_id.toLowerCase().includes(q));
    count.textContent = list.length ? `Показано каналов: ${shown.length} из ${list.length}` : '';
    select.replaceChildren(...shown.map(item => el('option', {value: item.channel_id}, `${item.name} · разных фильмов: ${item.titles ?? item.films} · показов в эфире: ${item.films}`)));
  };
  filter.addEventListener('input', paintList);
  select.addEventListener('change', () => preview.replaceChildren());
  const open = async item => {
    source = item.id; urlInput.value = '';
    list = await api('/epg-import/channels?source=' + source);
    paintList();
    status.textContent = `Выбран файл ${item.url} (скачан ${when(item.fetched)}). Найдите в нём канал и нажмите «Сохранить источник».`;
  };
  recent.addEventListener('change', () => { const item = known.find(entry => String(entry.id) === recent.value); if (item) open(item).catch(error => tell(error.message, true)); });
  const fill = async () => {
    known = (await api('/epg-import/sources')).sources;
    recent.replaceChildren(el('option', {value: ''}, known.length ? '1. Выберите скачанный файл EPG…' : 'Скачанных файлов пока нет — вставьте ссылку ниже'),
      ...known.map(item => el('option', {value: item.id}, `${item.url} · ${item.channels} кан. · скачан ${when(item.fetched)}`)));
  };
  const download = async () => {
    const url = urlInput.value.trim();
    if (!url) throw new Error('Вставьте ссылку на EPG');
    status.textContent = 'Скачиваю и читаю файл. Большой EPG — до пары минут…';
    await api('/epg-import/load', 'POST', {url});
    stop.hidden = false;
    try {
      for (;;) {
        await new Promise(resolve => setTimeout(resolve, 2000));
        if (!status.isConnected) return;
        const state = await api('/epg-import/status');
        if (state.status === 'running') continue;
        if (state.status !== 'done') { status.textContent = ''; throw new Error(state.message || 'Загрузка не удалась'); }
        source = state.source;
        break;
      }
    } finally { stop.hidden = true; }
    await fill();
    const item = known.find(entry => entry.id === source);
    if (item) { recent.value = String(item.id); await open(item); }
  };
  const save = async now => {
    if (!source || !select.value) throw new Error('Выберите файл EPG и канал в нём');
    const name = (list.find(item => item.channel_id === select.value) || {}).name || select.value;
    const chosen = when_.read();
    if (!chosen.days) throw new Error('Выберите хотя бы один день обновления');
    await api('/epg-import/link', 'POST', {channel: channel.id, source, epg_channel: select.value, epg_name: name, auto: true});
    await api(path + '/epg-auto', 'PUT', {enabled: true, days: chosen.days, hour: chosen.hour});
    if (now) {
      await api(path + '/epg-auto/run?refetch=false', 'POST');
      tell('Источник сохранён, новые фильмы добавляются в фоне (обновите блок через минуту).');
    } else tell('Источник сохранён. Новые фильмы будут добавляться сами в выбранные дни.');
    setTimeout(() => { if (status.isConnected) repaint().catch(() => {}); }, now ? 8000 : 300);
  };
  const when_ = scheduleControls('1', 3);
  // Просмотр фильмов выбранного канала источника до сохранения: что нашлось в вашей базе, что уже в канале; отмеченное можно добавить сразу
  const show = async () => {
    if (!source || !select.value) throw new Error('Выберите файл EPG и канал в нём');
    preview.replaceChildren(el('p', {className: 'muted'}, 'Ищу фильмы в вашей базе…'));
    const [items, haveIds] = await Promise.all([
      api('/epg-import/match?source=' + source + '&channel_id=' + encodeURIComponent(select.value)),
      api(path + '/pool-ids')]);
    const have = new Set(haveIds);
    const lines = items.map(item => {
      const pick = el('select', {}, ...(item.status === 'ambiguous' || item.status === 'similar' ? [el('option', {value: ''}, '— выберите нужный фильм —')] : []),
        ...item.candidates.map(film => el('option', {value: film.id}, `${film.year || '—'} · ${film.title}`)));
      if (item.status === 'found') pick.value = String(item.candidates[0].id);
      const inChannel = item.status === 'found' && have.has(item.candidates[0].id);
      const box = el('input', {type: 'checkbox', checked: item.status === 'found' && !inChannel, disabled: item.status === 'none' || inChannel});
      pick.addEventListener('change', () => { box.checked = !!pick.value && !have.has(Number(pick.value)); box.disabled = !pick.value || have.has(Number(pick.value)); });
      return {item, pick, box, inChannel};
    });
    const fresh = lines.filter(line => line.item.status === 'found' && !line.inChannel).length;
    const already = lines.filter(line => line.inChannel).length;
    const unsure = lines.filter(line => line.item.status === 'ambiguous' || line.item.status === 'similar').length;
    const none = lines.filter(line => line.item.status === 'none').length;
    preview.replaceChildren(
      el('p', {}, `В программе канала фильмов: ${lines.length}. Новых однозначно найденных: ${fresh} · уже в канале: ${already} · надо выбрать вручную: ${unsure} · нет в вашей базе: ${none}.`),
      el('div', {className: 'list-box'}, ...lines.map(line => el('div', {className: 'found-row' + (line.inChannel ? ' found-in' : '')},
        el('label', {}, line.box, ' ' + line.item.title), el('span', {className: 'muted'}, line.item.status === 'none' ? ' · в вашей базе не найден' : ''),
        line.item.status === 'none' ? null : (line.inChannel ? el('span', {}, ' ✔ уже в канале') : line.pick)))),
      bar(action('Добавить отмеченное в канал', async () => {
        const ids = lines.filter(line => line.box.checked && line.pick.value).map(line => Number(line.pick.value));
        if (!ids.length) throw new Error('Ничего не отмечено');
        await api(path + '/pool', 'POST', {film_ids: ids});
        tell(`Добавлено в канал: ${ids.length}. EPG пересоберётся через 2–3 минуты — потом обновите плейлист в плеере. Источник не сохраняется — это кнопка ниже.`);
        await show();
      }, true)));
  };
  fill().then(() => { if (known.length === 1) { recent.value = String(known[0].id); return open(known[0]); } }).catch(() => {});
  return el('div', {className: 'stack'}, el('h3', {}, 'Добавить источник'),
    el('p', {className: 'muted'}, '1) файл EPG (если он уже скачан — просто выберите, повторно качать не нужно); 2) канал в нём; 3) «Сохранить источник». Так можно сохранить несколько каналов, в том числе из разных файлов.'),
    recent, el('div', {className: 'bar'}, urlInput, action('Скачать новый файл', download), stop), status, filter, count, select,
    el('p', {className: 'muted'}, 'Как часто сам пополнять список из этого источника (дни недели и час, время сервера; поменять можно потом):'), when_.node,
    bar(action('Показать фильмы канала', show)), preview,
    el('p', {className: 'muted'}, 'Просмотр ничего не сохраняет. Когда решите — «Сохранить источник» (дальше фильмы добавляются сами по расписанию):'),
    bar(action('Сохранить источник', () => save(false), true), action('Сохранить и добавить фильмы сейчас', () => save(true))));
}


// «Канал из списка»: вставили названия фильмов (список из чата с Claude, с сайта, из файла) → нашлись в базе → новый канал
// (не запущен, название можно поменять) или добавление в уже созданный канал-франшизу.
export function listChannelBox(options = {}) {
  const own = options.channel || null;   // задан — блок встроен в карточку канала: добавляет фильмы именно в него
  const text = el('textarea', {rows: 8, placeholder: 'Названия фильмов, по одному в строке. Год можно в скобках: Матрица (1999)', maxlength: 200000});
  const nameInput = el('input', {value: 'Канал от Claude', maxlength: 120, autocomplete: 'off'});
  const target = el('select', {});
  const shuffleBox = el('input', {type: 'checkbox'});
  const startBox = el('input', {type: 'checkbox'});
  const placeSelect = el('select', {}, el('option', {value: 'end'}, 'Добавить в конец списка'), el('option', {value: 'start'}, 'Добавить в начало списка'),
    el('option', {value: 'shuffle'}, 'Вставить вперемешку по всему списку'));
  const summary = el('p', {className: 'muted'});
  const list = el('div', {className: 'stack'});
  const orderBox = el('div', {className: 'stack'});
  let lines = [];
  // Порядок фильмов канала после изменения: начало и конец списка и места выбранных фильмов (видно, что добавилось и куда встало)
  const showOrder = async (ids = [], note = '') => {
    if (!own) return;
    const found = await api('/channels/' + encodeURIComponent(own) + '/order?ids=' + ids.join(','));
    const mine = new Set(ids);
    const rows = [];
    let last = 0;
    for (const item of found.items) {
      if (last && item.n - last > 1) rows.push(el('div', {className: 'muted'}, `… (ещё ${item.n - last - 1})`));
      rows.push(el('div', {className: 'found-row' + (mine.has(item.id) ? ' found-in' : '')},
        el('strong', {}, '№ ' + item.n), ` · ${item.title}${item.year ? ' (' + item.year + ')' : ''}`, mine.has(item.id) ? el('strong', {}, '  ← ваш фильм') : null));
      last = item.n;
    }
    orderBox.replaceChildren(el('h3', {}, 'Список канала (порядок фильмов)'),
      el('p', {}, (note ? note + ' ' : '') + `Всего в списке: ${found.total}. Всё сохранено сразу, кнопка «Сохранить» не нужна.`),
      ...(found.shuffle ? [el('p', {className: 'bad'}, 'У канала включено «Перемешивать»: он играет вперемешку, каждый круг в новом порядке, поэтому место «в начало» или «в конец» не определяет, когда фильм сыграет. ' +
        'Чтобы канал шёл строго по этому списку, снимите галочку «Перемешивать» в настройках канала выше и нажмите «Сохранить».')] : []),
      ...rows);
    orderBox.scrollIntoView({block: 'nearest'});
  };
  const fillTargets = async () => {
    if (own) return;
    const channels = await api('/franchise/channels');
    target.replaceChildren(el('option', {value: ''}, '+ Новый канал'), ...channels.map(item => el('option', {value: item.id}, 'Добавить в канал: ' + item.name)));
    nameInput.hidden = !!target.value;
  };
  target.addEventListener('change', () => { nameInput.hidden = !!target.value; });
  let have = new Set();   // фильмы, которые уже есть в этом канале (только когда блок открыт в карточке канала)
  const mark = id => have.has(Number(id));
  // Каждое название из списка → группа одинаковых строк: найденный фильм, другие варианты и другие части. Зелёная только строка фильма, который уже в канале.
  // Только строка-счётчик: при отметке галочки список не перерисовывается (иначе страница прыгала наверх)
  const count = () => {
    const rows = lines.flatMap(line => line.rows);
    const none = lines.filter(line => !line.item.candidates.length).length;
    const present = rows.filter(row => mark(row.film.id)).length;
    const picked = rows.filter(row => row.box.checked).length;
    const again = rows.filter(row => row.box.checked && mark(row.film.id)).length;
    summary.textContent = `Названий в списке: ${lines.length}, не найдено в базе: ${none}. Фильмов найдено: ${rows.length}` + (own ? `, из них уже в канале: ${present} (зелёные)` : '') +
      `. Отмечено: ${picked}` + (again ? ` (из них уже в канале, будут переставлены вместе с остальными: ${again})` : '') + '.';
  };
  const paint = () => {
    count();
    list.replaceChildren(...lines.map(line => el('div', {className: 'stack'},
      el('strong', {}, line.item.title), 
      ...(line.item.candidates.length ? [] : [el('span', {className: 'muted'}, 'В вашей базе не найден')]),
      ...(line.rows.length > 1 ? [el('div', {className: 'bar'},
        action('Отметить все', async () => { for (const row of line.rows) row.box.checked = true; count(); }),
        action('Снять', async () => { for (const row of line.rows) row.box.checked = false; count(); }))] : []),
      ...line.rows.map(row => el('label', {className: mark(row.film.id) ? 'found-row found-in' : 'found-row'}, row.box,
        ` ${row.film.year || '—'} · ${row.film.title}`, el('span', {className: 'muted'}, row.kind ? ' · ' + row.kind : ''),
        mark(row.film.id) ? el('strong', {}, '  ✔ уже в канале (отметьте, чтобы переставить вместе с остальными)') : null)))));
  };
  const search = async () => {
    const titles = text.value.split(/\r?\n/).map(line => line.replace(/^\s*(?:\d+[.)]\s*|[-•*]\s*)/, '').trim()).filter(Boolean);
    if (!titles.length) throw new Error('Вставьте список названий');
    summary.textContent = 'Ищу фильмы в базе…';
    const found = await api('/franchise/match', 'POST', {titles});
    have = own ? new Set(await api('/channels/' + encodeURIComponent(own) + '/pool-ids')) : new Set();
    lines = found.map(item => {
      const make = (film, kind, checked) => {
        const box = el('input', {type: 'checkbox', checked});
        box.addEventListener('change', count);
        return {film, kind, box};
      };
      const exact = item.status === 'found';
      const rows = [...item.candidates.map(film => make(film, exact ? '' : item.status === 'similar' ? 'похожее название' : 'вариант', exact && !mark(film.id))),
        ...(item.related || []).map(film => make(film, 'другая часть или версия', false))];
      return {item, rows};
    });
    await fillTargets();
    paint();
  };
  const create = async () => {
    const ids = [...new Set(lines.flatMap(line => line.rows.filter(row => row.box.checked).map(row => row.film.id)))];
    if (!ids.length) throw new Error('Нечего добавлять: отметьте фильмы');
    if (own) {
      const done = await api('/channels/' + encodeURIComponent(own) + '/pool', 'POST', {film_ids: ids, place: placeSelect.value});
      const text2 = `Добавлено новых фильмов: ${done.added}` + (done.moved ? `, переставлено уже имевшихся: ${done.moved}` : '') + '.';
      tell(text2 + ' EPG канала пересоберётся через 2–3 минуты.');
      if (options.onDone) await options.onDone();
      have = new Set(await api('/channels/' + encodeURIComponent(own) + '/pool-ids'));
      paint();
      await showOrder(ids, text2);
      return;
    }
    if (target.value) {
      await api('/channels/' + encodeURIComponent(target.value) + '/pool', 'POST', {film_ids: ids});
      tell(`Добавлено фильмов: ${ids.length}. EPG канала пересоберётся через 2–3 минуты.`);
    } else {
      const name = nameInput.value.trim();
      if (name.length < 2) throw new Error('Введите название канала');
      await api('/franchise/channel', 'POST', {film_ids: ids, name, ordered: true, start: startBox.checked, shuffle: shuffleBox.checked});
      tell(`Канал «${name}» создан (${ids.length} фильмов). ` + (startBox.checked ? 'Он запущен.' : 'Он не запущен: проверьте фильмы ниже и запустите.'));
    }
    await fillTargets();
  };
  const head = own ? [el('h3', {}, 'Добавить фильмы списком'),
    el('p', {className: 'muted'}, 'Вставьте названия фильмов (список от Claude, с сайта, из файла): они найдутся в вашей базе. Отметьте нужные и выберите, куда их поставить: в начало, в конец или вперемешку со всем списком.')]
    : [el('h2', {}, 'Канал из списка (от Claude, с сайта, из файла)'),
    el('p', {className: 'muted'}, 'Вставьте названия фильмов: список, который вам составил Claude, или скопированный с сайта. Они ищутся в вашей базе, нашедшиеся можно отметить и собрать из них канал. ' +
      'Канал появится в списке «Кинофраншизы и свои списки»: название потом можно поменять, фильмы добавлять сюда же или из каталога.')];
  const tailParts = own ? [bar(placeSelect), bar(action('Добавить отмеченное в этот канал', create, true))]
    : [bar(target, nameInput), el('label', {}, shuffleBox, ' Вперемешку (каждый фильм раз за круг), иначе по порядку списка'),
      el('label', {}, startBox, ' Сразу запустить канал'), bar(action('Создать канал / добавить отмеченное', create, true))];
  const body = [...head, text, bar(action('Найти фильмы в базе', search, true)), summary, list, ...tailParts, orderBox];
  return {node: own ? el('div', {className: 'stack'}, ...body) : card(...body), mount: null, showOrder};
}
