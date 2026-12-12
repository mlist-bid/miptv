// Раздел EPG → «Настройки EPG»: всё, что ограничивает нагрузку сбора программы на сервер и выбирает, откуда качать.
import {action, api, bar, card, el, tell} from './common.js';

export async function speedCard() {
  let sp = await api('/system/speed');
  const body = el('div', {});
  const draw = () => {
    const label = sp.down_mbit ? `Скачивание ${sp.down_mbit} Мбит/с, отдача ${sp.up_mbit} Мбит/с (замер ${new Date(Number(sp.at) * 1000).toLocaleString('ru-RU')}).` : 'Замера ещё не было.';
    const pct = el('input', {type: 'number', min: '5', max: '100', value: sp.pct, 'aria-label': 'Процент канала под EPG', style: 'width:5em'});
    const status = el('p', {className: 'muted', role: 'status'}, '');
    body.replaceChildren(
      el('p', {}, label),
      el('p', {className: 'muted'}, sp.limit_mbit ? `Сбор EPG сейчас ограничен: не быстрее ${sp.limit_mbit.toFixed(1)} Мбит/с.` : 'Сбор EPG не ограничен.'),
      bar(action('Замерить скорость (около 10 секунд)', async () => { status.textContent = 'Идёт замер… каналы на сервере могут на секунды притормозить.'; try { sp = await api('/system/speed/test', 'POST', {}); draw(); } catch (e) { status.textContent = 'Замер не удался: ' + e.message; } }, true)),
      el('p', {}, 'Отдавать сбору EPG не больше ', pct, ' % канала (100 — без ограничения). ',
        action('Сохранить', async () => { try { sp = await api('/system/speed/percent', 'PUT', {pct: Number(pct.value)}); draw(); } catch (e) { status.textContent = e.message; } })),
      status);
  };
  draw();
  return card(el('h2', {}, 'Скорость канала в интернет'), body,
    el('p', {className: 'muted'}, 'Замер идёт через speed.cloudflare.com. Лимит считается от замеренной скорости скачивания: например, 1000 Мбит/с и 20 % — сбор EPG не быстрее 200 Мбит/с, остальное остаётся каналам.'));
}

export async function proxyCard() {
  let px = await api('/system/proxy');
  const body = el('div', {});
  const draw = () => {
    const url = el('input', {type: 'text', placeholder: px.url_set ? px.url_masked + ' (сохранён; введите новый, чтобы заменить)' : 'http://логин:пароль@хост:порт', 'aria-label': 'Адрес прокси', style: 'width:100%'});
    const hosts = el('textarea', {rows: '4', 'aria-label': 'Сайты через прокси', style: 'width:100%', placeholder: 'bnt.bg\npinkx.eu'}, px.hosts);
    const status = el('pre', {className: 'muted', role: 'status', style: 'white-space:pre-wrap'}, '');
    body.replaceChildren(
      el('p', {}, px.url_set ? 'Прокси сохранён: ' + px.url_masked : 'Прокси не задан — все сайты качаются напрямую.'),
      el('label', {}, 'Адрес прокси', url),
      el('label', {}, 'Какие сайты качать через прокси (по одному в строке; «*» — все)', hosts),
      bar(
        action('Сохранить', async () => { try { px = await api('/system/proxy', 'PUT', {url: url.value, hosts: hosts.value}); draw(); } catch (e) { status.textContent = e.message; } }, true),
        action('Проверить', async () => { status.textContent = 'Проверяю…'; try { const r = await api('/system/proxy/test', 'POST', {}); status.textContent = 'Без прокси: ' + JSON.stringify(r.direct) + '\nЧерез прокси: ' + JSON.stringify(r.proxy) + '\n(должны быть разные IP-адреса)'; } catch (e) { status.textContent = e.message; } }),
        action('Убрать прокси', async () => { try { px = await api('/system/proxy', 'PUT', {url: '', clear: true, hosts: ''}); draw(); } catch (e) { status.textContent = e.message; } })),
      status);
  };
  draw();
  const ua = el('div', {});
  const drawUa = () => {
    const urls = el('textarea', {rows: '3', 'aria-label': 'Украинские прокси', style: 'width:100%', placeholder: px.ua_urls_masked?.length ? px.ua_urls_masked.join('\n') + '\n(сохранены; введите новые, чтобы заменить)' : 'http://логин:пароль@195.234.6.153:18888\nhttp://логин:пароль@195.234.6.155:18888'});
    const hosts = el('textarea', {rows: '3', 'aria-label': 'Сайты через украинские прокси', style: 'width:100%', placeholder: 'api-prosto-player.prosto.tv'}, px.ua_hosts || '');
    const status = el('pre', {className: 'muted', role: 'status', style: 'white-space:pre-wrap'}, '');
    const state = (px.ua_urls_masked || []).map((u, i) => u + (px.ua_alive?.[i] ? ' — отвечает' : ' — НЕ отвечает')).join('\n');
    ua.replaceChildren(el('h3', {}, 'Прокси с украинским IP (два сервера, запасной включается сам)'),
      el('pre', {className: 'muted', style: 'white-space:pre-wrap'}, state || 'Не заданы.'),
      el('label', {}, 'Адреса (по одному в строке: сначала основной, потом запасной)', urls),
      el('label', {}, 'Какие сайты качать через них (по одному в строке)', hosts),
      bar(
        action('Сохранить', async () => { try { px = await api('/system/proxy', 'PUT', {ua_urls: urls.value, ua_hosts: hosts.value}); drawUa(); } catch (e) { status.textContent = e.message; } }, true),
        action('Проверить оба', async () => { status.textContent = 'Проверяю…'; try { const r = await api('/system/proxy/test', 'POST', {ua: true}); status.textContent = Object.entries(r).map(([k, v]) => k + ': ' + JSON.stringify(v)).join('\n') + '\n(IP должны быть украинскими и разными)'; } catch (e) { status.textContent = e.message; } }),
        action('Убрать', async () => { try { px = await api('/system/proxy', 'PUT', {ua_urls: '', ua_hosts: '', ua_clear: true}); drawUa(); } catch (e) { status.textContent = e.message; } })),
      status);
  };
  drawUa();
  const md = el('div', {});
  const drawMd = () => {
    const url = el('input', {type: 'text', placeholder: px.md_url_set ? px.md_url_masked + ' (сохранён; введите новый, чтобы заменить)' : 'http://логин:пароль@143.246.223.135:18888', 'aria-label': 'Адрес прокси Молдовы', style: 'width:100%'});
    const hosts = el('textarea', {rows: '3', 'aria-label': 'Сайты через прокси Молдовы', style: 'width:100%', placeholder: 'api.okko.tv'}, px.md_hosts || '');
    const status = el('pre', {className: 'muted', role: 'status', style: 'white-space:pre-wrap'}, '');
    md.replaceChildren(el('h3', {}, 'Прокси «Молдова» (свой yai-proxy, 143.246.223.135)'),
      el('p', {className: 'muted'}, px.md_url_set ? px.md_url_masked + (px.md_alive ? ' — отвечает' : ' — НЕ отвечает') : 'Не задан.'),
      el('label', {}, 'Адрес', url),
      el('label', {}, 'Какие сайты качать через Молдову (по одному в строке; эти сайты идут через неё в первую очередь)', hosts),
      bar(
        action('Сохранить', async () => { try { px = await api('/system/proxy', 'PUT', {md_url: url.value, md_hosts: hosts.value}); drawMd(); } catch (e) { status.textContent = e.message; } }, true),
        action('Проверить', async () => { status.textContent = 'Проверяю…'; try { const r = await api('/system/proxy/test', 'POST', {md: true}); status.textContent = JSON.stringify(r.md) + '\n(IP должен быть молдавским: 143.246.223.135)'; } catch (e) { status.textContent = e.message; } }),
        action('Убрать', async () => { try { px = await api('/system/proxy', 'PUT', {md_url: '', md_hosts: '', md_clear: true}); drawMd(); } catch (e) { status.textContent = e.message; } })),
      status);
  };
  drawMd();
  return card(el('h2', {}, 'Прокси для EPG'), body, ua, md,
    el('p', {className: 'muted'}, 'Для сайтов, которые не открываются с IP сервера (бан хостинга, «недоступно в вашей стране»): bnt.bg, pinkx.eu. Нужен HTTP-прокси на сервере в стране, где сайт открывается. Остальные сайты идут напрямую.'));
}

async function cpuCard() {
  let d = await api('/system/epg-load');
  const body = el('div', {});
  const draw = () => {
    const pct = el('input', {type: 'number', min: '10', max: '400', value: d.cpu_pct, 'aria-label': 'Процессор под EPG, процентов одного ядра', style: 'width:6em'});
    const status = el('p', {className: 'muted', role: 'status'}, '');
    body.replaceChildren(
      el('p', {}, 'Сейчас на сервере ' + d.cores + ' ядра (всего ' + d.cores * 100 + ' %), нагрузка за минуту: ' + d.load1 + ', за пять минут: ' + d.load5 + '. Если нагрузка заметно выше числа ядер — каналы начинают зависать.'),
      el('p', {}, 'Сбору EPG разрешено занимать процессора не больше ', pct, ' % одного ядра на всё вместе (100 % = одно ядро целиком; 40 — рекомендуется при 50+ каналах в эфире). ',
        action('Сохранить', async () => { try { d = await api('/system/epg-load/cpu', 'PUT', {pct: Number(pct.value)}); tell('Сохранено: не больше ' + d.cpu_pct + ' % ядра'); draw(); } catch (e) { status.textContent = e.message; } }, true)),
      status);
  };
  draw();
  return card(el('h2', {}, 'Процессор: сколько отдавать сбору EPG'), body,
    el('p', {className: 'muted'}, 'Кроме потолка, весь сбор EPG теперь идёт с самым низким приоритетом процессора и диска: эфир каналов всегда важнее. Если сбор слишком долгий — поднимите потолок; если каналы виснут — опустите.'));
}

async function workersCard() {
  let opt = await api('/kit/options');
  const workers = el('input', {type: 'number', min: '1', max: '6', value: opt.channel_workers ?? 3, 'aria-label': 'Каналов одновременно', style: 'width:5em'});
  const pause = el('input', {type: 'number', min: '0.1', max: '10', step: '0.1', value: opt.request_pause ?? 0.4, 'aria-label': 'Пауза между запросами', style: 'width:5em'});
  return card(el('h2', {}, 'Параллельность и паузы (EPG KIT)'),
    el('p', {}, 'Каналов одного сайта качается одновременно: ', workers, ' (1 — по одному, самый щадящий вариант).'),
    el('p', {}, 'Пауза между запросами к сайту, секунд: ', pause, '.'),
    bar(action('Сохранить', async () => { try { await api('/kit/options', 'PUT', {channel_workers: Number(workers.value), request_pause: Number(pause.value)}); tell('Сохранено'); } catch (e) { tell(e.message, true); } }, true)),
    el('p', {className: 'muted'}, 'Меньше одновременных каналов и больше пауза — сбор дольше, но почти не нагружает сервер. Число наборов, которые собираются параллельно, выбирается кнопками «Собрать … (по 2)» на странице EPG KIT.'));
}

async function viaCard() {
  let data = await api('/extepg/state');
  const choices = [['operator', 'Оператор (сама панель)'], ['astra', 'Астра (Украина)'], ['flyus', 'Флюс (Украина)']];
  const sel = el('select', {'aria-label': 'Сервер для скачивания'}, ...choices.map(([v, t]) => el('option', {value: v}, t)));
  sel.value = data.via || 'operator';
  return card(el('h2', {}, 'С какого сервера скачивать IPTVX и EPG.one'),
    el('p', {className: 'muted'}, 'Файлы можно качать не самой панелью, а через другой сервер — тогда панель не тратит на загрузку ни процессор, ни канал. Если сервер не ответил, панель скачает сама.'),
    bar(sel, action('Сохранить', async () => { try { await api('/extepg/via', 'PUT', {via: sel.value}); tell('Сохранено: ' + sel.selectedOptions[0].textContent); } catch (e) { tell(e.message, true); } }, true)));
}

export async function epgSettingsView() {
  const [cpu, speed, workers, via, proxy] = await Promise.all([cpuCard(), speedCard(), workersCard(), viaCard(), proxyCard()]);
  return {node: el('div', {className: 'stack'}, el('h1', {}, 'Настройки EPG'),
    el('p', {className: 'muted'}, 'Здесь собрано всё, что влияет на нагрузку сервера при сборе программы: процессор, канал в интернет, параллельность, сервер для скачивания и прокси. Изменения действуют сразу.'),
    cpu, speed, workers, via, proxy)};
}
