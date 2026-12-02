// Раздел «EPG KIT»: наборы каналов, импорт конфигурации KIT, сбор программы с сайтов и выдача XMLTV.
import {action, api, bar, card, check, copy, el, field, form, grid, select, submit, table, tell, upload} from './common.js';

const FULL = {day: '2-digit', month: '2-digit', year: 'numeric', hour: '2-digit', minute: '2-digit'};
const TIME_ONLY = {hour: '2-digit', minute: '2-digit'};
const stamp = v => v ? new Date(v * 1000).toLocaleString('ru-RU', FULL) : '—';
const num = v => v == null ? '—' : Number(v).toLocaleString('ru-RU');
const heading = (title, ...actions) => el('div', {className: 'bar spread'}, el('h1', {}, title), bar(...actions));
const muted = text => el('p', {className: 'muted'}, text);
const bytes = v => {
  if (v == null) return '—';
  const u = ['Б', 'КБ', 'МБ', 'ГБ'];
  let n = Number(v), i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return (n >= 100 || i === 0 ? n.toFixed(0) : n.toFixed(1)) + ' ' + u[i];
};

function ago(seconds) {
  if (seconds == null) return '';
  const s = Math.max(0, Math.round(Date.now() / 1000 - seconds));
  if (s < 90) return 'только что';
  if (s < 5400) return Math.round(s / 60) + ' мин назад';
  if (s < 172800) return Math.round(s / 3600) + ' ч назад';
  return Math.round(s / 86400) + ' дн. назад';
}

function freshnessBadge(pack) {
  if (pack.running) {
    const box = el('span', {className: 'epg-status'}, '⏳ Идёт сбор…');
    box.dataset.state = 'wait';
    return box;
  }
  if (!pack.last_build_at) {
    const box = el('span', {className: 'epg-status'}, 'Ещё не собирался');
    box.dataset.state = 'wait';
    return box;
  }
  const ageH = (Date.now() / 1000 - pack.last_build_at) / 3600;
  const text = 'обновлён ' + ago(pack.last_build_at) + ' (' + stamp(pack.last_build_at) + ')';
  const box = el('span', {className: 'epg-status'}, (pack.last_build_ok === 0 ? '✗ Ошибка · ' : ageH < 26 ? '✓ ' : '⚠ ') + text);
  if (pack.last_build_ok === 0 || ageH >= 72) box.dataset.state = 'late';
  else if (ageH >= 26) box.dataset.state = 'wait';
  else box.dataset.state = 'done';
  return box;
}

const urlCell = url => el('div', {className: 'bar'}, el('code', {}, url), action('Копировать', () => copy(url)));

// ---------- список наборов (#epg/kit) ----------
async function packsListView() {
  let data = await api('/kit/packs');
  const holder = el('div', {className: 'stack'});
  const modalHost = el('div', {className: 'stack'});
  let timer = null;

  function openNewPack() {
    modalHost.replaceChildren(card(
      el('h2', {}, 'Новый набор каналов'),
      form(async fd => {
        const title = String(fd.get('title') || '').trim();
        const slug = String(fd.get('slug') || '').trim() || null;
        const tz = String(fd.get('tz') || 'Europe/Kyiv').trim();
        const schedule_hours = String(fd.get('schedule_hours') || '9').trim();
        const stalker_prefix = String(fd.get('stalker_prefix') || '').trim();
        const created = await api('/kit/packs', 'POST', {title, slug, tz, schedule_hours, stalker_prefix});
        tell('Набор «' + created.title + '» создан');
        location.hash = '#epg/kit/' + created.id;
      },
      grid(
        field('Название набора (например, Украина или Италия)', 'title', '', {required: true, placeholder: 'Украина'}),
        field('Короткое имя файла (латиницей, можно пусто)', 'slug', '', {placeholder: 'ukraine'}),
        field('Часовой пояс', 'tz', 'Europe/Kyiv', {placeholder: 'Europe/Kyiv'}),
        field('Час ежедневного сбора (0–23, можно несколько через запятую)', 'schedule_hours', '9', {placeholder: '9'}),
        field('Префикс ID каналов на выходе (добавится к каждому каналу в XML, например UA_)', 'stalker_prefix', '', {placeholder: 'UA_'}),
      ),
      bar(submit('Создать набор'), action('Отмена', () => modalHost.replaceChildren()))),
    ));
  }

  function openImport() {
    const fileInput = el('input', {type: 'file', name: 'zip', accept: '.zip'});
    const packOptions = [['', 'Создать новый набор'], ...data.packs.map(p => [String(p.id), 'Дополнить: ' + p.title])];
    modalHost.replaceChildren(card(
      el('h2', {}, 'Импорт из «КИТ Интернет телепрограмма»'),
      muted('Загрузите ZIP-архив папки программы KIT (внутри settings.xml, epg.db и папка Providers) или укажите путь к папке на сервере. Папку Chromium.x64 и exe класть в архив не нужно — так архив в десятки раз меньше. Повторный импорт дополняет существующий набор, сохраняя адреса каналов.'),
      form(async fd => {
        const title = String(fd.get('title') || '').trim();
        const slug = String(fd.get('slug') || '').trim();
        const packId = String(fd.get('pack_id') || '').trim();
        const serverPath = String(fd.get('path') || '').trim();
        const file = fileInput.files?.[0];
        let res;
        if (file) {
          const qs = new URLSearchParams();
          if (title) qs.set('title', title);
          if (slug) qs.set('slug', slug);
          if (packId) qs.set('pack_id', packId);
          res = await upload('/kit/import' + (qs.toString() ? '?' + qs : ''), file);
        } else if (serverPath) {
          res = await api('/kit/import', 'POST', {
            path: serverPath,
            ...(title ? {title} : {}),
            ...(slug ? {slug} : {}),
            ...(packId ? {pack_id: Number(packId)} : {}),
          });
        } else {
          throw new Error('Выберите ZIP-архив или укажите путь к папке на сервере');
        }
        tell(`Импортировано: скриптов ${res.providers_imported}, каналов ${res.channels_processed}`);
        modalHost.replaceChildren();
        location.hash = '#epg/kit/' + res.pack.id;
      },
      grid(
        select('Куда импортировать', 'pack_id', packOptions, ''),
        field('Название нового набора (если создаётся новый)', 'title', '', {placeholder: 'Украина'}),
        field('Короткое имя файла (латиницей, необязательно)', 'slug', '', {placeholder: 'ukraine'}),
      ),
      el('label', {}, 'ZIP-архив папки KIT', fileInput),
      field('Или путь к папке KIT на сервере', 'path', '', {placeholder: '/opt/kit/UKRAINE'}),
      bar(submit('Импортировать'), action('Отмена', () => modalHost.replaceChildren()))),
    ));
  }

  function paint() {
    const packs = data.packs || [];
    if (!packs.length) {
      holder.replaceChildren(card(el('p', {className: 'empty'}, 'Наборов пока нет. Нажмите «Импорт KIT» или «Новый набор».')));
    } else {
      const rows = packs.map(p => [
        el('div', {className: 'stack'},
          el('a', {href: '#epg/kit/' + p.id}, el('strong', {}, p.title)),
          el('span', {className: 'muted'}, (p.enabled ? 'включён' : 'выключен') + ' · пояс ' + p.tz + ' · сбор в ' + p.schedule_hours + ':00')),
        el('code', {}, p.slug),
        p.file?.gz_exists || p.file?.xml_exists ? urlCell(p.file.gz_exists ? p.file.gz_url : p.file.xml_url) : el('span', {className: 'muted'}, 'файл ещё не собран'),
        num(p.channels_count),
        num(p.programmes_count),
        freshnessBadge(p),
        bar(
          action('Собрать', async () => {
            await api('/kit/packs/' + p.id + '/build', 'POST');
            tell('Запущен сбор для «' + p.title + '»');
            data = await api('/kit/packs');
            paint();
          }, true),
          el('a', {href: '#epg/kit/' + p.id, className: 'button'}, 'Открыть'),
        ),
      ]);
      holder.replaceChildren(card(table(['Набор', 'Slug', 'Адрес файла', 'Каналов', 'Передач', 'Обновление', ''], rows)));
    }
    clearInterval(timer);
    if (packs.some(p => p.running)) {
      timer = setInterval(async () => {
        try { data = await api('/kit/packs'); } catch { return; }
        paint();
      }, 2500);
    }
  }

  paint();
  return {
    node: el('div', {className: 'stack'},
      heading('EPG KIT',
        action('Импорт KIT', openImport, true),
        action('Новый набор', openNewPack),
        action('Обновить', async () => { data = await api('/kit/packs'); paint(); })),
      muted('Автоматический сбор телепрограммы с сайтов по скриптам KIT или готовых XMLTV и раздача файлов для Stalker-портала.'),
      howItWorks(true),
      modalHost,
      holder),
    dispose: () => clearInterval(timer),
  };
}

// ---------- справка: принцип работы (как в программе «КИТ Интернет телепрограмма») ----------
function howItWorks(open) {
  const li = (...c) => el('li', {}, ...c);
  return el('details', open ? {open: true} : {}, el('summary', {}, 'Как это работает и где что нажимать'),
    card(el('div', {className: 'stack'},
      el('p', {}, el('strong', {}, 'Принцип — как в КИТ, только на сервере. '),
        'Панель сама заходит на сайты телепрограмм по скриптам KIT, собирает передачи примерно на неделю вперёд и склеивает их в один готовый файл XMLTV для каждого набора.'),
      el('p', {}, el('strong', {}, 'Что на входе:')),
      el('ul', {},
        li(el('strong', {}, 'Набор'), ' — одна страна, категория или кинозал = один готовый файл (Украина, Италия, «Кино» …). Название задаёте вы.'),
        li(el('strong', {}, 'Источник'), ' — сайт, откуда берётся программа (скрипт из KIT) или готовый XMLTV по ссылке. В одном наборе их может быть несколько.'),
        li(el('strong', {}, 'Канал'), ' — привязан к источнику, у него есть номер на сайте и латинский ID в XML. Если в «Настройках набора» задан префикс (UA_), он добавляется к ID каждого канала на выходе: UA_1plus1-ukraina. ID не меняйте без нужды: по нему Сталкер находит канал.')),
      el('p', {}, el('strong', {}, 'Как загрузить из KIT:'), ' кнопка «Импорт KIT» → ZIP с тремя вещами из папки KIT: settings.xml, epg.db и папка Providers (exe и Chromium не нужны). Всё останется в панели насовсем; повторный импорт дополняет набор, не дублируя.'),
      el('p', {}, el('strong', {}, 'Что нажимать:')),
      el('ul', {},
        li(el('strong', {}, 'Собрать сейчас'), ' — собрать весь набор прямо сейчас (вверху страницы набора). Идёт по очереди, с паузами между запросами, чтобы не нагружать сайты и «Эфир».'),
        li(el('strong', {}, 'Проверить'), ' (у источника, вкладка «Источники») — собрать только этот источник и увидеть, работает ли он. Ошибка пишется рядом.'),
        li(el('strong', {}, 'Каналы с сайта'), ' — подтянуть с сайта весь список его каналов и добавить новые в набор (так находятся новые каналы). Уже добавленные не дублируются.'),
        li(el('strong', {}, 'Ежедневное обновление'), ' — «Настройки набора» → «Час автосбора» (например 9 или 4,16) и галка «Включён автосбор по расписанию» → «Сохранить». Раз в сутки панель сама пересоберёт набор в этот час.'),
        li('Каналы красным — у них нет программы или она короче 3 суток; «Показать только красные» (вкладка «Каналы»).')),
      el('p', {}, el('strong', {}, 'Что на выходе и где готовый файл:'), ' вкладка «Файл» — адрес вида https://panel.mlist.bid/kit/<slug>.xml.gz (и .xml). Его и берёт Сталкер/плеер. Пока набор не собран — «файл ещё не сформирован». Неудачный сбор не стирает прежний готовый файл.'),
      el('p', {}, el('strong', {}, 'Сколько собирается:'), ' зависит от числа каналов и сайтов (ориентир — минуты на набор). Каждый сбор записывается во вкладке «Сборы»: начало, длительность, ошибки. По первому сбору видно, сколько занимает ваш набор.'))));
}

// ---------- страница одного набора (#epg/kit/<id>[/<tab>]) ----------
async function packDetailView(packId, initialTab = 'guide') {
  let pack = await api('/kit/packs/' + packId);
  let tab = initialTab || 'guide';
  let onlyBad = false;
  const body = el('div', {className: 'stack'});
  const topBox = el('div', {className: 'stack'});
  let timer = null;

  const tabsList = [
    ['guide', 'Телепрограмма'],
    ['sources', 'Источники'],
    ['channels', 'Каналы и ID'],
    ['runs', 'Сборы'],
    ['file', 'Файл'],
  ];

  function paintHeader() {
    const nav = el('nav', {className: 'bar', 'aria-label': 'Вкладки набора'},
      tabsList.map(([id, title]) => el('button', {
        type: 'button',
        className: tab === id ? 'badge success' : 'badge',
        onclick: () => { tab = id; paintHeader(); paintTab(); },
      }, title)));
    const st = pack.stats || {};
    topBox.replaceChildren(
      heading(pack.title,
        action(pack.running ? 'Идёт сбор…' : 'Собрать сейчас', async () => {
          await api('/kit/packs/' + packId + '/build', 'POST');
          tell('Сбор набора запущен в фоне');
          pack = await api('/kit/packs/' + packId);
          paintHeader();
          paintTab();
        }, true),
        el('a', {href: '#epg/kit', className: 'button'}, '← Все наборы')),
      bar(
        el('code', {}, pack.slug),
        pack.stalker_prefix ? el('span', {className: 'muted'}, 'префикс в XML: ' + pack.stalker_prefix) : null,
        freshnessBadge(pack),
        el('span', {className: 'muted'}, `Каналов: ${num(st.channels)} · Передач: ${num(st.programmes)}`),
        st.missing ? el('span', {className: 'bad'}, `Без программы: ${st.missing}`) : null,
      ),
      howItWorks(false),
      el('details', {}, el('summary', {}, 'Настройки набора'),
        card(form(async fd => {
          pack = await api('/kit/packs/' + packId, 'PATCH', {
            title: String(fd.get('title') || '').trim(),
            slug: String(fd.get('slug') || '').trim(),
            tz: String(fd.get('tz') || '').trim(),
            schedule_hours: String(fd.get('schedule_hours') || '').trim(),
            stalker_prefix: String(fd.get('stalker_prefix') || '').trim(),
            enabled: fd.get('enabled') === 'on',
          });
          tell('Настройки набора сохранены');
          pack = await api('/kit/packs/' + packId);
          paintHeader();
        },
        grid(
          field('Название', 'title', pack.title, {required: true}),
          field('Slug файла', 'slug', pack.slug, {required: true}),
          field('Часовой пояс', 'tz', pack.tz),
          field('Час автосбора (0–23, можно несколько через запятую)', 'schedule_hours', pack.schedule_hours),
          field('Префикс ID каналов на выходе (добавляется к каждому каналу в XML, например UA_; пусто — без префикса)', 'stalker_prefix', pack.stalker_prefix || ''),
        ),
        check('Включён автосбор по расписанию', 'enabled', pack.enabled),
        bar(submit('Сохранить'), action('Удалить набор', async () => {
          if (!confirm('Удалить набор «' + pack.title + '» и все его каналы?')) return;
          await api('/kit/packs/' + packId, 'DELETE');
          tell('Набор удалён');
          location.hash = '#epg/kit';
        }))))),
      nav,
    );
  }

  async function renderSources() {
    const provData = await api('/kit/providers');
    const providers = provData.providers || [];
    const sources = pack.sources || [];
    const rows = sources.map(s => {
      const ok = s.last_ok === 1;
      const bad = s.last_ok === 0;
      const statusEl = !s.enabled ? el('span', {className: 'muted'}, 'выключен')
        : ok ? el('span', {className: 'ok'}, '✓ работает')
          : bad ? el('span', {className: 'bad'}, '✗ ошибка')
            : el('span', {className: 'muted'}, 'ещё не запускался');
      const errLines = s.last_error ? String(s.last_error).split('\n').filter(Boolean) : [];
      const shortLine = errLines.length ? (errLines[0].length > 110 ? errLines[0].slice(0, 110) + '…' : errLines[0]) : '';
      const errText = errLines.length ? el('details', {},
        el('summary', {className: 'bad', style: 'cursor:pointer'}, shortLine + (errLines.length > 1 ? `  (+ ещё причин: ${errLines.length - 1})` : '')),
        el('div', {className: 'bad', style: 'white-space:pre-line;max-height:12rem;overflow:auto;font-size:.85em'}, errLines.join('\n')),
        el('div', {className: 'muted'}, 'По каждому каналу — вкладка «Сборы».')) : null;
      return [
        el('div', {className: 'stack'}, el('strong', {}, s.name),
          el('span', {className: 'muted'}, s.kind === 'kit' ? 'Сайт (KIT): ' + (s.provider_key || '—') : 'Готовый XMLTV: ' + (s.config?.url || '—'))),
        el('div', {className: 'stack'}, statusEl, errText),
        s.last_run_at ? stamp(s.last_run_at) : '—',
        `${num(s.last_channels)} / ${num(s.last_programmes)}`,
        bar(
          action('Проверить', async () => {
            await api('/kit/sources/' + s.id + '/run', 'POST');
            tell('Проверка источника «' + s.name + '» запущена');
            pack = await api('/kit/packs/' + packId);
            renderSources();
          }, true),
          s.kind === 'kit' ? action('Каналы с сайта', async () => {
            if (!confirm('Загрузить с сайта список всех каналов источника «' + s.name + '» и добавить их в набор? Уже добавленные каналы не дублируются.')) return;
            const r = await api('/kit/sources/' + s.id + '/discover', 'POST');
            tell('Каналов добавлено или обновлено: ' + r.added_or_updated);
            pack = await api('/kit/packs/' + packId);
            paintHeader();
            renderSources();
          }) : null,
          action(s.enabled ? 'Выключить' : 'Включить', async () => {
            await api('/kit/sources/' + s.id, 'PATCH', {enabled: !s.enabled});
            pack = await api('/kit/packs/' + packId);
            paintHeader();
            renderSources();
          }),
          action('Переименовать', async () => {
            const next = prompt('Новое название источника:', s.name);
            if (!next || !next.trim()) return;
            await api('/kit/sources/' + s.id, 'PATCH', {name: next.trim()});
            pack = await api('/kit/packs/' + packId);
            renderSources();
          }),
          action('Удалить', async () => {
            if (!confirm('Удалить источник «' + s.name + '» и его каналы?')) return;
            await api('/kit/sources/' + s.id, 'DELETE');
            pack = await api('/kit/packs/' + packId);
            paintHeader();
            renderSources();
          }),
        ),
      ];
    });

    const addBox = card(
      el('h3', {}, 'Добавить источник'),
      form(async fd => {
        const kind = String(fd.get('kind') || 'xmltv');
        const name = String(fd.get('name') || '').trim();
        const provider_key = kind === 'kit' ? String(fd.get('provider_key') || '').trim() : null;
        const url = String(fd.get('url') || '').trim();
        if (kind === 'xmltv' && !url) throw new Error('Укажите ссылку на XMLTV');
        if (kind === 'kit' && !provider_key) throw new Error('Выберите скрипт KIT');
        await api('/kit/packs/' + packId + '/sources', 'POST', {
          name: name || provider_key || url,
          kind,
          provider_key,
          config: kind === 'xmltv' ? {url} : {region: String(fd.get('region') || '1')},
        });
        tell('Источник добавлен');
        pack = await api('/kit/packs/' + packId);
        paintHeader();
        renderSources();
      },
      grid(
        select('Тип источника', 'kind', [['xmltv', 'Готовый XMLTV по ссылке'], ['kit', 'Сайт по скрипту KIT']], 'xmltv'),
        field('Название', 'name', '', {placeholder: 'Например, vsetv.com'}),
        select('Скрипт KIT (для типа KIT)', 'provider_key',
          [['', '— выберите —'], ...providers.map(p => [p.key, p.title])], ''),
        field('Ссылка на XMLTV (.xml / .xml.gz)', 'url', '', {placeholder: 'https://example.com/epg.xml.gz'}),
      ),
      bar(submit('Добавить источник'))),
    );

    const addChannelBox = sources.length ? card(
      el('h3', {}, 'Добавить канал вручную'),
      muted('Номер канала на сайте — то, что подставляется в адрес страницы программы (для vsetv.com это число, для итальянских сайтов — часть адреса). Для XMLTV-источника — id канала в том файле.'),
      form(async fd => {
        const sourceId = String(fd.get('source_id') || '');
        await api('/kit/sources/' + sourceId + '/channels', 'POST', {
          name: String(fd.get('name') || '').trim(),
          source_number: String(fd.get('source_number') || '').trim(),
          region: String(fd.get('region') || '').trim() || null,
          slug: String(fd.get('slug') || '').trim() || null,
        });
        tell('Канал добавлен');
        pack = await api('/kit/packs/' + packId);
        paintHeader();
        renderSources();
      },
      grid(
        select('Источник', 'source_id', sources.map(s => [String(s.id), s.name]), String(sources[0].id)),
        field('Название канала', 'name', '', {required: true, placeholder: '1+1 Україна'}),
        field('Номер канала на сайте', 'source_number', '', {required: true, placeholder: '1805'}),
        field('Регион сайта (необязательно)', 'region', '', {placeholder: '2'}),
        field('ID в XMLTV латиницей (необязательно — сделаю сам)', 'slug', '', {placeholder: '1plus1-ukraina'}),
      ),
      bar(submit('Добавить канал'))),
    ) : null;

    body.replaceChildren(
      card(rows.length ? table(['Источник', 'Статус', 'Последний запуск', 'Каналов / передач', 'Действия'], rows)
        : el('p', {className: 'empty'}, 'Источников пока нет. Добавьте источник ниже или импортируйте папку KIT.')),
      addBox,
      addChannelBox,
    );
  }

  async function renderChannels() {
    const res = await api('/kit/packs/' + packId + '/channels');
    const all = res.channels || [];
    const list = onlyBad ? all.filter(c => c.enabled && (c.no_programmes || c.short_programmes)) : all;
    const prefix = pack.stalker_prefix || '';
    const rows = list.map(c => {
      const noProg = c.no_programmes;
      const shortProg = !noProg && c.short_programmes;
      const slugInput = el('input', {value: c.slug, style: 'min-width:10rem'});
      const nameInput = el('input', {value: c.name, style: 'min-width:12rem'});
      const until = c.last_programme_at ? stamp(c.last_programme_at) : 'нет программы';
      const statusNode = noProg ? el('span', {className: 'bad'}, 'нет программы')
        : shortProg ? el('span', {className: 'bad'}, 'до ' + until + ' (<3 дн.)')
          : el('span', {className: 'ok'}, 'до ' + until);
      return [
        el('div', {className: 'stack'}, slugInput, prefix ? el('span', {className: 'muted'}, 'в XML: ' + prefix + c.slug) : null),
        nameInput,
        el('div', {className: 'stack'}, c.source_name || '—', el('span', {className: 'muted'}, 'на сайте: ' + (c.source_number || '—'))),
        noProg ? el('span', {className: 'bad'}, '0') : num(c.programmes_count),
        statusNode,
        bar(
          action('Сохранить', async () => {
            await api('/kit/channels/' + c.id, 'PATCH', {
              name: nameInput.value.trim(),
              slug: slugInput.value.trim(),
            });
            tell('Канал сохранён');
            renderChannels();
          }),
          action(c.enabled ? 'Выкл' : 'Вкл', async () => {
            await api('/kit/channels/' + c.id, 'PATCH', {enabled: !c.enabled});
            renderChannels();
          }),
          action('Удалить', async () => {
            if (!confirm('Удалить канал «' + c.name + '» из набора вместе с его программой?')) return;
            await api('/kit/channels/' + c.id, 'DELETE');
            renderChannels();
          }),
        ),
      ];
    });
    const filterBtn = action(onlyBad ? 'Показать все каналы' : 'Показать только красные', () => { onlyBad = !onlyBad; renderChannels(); });
    const summary = el('p', {},
      'Всего каналов: ', el('strong', {}, num(all.length)),
      ' · ',
      el('span', {className: res.missing_count ? 'bad' : 'ok'}, `без программы: ${res.missing_count}`),
      res.short_count > res.missing_count ? el('span', {className: 'bad'}, ` · короче 3 суток: ${res.short_count - res.missing_count}`) : null,
    );
    body.replaceChildren(card(bar(summary, filterBtn),
      rows.length ? table(['Slug (ID в XMLTV)', 'Название', 'Источник', 'Передач', 'Программа есть до', 'Действия'], rows)
        : el('p', {className: 'empty'}, 'Каналов пока нет.')));
  }

  async function renderGuide() {
    // Экран «как в КИТ»: слева источники и каналы с отметками Ok/Er, сверху день и категория, справа программа дня, внизу описание.
    const tz = pack.tz || 'Europe/Kyiv';
    const chRes = await api('/kit/packs/' + packId + '/channels');
    const allChannels = chRes.channels || [];
    if (!allChannels.length) {
      body.replaceChildren(card(el('p', {className: 'empty'}, 'В этом наборе пока нет каналов. Импортируйте папку KIT или добавьте источник.')));
      return;
    }
    const todayIn = () => new Date().toLocaleDateString('sv-SE', {timeZone: tz});
    const addDays = (iso, n) => { const d = new Date(iso + 'T12:00:00Z'); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
    const dayLabel = iso => {
      const d = new Date(iso + 'T12:00:00Z');
      const dd = String(d.getUTCDate()).padStart(2, '0');
      const mon = ['янв', 'фев', 'мар', 'апр', 'мая', 'июн', 'июл', 'авг', 'сен', 'окт', 'ноя', 'дек'][d.getUTCMonth()];
      const wd = ['Вс', 'Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб'][d.getUTCDay()];
      return `${dd} ${mon} (${wd})`;
    };
    const hhmm = ts => new Date(ts * 1000).toLocaleTimeString('ru-RU', {hour: '2-digit', minute: '2-digit', timeZone: tz});
    const chip = c => {
      if (!c.enabled) return el('span', {className: 'badge', style: 'min-width:2.4rem;text-align:center'}, 'выкл');
      if (c.no_programmes) return el('span', {className: 'badge alert', style: 'min-width:2.4rem;text-align:center'}, 'Er');
      if (c.short_programmes) return el('span', {className: 'badge', style: 'min-width:2.4rem;text-align:center;color:#e0a800'}, 'мало');
      return el('span', {className: 'badge success', style: 'min-width:2.4rem;text-align:center'}, 'Ok');
    };

    let sourceId = 0;          // 0 = все источники
    let channelId = allChannels[0].id;
    let day = todayIn();
    let category = '';
    let filter = '';
    let programmes = [];
    let selected = -1;

    const sources = pack.sources || [];
    const sourceSel = el('select', {style: 'width:100%'},
      el('option', {value: '0'}, 'Все источники (' + allChannels.length + ')'),
      sources.map(sr => el('option', {value: String(sr.id)}, sr.name)));
    const filterInput = el('input', {placeholder: 'Фильтр по названию', style: 'width:100%'});
    const channelBox = el('div', {style: 'max-height:62vh;overflow:auto;border:1px solid var(--border,#2a3350);border-radius:8px'});
    const daySel = el('select', {});
    const catSel = el('select', {});
    const progBox = el('div', {style: 'max-height:46vh;overflow:auto;border:1px solid var(--border,#2a3350);border-radius:8px;font-variant-numeric:tabular-nums'});
    const descBox = el('div', {style: 'min-height:6rem;max-height:18vh;overflow:auto;border:1px solid var(--border,#2a3350);border-radius:8px;padding:.6rem .8rem'});
    const infoLine = el('div', {className: 'muted'});

    function fillDays() {
      const t = todayIn();
      const opts = [];
      for (let i = -1; i <= 9; i++) { const iso = addDays(t, i); opts.push(el('option', {value: iso}, dayLabel(iso))); }
      daySel.replaceChildren(...opts);
      daySel.value = day;
    }

    function visibleChannels() {
      const q = filter.trim().toLowerCase();
      return allChannels.filter(c => (!sourceId || c.source_id === sourceId) && (!q || (c.name || '').toLowerCase().includes(q) || (c.slug || '').toLowerCase().includes(q)));
    }

    function paintChannels() {
      const list = visibleChannels();
      channelBox.replaceChildren(...list.map(c => el('div', {
        style: 'display:flex;gap:.5rem;align-items:center;padding:.3rem .6rem;cursor:pointer;' + (c.id === channelId ? 'background:rgba(99,102,241,.35);' : ''),
        onclick: () => { channelId = c.id; selected = -1; paintChannels(); loadDay(); },
      }, chip(c), el('span', {}, c.name))));
      if (!list.length) channelBox.replaceChildren(el('p', {className: 'empty', style: 'padding:.6rem'}, 'Нет каналов по фильтру.'));
    }

    function paintDesc() {
      const p = selected >= 0 ? shown()[selected] : null;
      if (!p) { descBox.replaceChildren(el('span', {className: 'muted'}, 'Выберите передачу — здесь появится её описание.')); return; }
      const meta = [p.category, p.year, p.country, p.rating].filter(Boolean).join(' · ');
      descBox.replaceChildren(
        el('div', {}, el('strong', {}, `${hhmm(p.start_utc)}–${hhmm(p.stop_utc)}  ${p.title}${p.series ? ' ' + p.series : ''}`)),
        meta ? el('div', {className: 'muted'}, meta) : null,
        el('div', {style: 'margin-top:.4rem;white-space:pre-line'}, p.description || 'Описания нет.'));
    }

    const shown = () => programmes.filter(p => !category || p.category === category);

    function paintProgrammes() {
      const list = shown();
      if (!list.length) {
        progBox.replaceChildren(el('p', {className: 'empty', style: 'padding:.6rem'}, 'На выбранный день передач нет.'));
        paintDesc();
        return;
      }
      progBox.replaceChildren(...list.map((p, i) => el('div', {
        style: 'display:flex;gap:1rem;padding:.25rem .6rem;cursor:pointer;' + (i === selected ? 'background:rgba(99,102,241,.35);' : ''),
        onclick: () => { selected = i; paintProgrammes(); },
      }, el('span', {className: 'muted', style: 'white-space:nowrap'}, dayLabel(day)), el('span', {style: 'white-space:nowrap'}, hhmm(p.start_utc)), el('span', {}, p.title + (p.series ? ' ' + p.series : '')))));
      paintDesc();
    }

    async function loadDay() {
      const c = allChannels.find(x => x.id === channelId);
      infoLine.textContent = c ? `${c.name} · передач в наборе: ${num(c.programmes_count)}` + (c.last_programme_at ? ' · программа есть до ' + new Date(c.last_programme_at * 1000).toLocaleString('ru-RU', {timeZone: tz, day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit'}) : ' · программы нет') : '';
      progBox.replaceChildren(el('p', {className: 'empty', style: 'padding:.6rem'}, 'Загрузка…'));
      const g = await api(`/kit/channels/${channelId}/guide?day=${encodeURIComponent(day)}`);
      programmes = g.programmes || [];
      const cats = [...new Set(programmes.map(p => p.category).filter(Boolean))];
      catSel.replaceChildren(el('option', {value: ''}, '<Категория>'), ...cats.map(x => el('option', {value: x}, x)));
      if (!cats.includes(category)) category = '';
      catSel.value = category;
      paintProgrammes();
    }

    sourceSel.addEventListener('change', () => { sourceId = Number(sourceSel.value); const l = visibleChannels(); if (l.length && !l.some(c => c.id === channelId)) { channelId = l[0].id; loadDay(); } paintChannels(); });
    filterInput.addEventListener('input', () => { filter = filterInput.value; paintChannels(); });
    daySel.addEventListener('change', () => { day = daySel.value; selected = -1; loadDay(); });
    catSel.addEventListener('change', () => { category = catSel.value; selected = -1; paintProgrammes(); });
    const shift = n => { day = addDays(day, n); fillDays(); if (![...daySel.options].some(o => o.value === day)) { day = daySel.options[daySel.options.length - 1].value; } daySel.value = day; selected = -1; loadDay(); };

    fillDays();
    body.replaceChildren(card(
      el('div', {style: 'display:grid;grid-template-columns:minmax(220px,300px) 1fr;gap:1rem;align-items:start'},
        el('div', {className: 'stack'}, sourceSel, filterInput, channelBox),
        el('div', {className: 'stack'},
          bar(action('◀', () => shift(-1)), daySel, action('▶', () => shift(1)), catSel),
          infoLine, progBox, descBox)),
    ));
    paintChannels();
    await loadDay();
  }

  async function renderRuns() {
    const res = await api('/kit/runs?pack=' + packId);
    const runs = res.runs || [];
    const rows = runs.map(r => {
      const dur = r.finished_at && r.started_at ? Math.max(0, Math.round(r.finished_at - r.started_at)) + ' с' : 'идёт…';
      const status = r.finished_at == null ? 'идёт' : r.ok ? el('span', {className: 'ok'}, '✓ успешно') : el('span', {className: 'bad'}, '✗ с ошибками');
      const errs = r.errors?.length ? el('details', {}, el('summary', {className: 'bad'}, `Ошибок: ${r.errors.length}`),
        el('ul', {}, r.errors.slice(0, 200).map(e => el('li', {}, [e.source, e.channel, e.error].filter(Boolean).join(' · '), e.url ? el('div', {className: 'muted'}, e.url) : null, e.detail ? el('div', {className: 'muted'}, 'тех. подробности: ' + e.detail) : null)))) : '—';
      return [stamp(r.started_at), dur, r.source_name || 'Весь набор', status, `${num(r.channels)} / ${num(r.programmes)}`, errs];
    });
    body.replaceChildren(card(
      rows.length ? table(['Начало', 'Длительность', 'Объём', 'Статус', 'Каналов / передач', 'Ошибки'], rows)
        : el('p', {className: 'empty'}, 'Сборов пока не было.')));
  }

  async function renderFile() {
    const f = pack.file || {};
    body.replaceChildren(
      card(
        el('h2', {}, 'Готовый файл XMLTV'),
        table(['Параметр', 'Значение'], [
          ['Адрес .xml.gz (для Stalker)', urlCell(f.gz_url || '')],
          ['Адрес .xml', urlCell(f.xml_url || '')],
          ['Размер .xml / .xml.gz', `${bytes(f.xml_size)} / ${bytes(f.gz_size)}`],
          ['Время генерации', f.generated_at ? stamp(f.generated_at) + ' (' + ago(f.generated_at) + ')' : 'ещё не создан'],
        ]),
      ),
      f.xml_exists || f.gz_exists ? null : card(el('p', {className: 'empty'}, 'Файл ещё не сформирован. Нажмите «Собрать сейчас».')),
    );
  }

  async function paintTab() {
    if (tab === 'sources') await renderSources();
    else if (tab === 'channels') await renderChannels();
    else if (tab === 'guide') await renderGuide();
    else if (tab === 'runs') await renderRuns();
    else await renderFile();
  }

  function startPoll() {
    clearInterval(timer);
    if (pack.running) {
      timer = setInterval(async () => {
        try { pack = await api('/kit/packs/' + packId); } catch { return; }
        paintHeader();
        if (!pack.running) {
          clearInterval(timer);
          paintTab();
        }
      }, 2500);
    }
  }

  paintHeader();
  await paintTab();
  startPoll();

  return {
    node: el('div', {className: 'stack'}, topBox, body),
    dispose: () => clearInterval(timer),
  };
}

export function kitView(page) {
  const parts = page.split('/');
  const packId = parts[2] ? Number(parts[2]) : null;
  if (packId) return packDetailView(packId, parts[3] || 'guide');
  return packsListView();
}
