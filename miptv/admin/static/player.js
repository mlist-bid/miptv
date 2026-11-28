import {action, api, displayTime, el, tell} from './common.js';

export function playoutPlayer(channels) {
  const video = el('video', {controls: true, playsinline: true, preload: 'none'});
  const status = el('p', {role: 'status', className: 'muted'}, 'Выберите канал');
  const guide = el('div', {});
  let player, channel, timer, generation = 0;
  const buttons = new Map();
  const list = el('div', {className: 'card stack'}, el('h2', {}, 'Каналы'));
  const resetVideo = () => {
    if (player) player.destroy();
    player = null;
    video.removeAttribute('src');
    video.load();
  };
  const retry = () => {
    status.textContent = 'Нет сигнала';
    status.className = 'bad';
    if (channel && !timer) timer = setTimeout(() => { timer = null; attach(); }, 5000);
  };
  const attach = () => {
    resetVideo();
    if (!channel) return;
    const url = '/admin/stream/' + encodeURIComponent(channel) + '/index.m3u8';
    status.textContent = 'Подключение…';
    status.className = 'muted';
    if (video.canPlayType('application/vnd.apple.mpegurl')) {
      video.src = url;
      video.play().catch(() => {});
    } else if (window.Hls?.isSupported()) {
      player = new window.Hls();
      player.on(window.Hls.Events.MANIFEST_PARSED, () => video.play().catch(() => {}));
      player.on(window.Hls.Events.ERROR, (_, event) => { if (event.fatal) retry(); });
      player.loadSource(url);
      player.attachMedia(video);
    } else {
      status.textContent = 'Браузер не поддерживает HLS';
      status.className = 'bad';
    }
  };
  video.addEventListener('error', retry);
  video.addEventListener('playing', () => {
    status.textContent = 'Идёт эфир';
    status.className = 'good';
    clearTimeout(timer);
    timer = null;
  });
  async function update() {
    if (!channel) return;
    const active = generation;
    const {now, items, status: playback} = await api('/channels/' + encodeURIComponent(channel) + '/programme');
    if (active !== generation) return;
    if (playback.state !== 'playing' && video.paused) {
      status.textContent = 'Нет сигнала';
      status.className = 'bad';
    }
    const current = items.filter(item => item.state === 'playing' && item.starts <= now && item.ends > now);
    const future = items.filter(item => item.state === 'queued');
    const past = items.filter(item => item.state === 'played').reverse();
    guide.replaceChildren(...[['Сейчас', current], ['Дальше', future], ['Прошлая программа', past]]
      .map(([title, entries]) => el('section', {},
        el('h3', {}, title), entries.length ? entries.map(item =>
          el('article', {}, el('time', {className: 'muted'}, displayTime(item.starts)), el('div', {}, item.title)))
          : el('p', {className: 'muted'}, 'Нет данных'))));
  }
  for (const item of channels) {
    const button = action(item.name, async () => {
      channel = item.id;
      generation++;
      clearTimeout(timer);
      timer = null;
      for (const [id, node] of buttons) node.setAttribute('aria-pressed', String(id === channel));
      attach();
      await update();
    });
    button.setAttribute('aria-pressed', 'false');
    buttons.set(item.id, button);
    list.append(button);
  }
  if (!channels.length) list.append(el('p', {className: 'muted'}, 'Добавьте канал в админке'));
  const refresh = setInterval(() => update().catch(error => tell(error.message, true)), 15000);
  return {
    node: el('div', {className: 'player'}, list, el('section', {className: 'card stack'}, video, status),
      el('aside', {className: 'card programme'}, el('h2', {}, 'Программа'), guide)),
    dispose() {
      generation++;
      channel = null;
      clearTimeout(timer);
      clearInterval(refresh);
      resetVideo();
    },
  };
}
