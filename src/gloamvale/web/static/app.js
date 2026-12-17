/* Gloamvale in the browser: name -> lobby -> room -> game table.
   One WebSocket to the server (src/gloamvale/web/server.py lists the messages).
   Plain JavaScript, no build step. Every bit of text from people or models is put in
   the page as text, never as HTML. */

// ------------------------------------------------------------------ constants

const PALETTE = ['#ff6b6b', '#4dabf7', '#ffd43b', '#51cf66', '#cc5de8',
                 '#ff922b', '#22b8cf', '#f06595', '#94d82d', '#9775fa'];
const TEAM = {
  village: { color: '#6cb6ff', label: 'Village team' },
  werewolf: { color: '#ff6b7a', label: 'Werewolf team' },
  tanner: { color: '#e8b04b', label: 'On their own' },
};
const TURN_LIMITS = [[0, 'Off'], [30, '30s'], [60, '1m'], [120, '2m'], [300, '5m']];
const MAX_COPIES = { werewolf: 2, mason: 2, villager: 3 };
const NIGHT_ORDER = ['doppelganger', 'werewolf', 'minion', 'mason', 'seer', 'robber',
                     'troublemaker', 'drunk', 'insomniac', 'villager', 'hunter', 'tanner'];

// ------------------------------------------------------------------ state

const S = {
  token: sessionStorage.getItem('gv.token'),
  name: localStorage.getItem('gv.name') || '',
  me: null,            // {id, name}
  catalog: null,
  roles: {},           // role id -> {id, label, team, summary, icon}
  rooms: [],
  room: null,          // snapshot of the room I'm in
  chat: [],
  ws: null,
  online: false,
  stopped: false,      // don't reconnect (the server asked for a name)
  retry: 0,
  view: null,
  viewKey: null,
  nameError: '',
  autoJoin: false,
  createSize: 5,
};
let G = newGame();

function newGame() {
  return {
    events: [],        // [{ev, at}]
    players: [], deck: [], rounds: 0, seed: null,
    me: null,          // my seat name in this game
    dealt: null, privates: [],
    phase: 'setup', round: 0, turn: null,
    pending: null,     // the question waiting for my answer
    answered: null,    // 'night' | 'vote' | 'speech' after I answer
    result: null, final: null,
  };
}

// ------------------------------------------------------------------ DOM helpers

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'style') for (const [p, val] of Object.entries(v)) el.style.setProperty(p, val);
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value') el.value = v;
    else if (k === 'checked' || k === 'disabled' || k === 'selected') el[k] = Boolean(v);
    else el.setAttribute(k, v === true ? '' : String(v));
  }
  add(el, kids);
  return el;
}

function add(el, ...kids) {
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    el.append(kid instanceof Node ? kid : String(kid));
  }
  return el;
}

const $ = (sel, root = document) => root.querySelector(sel);

function fill(el, ...kids) {
  if (!el) return el;
  el.replaceChildren();
  return add(el, kids);
}

function initial(name) {
  return (name || '?').trim().charAt(0).toUpperCase() || '?';
}

function plural(n, word, many = word + 's') {
  return `${n} ${n === 1 ? word : many}`;
}

function listNames(names) {
  if (names.length <= 1) return names.join('');
  return names.slice(0, -1).join(', ') + ' and ' + names[names.length - 1];
}

// ------------------------------------------------------------------ who is who

function seatNames() {
  if (G.players.length && S.view === 'game') return G.players;
  return (S.room?.seats || []).map(s => s.name).filter(Boolean);
}

function seatIndex(name) {
  if (!name) return -1;
  const lower = name.toLowerCase();
  if (G.players.length) {
    const i = G.players.findIndex(p => p.toLowerCase() === lower);
    if (i >= 0) return i;
  }
  return (S.room?.seats || []).findIndex(s => s.name && s.name.toLowerCase() === lower);
}

function colorOf(name) {
  const i = seatIndex(name);
  return i >= 0 ? PALETTE[i % PALETTE.length] : '#a3a8c3';
}

function seatOf(name) {
  const i = seatIndex(name);
  return i >= 0 ? S.room?.seats?.[i] : null;
}

function mySeat() {
  return S.room?.seats?.find(s => s.user === S.me?.id) || null;
}

function myColor() {
  const seat = mySeat();
  return seat ? PALETTE[seat.index % PALETTE.length] : '#a3a8c3';
}

function isHost() {
  return S.room && S.me && S.room.host === S.me.id;
}

function role(id) {
  return S.roles[id] || { id, label: id, team: 'village', summary: '', icon: '❔' };
}

function modelLabel(id) {
  return S.catalog?.models.find(m => m.id === id)?.label || id;
}

// ------------------------------------------------------------------ rich text: names and roles light up

let richCache = { key: null, re: null, map: null };

function richPattern() {
  const names = seatNames();
  const roleWords = Object.values(S.roles).map(r => r.label);
  const key = names.join('|') + '#' + roleWords.join('|');
  if (richCache.key === key) return richCache;
  const map = new Map();
  for (const n of names) map.set(n.toLowerCase(), { kind: 'player', name: n });
  for (const r of Object.values(S.roles)) {
    map.set(r.label.toLowerCase(), { kind: 'role', role: r });
    map.set((r.label + 's').toLowerCase(), { kind: 'role', role: r });
  }
  map.set('werewolves', { kind: 'role', role: role('werewolf') });
  const terms = [...map.keys()].sort((a, b) => b.length - a.length)
    .map(t => t.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
  const re = terms.length ? new RegExp(`(?<![A-Za-z0-9])(${terms.join('|')})(?![A-Za-z0-9])`, 'gi') : null;
  richCache = { key, re, map };
  return richCache;
}

function rich(text) {
  const frag = document.createDocumentFragment();
  const { re, map } = richPattern();
  if (!re || !text) {
    frag.append(text || '');
    return frag;
  }
  let last = 0;
  for (const m of text.matchAll(re)) {
    if (m.index > last) frag.append(text.slice(last, m.index));
    const hit = map.get(m[0].toLowerCase());
    if (hit?.kind === 'player') {
      const me = G.me && hit.name.toLowerCase() === G.me.toLowerCase();
      frag.append(h('span', { class: 'mention' + (me ? ' me' : ''), style: { '--c': colorOf(hit.name) } }, m[0]));
    } else if (hit?.kind === 'role') {
      frag.append(h('span', { class: 'role-word', style: { '--c': TEAM[hit.role.team]?.color } }, m[0]));
    } else {
      frag.append(m[0]);
    }
    last = m.index + m[0].length;
  }
  if (last < text.length) frag.append(text.slice(last));
  return frag;
}

function mentions(text, name) {
  if (!name || !text) return false;
  const esc = name.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
  return new RegExp(`(?<![A-Za-z0-9])${esc}(?![A-Za-z0-9])`, 'i').test(text);
}

// ------------------------------------------------------------------ small components

function avatar(name, { ai = false, size = '' } = {}) {
  return h('span', { class: `avatar ${size}`, style: { '--c': colorOf(name) }, 'aria-hidden': 'true' },
    initial(name), ai ? h('span', { class: 'avatar-ai', title: 'AI' }, '✦') : null);
}

function nameChip(name) {
  return h('span', { class: 'chip', style: { '--c': colorOf(name) } }, avatar(name, { size: 'xs' }), name);
}

function roleChip(id, extra = '') {
  const r = role(id);
  return h('span', { class: `role-chip ${extra}`, style: { '--c': TEAM[r.team]?.color } },
    h('span', { class: 'role-icon' }, r.icon), r.label);
}

function btn(label, onclick, cls = '', attrs = {}) {
  return h('button', { type: 'button', class: `btn ${cls}`, onclick, ...attrs }, label);
}

function segmented(options, value, onpick, { disabled = false } = {}) {
  return h('div', { class: 'segmented', role: 'group' },
    options.map(([v, label]) => h('button', {
      type: 'button',
      class: 'seg' + (v === value ? ' on' : ''),
      'aria-pressed': v === value ? 'true' : 'false',
      disabled: disabled && v !== value,
      onclick: () => { if (!disabled && v !== value) onpick(v); },
    }, label)));
}

function stepper(value, min, max, onchange, { disabled = false, label = '' } = {}) {
  return h('div', { class: 'stepper' + (disabled ? ' disabled' : '') },
    h('button', { type: 'button', class: 'step', 'aria-label': `Fewer ${label}`, disabled: disabled || value <= min, onclick: () => onchange(value - 1) }, '−'),
    h('span', { class: 'step-value' }, String(value)),
    h('button', { type: 'button', class: 'step', 'aria-label': `More ${label}`, disabled: disabled || value >= max, onclick: () => onchange(value + 1) }, '+'));
}

function pill(text, cls = '') {
  return h('span', { class: `pill ${cls}` }, text);
}

// ------------------------------------------------------------------ toasts and modals

function toast(text, kind = 'info') {
  const el = h('div', { class: `toast ${kind}`, role: kind === 'error' ? 'alert' : 'status' }, text);
  $('#toasts').append(el);
  setTimeout(() => el.classList.add('out'), 4200);
  setTimeout(() => el.remove(), 4700);
}

function modal(content, { onclose, wide = false, cls = '' } = {}) {
  const root = $('#modal-root');
  const close = () => {
    backdrop.remove();
    document.removeEventListener('keydown', onkey);
    onclose?.();
  };
  const onkey = (e) => { if (e.key === 'Escape') close(); };
  const box = h('div', { class: `modal ${wide ? 'wide' : ''} ${cls}`, role: 'dialog', 'aria-modal': 'true' });
  const backdrop = h('div', { class: 'backdrop', onmousedown: (e) => { if (e.target === backdrop) close(); } }, box);
  add(box, [typeof content === 'function' ? content(close) : content]);
  root.append(backdrop);
  document.addEventListener('keydown', onkey);
  setTimeout(() => box.querySelector('[autofocus], input, textarea, select, .btn.primary')?.focus(), 30);
  return close;
}

function confirmBox(title, text, okLabel, onok, { danger = false } = {}) {
  modal((close) => [
    h('h3', {}, title),
    h('p', { class: 'muted' }, text),
    h('div', { class: 'modal-actions' },
      btn('Cancel', close, 'ghost'),
      btn(okLabel, () => { close(); onok(); }, danger ? 'danger' : 'primary')),
  ]);
}

// ------------------------------------------------------------------ connection

function connect() {
  if (S.ws && S.ws.readyState <= 1) return;
  S.stopped = false;
  const ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
  S.ws = ws;
  ws.addEventListener('open', () => {
    S.retry = 0;
    ws.send(JSON.stringify({ type: 'hello', token: S.token, name: S.name }));
  });
  ws.addEventListener('message', (e) => {
    let msg;
    try { msg = JSON.parse(e.data); } catch { return; }
    handle(msg);
  });
  ws.addEventListener('close', () => {
    if (S.ws !== ws) return;
    S.ws = null;
    S.online = false;
    updateConnection();
    if (S.stopped) return;
    setTimeout(connect, Math.min(8000, 400 * 2 ** S.retry++));
  });
}

function send(type, data = {}) {
  if (S.ws && S.ws.readyState === 1) {
    S.ws.send(JSON.stringify({ type, ...data }));
    return true;
  }
  toast('Reconnecting… try again in a moment.', 'warn');
  return false;
}

function handle(msg) {
  switch (msg.type) {
    case 'welcome':
      S.token = msg.token;
      sessionStorage.setItem('gv.token', msg.token);
      S.me = msg.user;
      S.name = msg.user.name;
      localStorage.setItem('gv.name', S.name);
      S.catalog = msg.catalog;
      S.roles = Object.fromEntries(msg.catalog.roles.map(r => [r.id, r]));
      S.online = true;
      S.nameError = '';
      S.autoJoin = true;
      render();
      break;
    case 'need_name':
      S.token = null;
      sessionStorage.removeItem('gv.token');
      S.me = null;
      S.stopped = true;
      S.nameError = msg.message;
      render();
      break;
    case 'you':
      S.me = msg.user;
      S.name = msg.user.name;
      localStorage.setItem('gv.name', S.name);
      render();
      break;
    case 'rooms':
      S.rooms = msg.rooms;
      if (S.view === 'lobby') updateLobby();
      break;
    case 'room':
      onRoom(msg.room);
      break;
    case 'chat_history':
      S.chat = msg.messages;
      onChatHistory();
      break;
    case 'chat':
      S.chat.push(msg.message);
      if (S.chat.length > 400) S.chat.shift();
      onChat(msg.message);
      break;
    case 'game_reset':
      G = newGame();
      if (S.view === 'game') rebuildLog();
      break;
    case 'event':
      onEvent(msg.event, msg.at);
      break;
    case 'choose':
    case 'speak':
      onRequest(msg);
      break;
    case 'cancel':
      onCancel(msg);
      break;
    case 'kicked':
      toast(`The host removed you from ${msg.room}.`, 'warn');
      break;
    case 'error':
      toast(msg.message, 'error');
      break;
  }
}

function onRoom(room) {
  const had = S.room;
  S.room = room;
  let wanted = null;  // an invite link (#/room/CODE) opened before we had a name
  if (S.autoJoin) {
    S.autoJoin = false;
    const m = location.hash.match(/^#\/room\/([A-Za-z]{4})$/);
    if (!room && !had && m) wanted = m[1].toUpperCase();
  }
  if (room) {
    if (location.hash !== `#/room/${room.id}`) history.replaceState(null, '', `#/room/${room.id}`);
  } else if (had || (location.hash && !wanted)) {
    history.replaceState(null, '', location.pathname);
  }
  if (wanted) send('join_room', { room: wanted });
  if (had && room && had.status !== room.status && room.status === 'lobby') G = newGame();
  render();
}

window.addEventListener('hashchange', () => {
  const wanted = location.hash.match(/^#\/room\/([A-Za-z]{4})$/);
  if (wanted && S.me && (!S.room || S.room.id !== wanted[1].toUpperCase())) send('join_room', { room: wanted[1].toUpperCase() });
});

// ------------------------------------------------------------------ views

function render() {
  const view = !S.me ? (S.token && !S.stopped ? 'connecting' : 'name')
    : !S.room ? 'lobby' : S.room.status === 'lobby' ? 'room' : 'game';
  const key = `${view}:${S.room?.id || ''}`;
  if (key !== S.viewKey) {
    S.viewKey = key;
    S.view = view;
    const app = $('#app');
    app.dataset.view = view;
    fill(app, view === 'name' || view === 'connecting' ? null : topbar(), h('main', { class: `view ${view}-view` }));
    ({ connecting: mountConnecting, name: mountName, lobby: mountLobby, room: mountRoom, game: mountGame })[view]($('main', app));
  }
  if (view === 'name') fill($('.form-error'), S.nameError || '');
  updateTopbar();
  if (view === 'lobby') updateLobby();
  if (view === 'room') updateRoom();
  if (view === 'game') updateGame();
}

function topbar() {
  return h('header', { class: 'topbar' },
    h('div', { class: 'brand' }, h('span', { class: 'brand-moon', 'aria-hidden': 'true' }), 'Gloamvale'),
    h('div', { class: 'topbar-mid' }),
    h('div', { class: 'topbar-right' },
      h('span', { class: 'conn', hidden: true }, h('span', { class: 'conn-dot' }), 'Reconnecting…'),
      h('button', { type: 'button', class: 'me-chip', title: 'Change your name', onclick: renameDialog })));
}

function updateTopbar() {
  const chip = $('.me-chip');
  if (chip && S.me) {
    chip.style.setProperty('--c', myColor());
    fill(chip, h('span', { class: 'avatar xs', style: { '--c': myColor() } }, initial(S.me.name)), S.me.name);
  }
  const mid = $('.topbar-mid');
  if (mid) {
    if (S.room && S.view === 'game') fill(mid, h('span', { class: 'topbar-room' }, S.room.name), phasePill());
    else fill(mid);
  }
  updateConnection();
}

function updateConnection() {
  const conn = $('.conn');
  if (conn) conn.hidden = S.online || !S.me;
}

function renameDialog() {
  modal((close) => {
    const input = h('input', { class: 'input', value: S.me?.name || '', maxlength: 24, autofocus: true });
    const save = (e) => {
      e?.preventDefault();
      if (input.value.trim() && input.value.trim() !== S.me.name) send('rename', { name: input.value });
      close();
    };
    return h('form', { onsubmit: save },
      h('h3', {}, 'Change your name'),
      h('p', { class: 'muted small' }, 'Letters, numbers, spaces, apostrophes and hyphens. Up to 24 characters.'),
      input,
      h('div', { class: 'modal-actions' }, btn('Cancel', close, 'ghost'), h('button', { class: 'btn primary', type: 'submit' }, 'Save')));
  });
}

// ------------------------------------------------------------------ name view

function mountConnecting(main) {
  add(main, h('div', { class: 'hero' },
    h('div', { class: 'hero-moon small', 'aria-hidden': 'true' }),
    h('p', { class: 'tagline' }, 'Finding your seat…')));
}

function mountName(main) {
  const input = h('input', {
    class: 'input big', id: 'name', maxlength: 24, value: S.name, autocomplete: 'nickname',
    placeholder: 'Your name', required: true, autofocus: true,
  });
  const submit = (e) => {
    e.preventDefault();
    const name = input.value.trim();
    if (!name) return;
    S.name = name;
    S.nameError = '';
    connect();
  };
  add(main, h('div', { class: 'hero' },
    h('div', { class: 'hero-moon', 'aria-hidden': 'true' }),
    h('h1', { class: 'wordmark' }, 'Gloamvale'),
    h('p', { class: 'tagline' }, 'One night. Hidden roles. Friends and AIs around the same table.'),
    h('form', { class: 'name-form', onsubmit: submit },
      h('label', { for: 'name' }, 'What should we call you?'),
      input,
      h('div', { class: 'form-error', role: 'alert' }, S.nameError || ''),
      h('button', { class: 'btn primary big', type: 'submit' }, 'Enter the village'))));
  setTimeout(() => input.focus(), 30);
}

// ------------------------------------------------------------------ lobby view

function mountLobby(main) {
  const nameInput = h('input', { class: 'input', maxlength: 40, placeholder: `${S.me.name}'s table`, id: 'room-name' });
  const create = (e) => {
    e.preventDefault();
    send('create_room', { name: nameInput.value, size: S.createSize });
  };
  add(main,
    h('section', { class: 'tables' },
      h('div', { class: 'section-head' }, h('h2', {}, 'Tables'), h('span', { class: 'muted', id: 'room-count' })),
      h('div', { class: 'room-list', id: 'room-list' })),
    h('aside', { class: 'card create-card' },
      h('h2', {}, 'Open a table'),
      h('form', { onsubmit: create },
        h('label', { for: 'room-name' }, 'Table name'),
        nameInput,
        h('label', {}, 'Seats'),
        h('div', { id: 'create-size' }),
        h('p', { class: 'muted small' },
          'You host it: invite friends, fill the empty seats with AIs, pick their models and personalities, and start when everyone is ready.'),
        h('button', { class: 'btn primary big wide', type: 'submit' }, 'Open table'))));
  updateCreateSize();
}

function updateCreateSize() {
  fill($('#create-size'), stepper(S.createSize, 3, 10, (v) => { S.createSize = v; updateCreateSize(); }, { label: 'seats' }),
    h('span', { class: 'muted small' }, ' 3 to 10 players'));
}

function updateLobby() {
  const list = $('#room-list');
  if (!list) return;
  const open = S.rooms.filter(r => r.status === 'lobby').length;
  fill($('#room-count'), S.rooms.length ? `${open} waiting for players` : '');
  if (!S.rooms.length) {
    fill(list, h('div', { class: 'empty-state' },
      h('div', { class: 'empty-icon', 'aria-hidden': 'true' }, '🏮'),
      h('p', {}, 'No tables yet.'),
      h('p', { class: 'muted small' }, 'Open one and invite your friends, or fill it with AIs and play right away.')));
    return;
  }
  fill(list, S.rooms.map(roomCard));
}

function roomCard(r) {
  const filled = r.seats.filter(k => k !== 'open').length;
  const status = { lobby: ['Waiting', 'ok'], playing: ['In game', 'busy'], finished: ['Just finished', 'muted'] }[r.status] || [r.status, ''];
  const canJoin = r.status === 'lobby' && filled < r.size;
  return h('div', { class: 'room-card' },
    h('div', { class: 'room-card-main' },
      h('div', { class: 'room-card-name' }, r.name),
      h('div', { class: 'muted small' }, `Hosted by ${r.host} · ${filled}/${r.size} seats`),
      h('div', { class: 'seat-dots', 'aria-label': `${filled} of ${r.size} seats taken` },
        r.seats.map((k, i) => h('span', { class: `dot ${k}`, style: { '--c': PALETTE[i % PALETTE.length] } })))),
    h('div', { class: 'room-card-side' },
      pill(status[0], status[1]),
      btn(canJoin ? 'Join' : r.status === 'lobby' ? 'Full' : 'Busy', () => send('join_room', { room: r.id }), canJoin ? 'primary' : 'ghost', { disabled: !canJoin })));
}

// ------------------------------------------------------------------ room view (lobby of one table)

let lastSettingsKey = null;

function mountRoom(main) {
  lastSettingsKey = null;
  add(main,
    h('section', { class: 'room-main' },
      h('div', { class: 'room-head' },
        h('div', { class: 'room-title', id: 'room-title' }),
        h('div', { class: 'room-head-actions' },
          btn('Copy invite link', copyInvite, 'ghost small'),
          btn('Leave', () => send('leave_room'), 'ghost small'))),
      h('div', { class: 'card seats-card' },
        h('div', { class: 'card-head' }, h('h2', {}, 'At the table'), h('div', { class: 'card-tools', id: 'seat-tools' })),
        h('div', { class: 'seats', id: 'seats' })),
      h('div', { class: 'card settings-card', id: 'settings' })),
    h('aside', { class: 'card chat-card' },
      h('div', { class: 'card-head' }, h('h2', {}, 'Table talk')),
      h('div', { class: 'chat-list', id: 'chat-list', 'aria-live': 'polite' }),
      chatForm('Say something to the table…')),
    h('div', { class: 'action-bar', id: 'room-actions' }));
  renderChatList();
}

function chatForm(placeholder) {
  const input = h('input', { class: 'input', maxlength: 500, placeholder, 'aria-label': 'Message' });
  return h('form', {
    class: 'chat-form',
    onsubmit: (e) => {
      e.preventDefault();
      if (input.value.trim() && send('chat', { text: input.value })) input.value = '';
    },
  }, input, h('button', { class: 'btn primary', type: 'submit' }, 'Send'));
}

function copyInvite() {
  const link = `${location.origin}${location.pathname}#/room/${S.room.id}`;
  const fallback = () => modal((close) => [
    h('h3', {}, 'Invite link'),
    h('p', { class: 'muted small' }, 'Send this to the people you want at your table.'),
    h('input', { class: 'input', value: link, readonly: true, onfocus: (e) => e.target.select(), autofocus: true }),
    h('div', { class: 'modal-actions' }, btn('Done', close, 'primary')),
  ]);
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(link).then(() => toast('Invite link copied.'), fallback);
  } else {
    fallback();
  }
}

function updateRoom() {
  const room = S.room;
  if (!room || !$('#seats')) return;
  const host = isHost();

  const title = $('#room-title');
  if (!title.contains(document.activeElement)) {
    fill(title, host
      ? h('input', {
          class: 'title-input', value: room.name, maxlength: 40, 'aria-label': 'Table name',
          onchange: (e) => send('room_name', { name: e.target.value }),
          onkeydown: (e) => { if (e.key === 'Enter') e.target.blur(); },
        })
      : h('h1', {}, room.name),
      h('span', { class: 'room-code', title: 'Room code' }, room.id));
  }

  const seated = room.seats.filter(s => s.kind !== 'open').length;
  fill($('#seat-tools'),
    h('span', { class: 'muted small' }, `${seated}/${room.size} seated`),
    host ? stepper(room.size, 3, 10, (v) => send('size', { size: v }), { label: 'seats' }) : null,
    host && seated < room.size ? btn('Fill with AIs', () => send('fill_ai'), 'small') : null);
  fill($('#seats'), room.seats.map(seatRow));

  const settingsKey = JSON.stringify([room.settings, room.deck, room.deck_problem, room.size, host]);
  if (settingsKey !== lastSettingsKey) {
    lastSettingsKey = settingsKey;
    fill($('#settings'), settingsPanel(room, host));
  }

  const me = mySeat();
  const readyCount = room.seats.filter(s => s.kind !== 'open' && s.ready).length;
  fill($('#room-actions'),
    h('div', { class: 'action-status' },
      room.start_problem
        ? h('span', { class: 'muted' }, room.start_problem)
        : h('span', { class: 'ok-text' }, host ? 'Everyone is ready. Start when you like.' : 'Everyone is ready. Waiting for the host to start.'),
      h('span', { class: 'muted small' }, `${readyCount}/${room.size} ready`)),
    host
      ? btn('Start game', () => send('start'), 'primary big', { disabled: !room.can_start })
      : me && btn(me.ready ? 'Ready ✓' : "I'm ready", () => send('ready', { ready: !me.ready }), me.ready ? 'success big' : 'primary big', { 'aria-pressed': me.ready ? 'true' : 'false' }));
}

function seatRow(seat) {
  const color = PALETTE[seat.index % PALETTE.length];
  const host = isHost();
  if (seat.kind === 'open') {
    return h('div', { class: 'seat open', style: { '--c': color } },
      h('span', { class: 'avatar empty' }, String(seat.index + 1)),
      h('div', { class: 'seat-info' }, h('div', { class: 'seat-name muted' }, 'Open seat'), h('div', { class: 'seat-sub' }, 'Waiting for a player…')),
      host ? h('div', { class: 'seat-actions' }, btn('+ Add AI', () => send('add_ai', { seat: seat.index }), 'small')) : null);
  }
  const mine = seat.user && seat.user === S.me?.id;
  const ai = seat.kind === 'ai';
  const tags = [
    mine ? pill('You', 'you') : null,
    seat.host ? pill('Host', 'host') : null,
    ai ? pill('AI', 'ai') : null,
  ];
  let sub;
  if (ai) {
    sub = [h('span', {}, seat.model_label), seat.effort ? h('span', { class: 'muted' }, ` · effort ${seat.effort}`) : null];
  } else if (!seat.online) {
    sub = h('span', { class: 'warn-text' }, 'Offline');
  } else if (seat.host) {
    sub = h('span', { class: 'muted' }, 'Hosting');
  } else {
    sub = seat.ready ? h('span', { class: 'ok-text' }, 'Ready ✓') : h('span', { class: 'muted' }, 'Not ready');
  }
  const actions = [];
  if (host && ai) {
    actions.push(btn('Edit', () => aiEditor(seat), 'small'), btn('Remove', () => send('remove_ai', { seat: seat.index }), 'small ghost'));
  } else if (host && !mine) {
    actions.push(btn('Kick', () => confirmBox(`Kick ${seat.name}?`, `${seat.name} leaves the room and can't rejoin it.`, 'Kick', () => send('kick', { seat: seat.index }), { danger: true }), 'small danger-ghost'));
  }
  return h('div', { class: `seat ${seat.kind}${mine ? ' mine' : ''}`, style: { '--c': color } },
    h('span', { class: 'avatar', style: { '--c': color } }, initial(seat.name), ai ? h('span', { class: 'avatar-ai' }, '✦') : null,
      seat.kind === 'human' ? h('span', { class: `presence ${seat.online ? 'on' : 'off'}` }) : null),
    h('div', { class: 'seat-info' },
      h('div', { class: 'seat-name' }, h('span', { class: 'name', style: { '--c': color } }, seat.name), tags),
      h('div', { class: 'seat-sub' }, sub),
      ai && seat.personality ? h('div', { class: 'seat-bio' }, seat.personality) : null),
    actions.length ? h('div', { class: 'seat-actions' }, actions) : null);
}

function settingsPanel(room, host) {
  const s = room.settings;
  const custom = s.deck !== null;
  const need = room.size + 3;
  return [
    h('div', { class: 'card-head' }, h('h2', {}, 'Game settings'), host ? null : h('span', { class: 'muted small' }, 'The host sets these')),
    h('div', { class: 'settings-grid' },
      setting('Discussion rounds', 'Each player speaks once per round, in turn.',
        segmented([1, 2, 3, 4, 5].map(n => [n, String(n)]), s.rounds, (v) => send('settings', { rounds: v }), { disabled: !host })),
      setting('Turn timer', 'For people only. When it runs out, the moderator picks for you.',
        segmented(TURN_LIMITS, s.turn_seconds, (v) => send('settings', { turn_seconds: v }), { disabled: !host })),
      setting('After the game', 'Everyone, AIs included, gives their take once the cards are revealed.',
        segmented([[true, 'Takes on'], [false, 'Off']], s.debrief, (v) => send('settings', { debrief: v }), { disabled: !host }))),
    h('div', { class: 'deck-head' },
      h('div', {}, h('div', { class: 'setting-label' }, 'Roles'),
        h('div', { class: 'muted small' }, `${need} cards: one per player plus 3 in the center.`)),
      segmented([[false, 'Recommended'], [true, 'Custom']], custom, (v) => send('settings', { deck: v ? room.deck : null }), { disabled: !host })),
    custom ? deckEditor(room, host) : h('div', { class: 'deck-chips' }, sortRoles(room.deck).map(id => roleChip(id))),
    room.deck_problem ? h('div', { class: 'form-error' }, room.deck_problem) : null,
  ];
}

function setting(label, help, control) {
  return h('div', { class: 'setting' },
    h('div', { class: 'setting-label' }, label),
    control,
    h('div', { class: 'muted small' }, help));
}

function sortRoles(ids) {
  return [...ids].sort((a, b) => NIGHT_ORDER.indexOf(a) - NIGHT_ORDER.indexOf(b));
}

function deckEditor(room, host) {
  const deck = room.settings.deck || [];
  const count = (id) => deck.filter(r => r === id).length;
  const change = (id, delta) => {
    const next = [...deck];
    if (delta > 0) next.push(id);
    else next.splice(next.indexOf(id), 1);
    send('settings', { deck: sortRoles(next) });
  };
  const need = room.size + 3;
  return h('div', {},
    h('div', { class: 'deck-count ' + (deck.length === need ? 'ok-text' : 'warn-text') },
      `${deck.length} of ${need} cards` + (deck.length < need ? ` · add ${need - deck.length}` : deck.length > need ? ` · remove ${deck.length - need}` : ' ✓')),
    h('div', { class: 'deck-editor' }, NIGHT_ORDER.map((id) => {
      const r = role(id);
      const n = count(id);
      const max = MAX_COPIES[id] || 1;
      return h('div', { class: 'role-tile' + (n ? ' in' : ''), style: { '--c': TEAM[r.team]?.color }, title: r.summary },
        h('span', { class: 'role-icon big' }, r.icon),
        h('div', { class: 'role-tile-text' }, h('div', { class: 'role-tile-name' }, r.label), h('div', { class: 'muted tiny' }, TEAM[r.team]?.label)),
        stepper(n, 0, max, (v) => change(id, v - n), { disabled: !host, label: r.label }));
    })));
}

function aiEditor(seat) {
  const models = S.catalog.models;
  let model = seat.model;
  let effort = seat.effort;
  const nameIn = h('input', { class: 'input', value: seat.name, maxlength: 24 });
  const bio = h('textarea', { class: 'input', rows: 4, maxlength: 800 }, seat.personality || '');
  const effortBox = h('div', {});
  const preset = h('select', {
    class: 'input',
    onchange: (e) => {
      const c = S.catalog.characters.find(x => x.name === e.target.value);
      if (c) { nameIn.value = c.name; bio.value = c.personality; }
    },
  }, h('option', { value: '' }, 'Pick a character…'), S.catalog.characters.map(c => h('option', { value: c.name }, c.name)));
  const modelSel = h('select', {
    class: 'input',
    onchange: (e) => {
      model = e.target.value;
      effort = models.find(m => m.id === model)?.effort ?? null;
      drawEffort();
    },
  }, models.map(m => h('option', { value: m.id, selected: m.id === model, disabled: !m.available },
    m.available ? m.label : `${m.label} (needs ${m.missing_key})`)));
  const drawEffort = () => {
    const m = models.find(x => x.id === model);
    fill(effortBox, m && m.efforts.length
      ? [h('label', {}, 'Effort'), segmented(m.efforts.map(e => [e, e]), effort, (v) => { effort = v; drawEffort(); }),
         h('div', { class: 'muted small' }, 'Higher effort thinks longer: sharper play, slower turns, more tokens.')]
      : h('p', { class: 'muted small' }, 'This model has no effort setting.'));
  };
  modelSel.value = model;
  drawEffort();
  modal((close) => h('form', {
    onsubmit: (e) => {
      e.preventDefault();
      send('update_ai', { seat: seat.index, name: nameIn.value, model, effort, personality: bio.value });
      close();
    },
  },
  h('h3', {}, 'AI player'),
  h('div', { class: 'form-grid' },
    h('div', {}, h('label', {}, 'Character'), preset),
    h('div', {}, h('label', {}, 'Name'), nameIn)),
  h('label', {}, 'Model'), modelSel,
  effortBox,
  h('label', {}, 'Personality'), bio,
  h('div', { class: 'muted small' }, 'How this AI talks and plays. It always plays to win for its team.'),
  h('div', { class: 'modal-actions' }, btn('Cancel', close, 'ghost'), h('button', { type: 'submit', class: 'btn primary' }, 'Save'))),
  { wide: true });
}

// ------------------------------------------------------------------ chat (room lobby, and after a game)

function chatName(msg) {
  const seat = S.room?.seats.find(s => s.user === msg.user);
  return { name: msg.name, color: seat ? PALETTE[seat.index % PALETTE.length] : '#a3a8c3' };
}

function chatEntry(msg) {
  if (msg.kind === 'system') return h('div', { class: 'chat-sys' }, rich(msg.text));
  const who = chatName(msg);
  const me = msg.user === S.me?.id;
  return h('div', { class: 'chat-msg' + (me ? ' mine' : ''), style: { '--c': who.color } },
    h('span', { class: 'chat-name' }, who.name), ' ', h('span', { class: 'chat-text' }, rich(msg.text)));
}

function renderChatList() {
  const list = $('#chat-list');
  if (!list) return;
  fill(list, S.chat.length ? S.chat.map(chatEntry) : h('div', { class: 'muted small empty-chat' }, 'Say hello while you wait.'));
  list.scrollTop = list.scrollHeight;
}

function onChatHistory() {
  if (S.view === 'room') renderChatList();
  if (S.view === 'game') rebuildLog();
}

function onChat(msg) {
  if (S.view === 'room') {
    const list = $('#chat-list');
    if (!list) return;
    const near = list.scrollHeight - list.scrollTop - list.clientHeight < 80;
    $('.empty-chat', list)?.remove();
    list.append(chatEntry(msg));
    if (near || msg.user === S.me?.id) list.scrollTop = list.scrollHeight;
  } else if (S.view === 'game' && msg.id > (S.room?.chat_mark || 0)) {
    logInsert(gameChatEntry(msg), msg.at);
  }
}

// ------------------------------------------------------------------ game: state

function onEvent(ev, at) {
  G.events.push({ ev, at });
  applyEvent(ev);
  if (S.view === 'game') {
    const node = eventEntry(ev, at);
    if (node) logInsert(node, at);
    updateGame();
  }
}

function applyEvent(ev) {
  const d = ev.data || {};
  switch (ev.kind) {
    case 'setup':
      G.players = d.players || [];
      G.deck = d.deck || [];
      G.rounds = d.discussion_rounds || 0;
      G.seed = d.seed;
      G.phase = 'setup';
      break;
    case 'deal':
      G.me = ev.audience;
      G.dealt = d.role;
      revealCard();
      break;
    case 'night_start': G.phase = 'night'; break;
    case 'day_start': G.phase = 'day'; G.answered = null; break;
    case 'round': G.round = d.round; break;
    case 'turn': G.turn = d.speaker; break;
    case 'speech':
    case 'debrief':
      if (G.turn === d.speaker) G.turn = null;
      break;
    case 'vote_call': G.phase = 'vote'; G.turn = null; G.answered = null; break;
    case 'votes':
    case 'deaths':
      G.phase = 'end';
      break;
    case 'reveal': G.phase = 'end'; G.final = d.final || null; break;
    case 'result': G.phase = 'end'; G.result = d; break;
    case 'debrief_start': G.phase = 'debrief'; G.turn = null; break;
  }
  if (ev.audience !== 'public' && ev.kind !== 'deal') G.privates.push(ev.text);
}

function onRequest(msg) {
  G.pending = {
    ...msg,
    deadline: msg.seconds_left != null ? Date.now() + msg.seconds_left * 1000 : null,
    selected: [],
  };
  if (document.hidden) document.title = '● Your turn · Gloamvale';
  if (S.view === 'game') renderDock(true);
}

function onCancel(msg) {
  if (G.pending?.id !== msg.id) return;
  G.pending = null;
  if (msg.reason === 'time') toast("Time's up: the moderator chose for you.", 'warn');
  if (S.view === 'game') renderDock();
}

function answer(value) {
  const p = G.pending;
  if (!p) return;
  if (!send('reply', { id: p.id, value })) return;
  G.answered = p.type === 'speak' ? 'speech' : p.request.kind === 'vote' ? 'vote' : 'night';
  G.pending = null;
  document.title = 'Gloamvale';
  renderDock();
}

document.addEventListener('visibilitychange', () => { if (!document.hidden) document.title = 'Gloamvale'; });

function phaseInfo() {
  if (S.room?.status === 'finished') return ['🏁', 'Game over', 'end'];
  switch (G.phase) {
    case 'night': return ['🌙', 'Night', 'night'];
    case 'day': return ['☀️', G.round ? `Day · round ${G.round} of ${G.rounds}` : 'Day', 'day'];
    case 'vote': return ['🗳️', 'Vote', 'vote'];
    case 'end': return ['🏁', 'Results', 'end'];
    case 'debrief': return ['💬', 'After the game', 'end'];
    default: return ['🃏', 'Dealing', 'setup'];
  }
}

function phasePill() {
  const [icon, label, cls] = phaseInfo();
  return h('span', { class: `phase-pill ${cls}` }, h('span', { 'aria-hidden': 'true' }, icon), label);
}

function revealCard(force = false) {
  if (!G.dealt) return;
  const key = `gv.card.${G.seed}.${G.me}`;
  if (!force && sessionStorage.getItem(key)) return;
  sessionStorage.setItem(key, '1');
  const r = role(G.dealt);
  modal((close) => h('div', { class: 'reveal', style: { '--c': TEAM[r.team]?.color } },
    h('div', { class: 'reveal-kicker' }, 'Your card'),
    h('div', { class: 'reveal-icon', 'aria-hidden': 'true' }, r.icon),
    h('div', { class: 'reveal-role' }, r.label),
    h('div', { class: 'reveal-team' }, TEAM[r.team]?.label),
    h('p', { class: 'reveal-summary' }, rich(r.summary)),
    h('p', { class: 'reveal-note' }, 'Cards can move in the night. Your team is the card you hold at dawn.'),
    btn(force ? 'Close' : 'Into the night', close, 'primary big', { autofocus: true })), { cls: 'reveal-modal' });
}

// ------------------------------------------------------------------ game: view

function mountGame(main) {
  add(main,
    h('section', { class: 'table' },
      h('div', { class: 'log-wrap' },
        h('div', { class: 'log', id: 'log-scroll' }, h('div', { class: 'log-inner', id: 'log', 'aria-live': 'polite' })),
        h('button', { type: 'button', class: 'new-below', id: 'new-below', hidden: true, onclick: () => scrollLog(true) }, 'New messages ↓')),
      h('div', { class: 'presence-line', id: 'presence' }),
      h('div', { class: 'dock', id: 'dock' })),
    h('aside', { class: 'sidebar', id: 'sidebar' }),
    h('button', { type: 'button', class: 'sidebar-toggle', onclick: () => $('#sidebar').classList.toggle('open') }, 'Your card & players'));
  const scroller = $('#log-scroll');
  // Stay pinned to the newest message while the reader is at the bottom, even when the
  // dock below grows or late-loading glyphs make the messages taller.
  S.pinned = true;
  scroller.addEventListener('scroll', () => {
    S.pinned = nearBottom();
    if (S.pinned) $('#new-below').hidden = true;
  });
  const keep = new ResizeObserver(() => { if (S.pinned) scroller.scrollTop = scroller.scrollHeight; });
  keep.observe(scroller);
  keep.observe($('#log'));
  dockKey = null;
  rebuildLog();
  renderDock(true);
}

function updateGame() {
  if (!$('#log')) return;
  updateTopbar();
  renderPresence();
  renderSidebar();
  renderDock();
}

function nearBottom() {
  const scroller = $('#log-scroll');
  return !scroller || scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 140;
}

function scrollLog(force = false) {
  const scroller = $('#log-scroll');
  if (!scroller) return;
  scroller.scrollTop = scroller.scrollHeight;
  S.pinned = true;
  if (force) $('#new-below').hidden = true;
}

function rebuildLog() {
  const log = $('#log');
  if (!log) return;
  log.replaceChildren();
  for (const { ev, at } of G.events) {
    const node = eventEntry(ev, at);
    if (node) logInsert(node, at, false);
  }
  for (const msg of S.chat) {
    if (msg.id > (S.room?.chat_mark || 0)) logInsert(gameChatEntry(msg), msg.at, false);
  }
  scrollLog(true);
  updateGame();
}

function logInsert(node, at, follow = true) {
  const log = $('#log');
  if (!log) return;
  const near = S.pinned || nearBottom();
  node.dataset.at = String(at || Date.now() / 1000);
  let after = log.lastElementChild;
  while (after && Number(after.dataset.at) > Number(node.dataset.at)) after = after.previousElementSibling;
  if (after) after.after(node);
  else log.prepend(node);
  if (!follow) return;
  if (near) scrollLog();
  else $('#new-below').hidden = false;
}

function eventEntry(ev, at) {
  const d = ev.data || {};
  const priv = ev.audience !== 'public';
  switch (ev.kind) {
    case 'setup':
      return h('div', { class: 'log-banner setup' },
        h('div', { class: 'banner-icon' }, '🃏'),
        h('div', {},
          h('div', { class: 'banner-title' }, 'A game of Gloamvale begins'),
          h('div', { class: 'banner-text' }, 'Seats: ', ...(d.players || []).map(p => nameChip(p))),
          h('div', { class: 'banner-text' }, 'In the deck: ', ...sortRoles(d.deck || []).map(id => roleChip(id, 'small'))),
          h('div', { class: 'banner-text muted small' }, 'One card each; three lie face down in the center.')));
    case 'deal': {
      const r = role(d.role);
      return h('div', { class: 'log-private card-dealt', style: { '--c': TEAM[r.team]?.color } },
        h('div', { class: 'private-tag' }, '🔒 Only you'),
        h('div', { class: 'dealt' }, h('span', { class: 'dealt-icon' }, r.icon),
          h('div', {}, h('div', { class: 'dealt-label' }, 'You were dealt'), h('div', { class: 'dealt-role' }, r.label))),
        h('button', { type: 'button', class: 'link small', onclick: () => revealCard(true) }, 'Show card'));
    }
    case 'night_start':
      return banner('night', '🌙', 'Night falls', 'Everyone closes their eyes. Roles act in secret; you are woken only if your card acts.');
    case 'call':
    case 'turn':
      return null;  // shown live as a typing line; night calls stay hidden (their timing would leak roles)
    case 'day_start':
      return banner('day', '☀️', 'Day breaks', ev.text);
    case 'round':
      return h('div', { class: 'log-round' }, h('span', {}, `Round ${d.round} of ${G.rounds || d.round}`));
    case 'speech':
    case 'debrief':
      return speechEntry(d.speaker, d.said, ev.kind === 'debrief', at);
    case 'vote_call':
      return banner('vote', '🗳️', 'Time to vote', 'Everyone votes for one other player at the same time.');
    case 'votes':
      return h('div', { class: 'log-card votes' },
        h('div', { class: 'card-title' }, 'The votes'),
        h('div', { class: 'vote-rows' }, Object.entries(d.votes || {}).map(([voter, target]) =>
          h('div', { class: 'vote-row' }, nameChip(voter), h('span', { class: 'arrow', 'aria-label': 'votes for' }, '→'), nameChip(target)))));
    case 'deaths': {
      const dead = d.dead || [];
      return h('div', { class: 'log-card deaths' },
        h('div', { class: 'card-title' }, dead.length ? '☠️ ' + (dead.length === 1 ? 'One player dies' : `${dead.length} players die`) : '🕊️ Nobody dies'),
        dead.length ? h('div', { class: 'dead-row' }, dead.map(p => nameChip(p))) : null,
        h('div', { class: 'card-text muted' }, rich(ev.text)));
    }
    case 'reveal':
      return revealEntry(d);
    case 'night_recap':
      return h('div', { class: 'log-card recap' },
        h('div', { class: 'card-title' }, '🌙 What happened in the night'),
        h('ol', { class: 'recap-list' }, (d.steps || []).map(s => h('li', {}, rich(s)))));
    case 'result':
      return resultEntry(d);
    case 'debrief_start':
      return banner('debrief', '💬', 'After the game', 'Bluffs can drop now. Everyone gives their take.');
    default:
      if (priv) return privateEntry(ev.text);
      return h('div', { class: 'log-sys' }, rich(ev.text));
  }
}

function banner(kind, icon, title, text) {
  return h('div', { class: `log-banner ${kind}` },
    h('div', { class: 'banner-icon', 'aria-hidden': 'true' }, icon),
    h('div', {}, h('div', { class: 'banner-title' }, title), text ? h('div', { class: 'banner-text' }, rich(text)) : null));
}

function privateEntry(text) {
  return h('div', { class: 'log-private' }, h('div', { class: 'private-tag' }, '🔒 Only you'), h('div', { class: 'private-text' }, rich(text)));
}

function isAISeat(name) {
  const seat = seatOf(name);
  return seat ? seat.kind === 'ai' : false;
}

function speechEntry(speaker, text, after, at) {
  const mine = G.me && speaker === G.me;
  const atMe = !mine && mentions(text, G.me);
  const seat = seatOf(speaker);
  // A seat an AI took over mid-game was a person's until then.
  const ai = seat?.kind === 'ai' && !(seat.taken_over && at && seat.taken_over_at && at < seat.taken_over_at);
  return h('div', { class: 'msg' + (mine ? ' mine' : '') + (atMe ? ' at-me' : ''), style: { '--c': colorOf(speaker) } },
    avatar(speaker, { ai }),
    h('div', { class: 'msg-body' },
      h('div', { class: 'msg-head' },
        h('span', { class: 'msg-name' }, speaker),
        mine ? pill('You', 'you') : null,
        ai ? pill(seat.taken_over ? 'AI (took over)' : 'AI', 'ai') : null,
        after ? pill('after the game', 'muted') : null,
        atMe ? pill('mentions you', 'at') : null),
      h('div', { class: 'msg-text' + (text === '(says nothing)' || text === '(stays silent)' ? ' quiet' : '') }, rich(text))));
}

function revealEntry(d) {
  const starting = d.starting || {};
  const final = d.final || {};
  return h('div', { class: 'log-card reveal-table' },
    h('div', { class: 'card-title' }, '🎴 Every card, face up'),
    h('div', { class: 'reveal-rows' }, Object.keys(starting).map((p) => {
      const changed = starting[p] !== final[p];
      return h('div', { class: 'reveal-row' + (changed ? ' changed' : '') },
        nameChip(p),
        h('span', { class: 'muted small' }, 'started as'),
        roleChip(starting[p], 'small'),
        h('span', { class: 'arrow' }, changed ? '→' : '='),
        roleChip(final[p], 'small' + (changed ? ' strong' : '')));
    })),
    h('div', { class: 'reveal-center' }, h('span', { class: 'muted small' }, 'Center: '), (d.center || []).map(c => h('span', { class: 'center-card' }, c))));
}

function resultEntry(d) {
  const winners = d.winners || [];
  const sides = d.sides || [];
  const won = G.me && winners.includes(G.me);
  const title = sides.length ? `${listNames(sides)} ${sides.length === 1 ? 'wins' : 'win'}` : 'Nobody wins';
  return h('div', { class: 'log-result' + (won ? ' won' : G.me ? ' lost' : '') },
    h('div', { class: 'result-trophy', 'aria-hidden': 'true' }, sides.length ? '🏆' : '🌫️'),
    h('div', { class: 'result-title' }, title),
    winners.length ? h('div', { class: 'result-winners' }, winners.map(p => nameChip(p))) : null,
    G.me ? h('div', { class: 'result-you' }, won ? 'You win!' : 'You lose.') : null);
}

function gameChatEntry(msg) {
  if (msg.kind === 'system') return h('div', { class: 'log-sys notice' }, rich(msg.text));
  const who = chatName(msg);
  const mine = msg.user === S.me?.id;
  const atMe = !mine && mentions(msg.text, G.me || S.me?.name);
  return h('div', { class: 'msg chat' + (mine ? ' mine' : '') + (atMe ? ' at-me' : ''), style: { '--c': who.color } },
    h('span', { class: 'avatar', style: { '--c': who.color } }, initial(who.name)),
    h('div', { class: 'msg-body' },
      h('div', { class: 'msg-head' }, h('span', { class: 'msg-name' }, who.name), pill('table talk', 'muted'),
        atMe ? pill('mentions you', 'at') : null),
      h('div', { class: 'msg-text' }, rich(msg.text))));
}

function renderPresence() {
  const el = $('#presence');
  if (!el) return;
  const who = G.turn;
  if (!who || who === G.me || S.room?.status === 'finished') {
    el.classList.remove('on');
    fill(el);
    return;
  }
  const ai = isAISeat(who);
  el.classList.add('on');
  el.style.setProperty('--c', colorOf(who));
  fill(el, avatar(who, { ai, size: 'xs' }), h('span', { class: 'presence-name' }, who),
    ai ? ' is thinking' : ' is typing', h('span', { class: 'dots', 'aria-hidden': 'true' }, h('i'), h('i'), h('i')));
}

// ------------------------------------------------------------------ game: the dock (your move)

let dockKey = null;

function renderDock(focus = false) {
  const dock = $('#dock');
  if (!dock) return;
  const p = G.pending;
  // Only redraw when what the dock shows changes, so a half-typed message survives updates.
  const key = p ? `ask:${p.id}` : S.room?.status === 'finished' ? `over:${isHost()}` : `wait:${G.phase}:${G.turn}:${G.answered}`;
  if (key === dockKey) return;
  dockKey = key;
  dock.className = 'dock' + (p ? ' active' : '');
  const pinned = S.pinned;
  if (p && p.type === 'choose') fill(dock, choicePanel(p));
  else if (p && p.type === 'speak') fill(dock, speakPanel(p, focus));
  else if (S.room?.status === 'finished') fill(dock, postGamePanel());
  else fill(dock, waitingPanel());
  if (pinned) scrollLog();  // the dock's new height moved the log's bottom
}

function timer(p) {
  if (!p.deadline) return null;
  return h('span', { class: 'timer', 'data-deadline': String(p.deadline) }, timerText(p.deadline));
}

function timerText(deadline) {
  const left = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
  return `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
}

setInterval(() => {
  for (const el of document.querySelectorAll('.timer[data-deadline]')) {
    const deadline = Number(el.dataset.deadline);
    el.textContent = timerText(deadline);
    el.classList.toggle('low', deadline - Date.now() < 10000);
  }
}, 500);

const ACTION_VERBS = { player: 'look at their card', rob: 'swap cards with them', copy: 'become their role' };

function targetOf(id) {
  const m = id.match(/^(?:player|rob|copy):(.+)$/);
  if (m) return m[1];
  return G.players.includes(id) ? id : null;
}

function choicePanel(p) {
  const req = p.request;
  const vote = req.kind === 'vote';
  const icon = vote ? '🗳️' : req.role ? role(req.role).icon : '🌙';
  const opts = req.options;
  const skip = opts.find(o => o.id === 'skip');
  const main = opts.filter(o => o.id !== 'skip');
  const swap = main.length > 0 && main.every(o => o.id.startsWith('swap:'));
  const chosen = () => {
    if (swap) {
      const [a, b] = p.selected;
      if (!a || !b) return null;
      return main.find(o => o.id === `swap:${a}+${b}` || o.id === `swap:${b}+${a}`) || null;
    }
    return main.find(o => o.id === p.selected[0]) || null;
  };
  const redraw = () => fill($('#dock'), choicePanel(p));
  const pick = (id) => {
    if (swap) {
      p.selected = p.selected.includes(id) ? p.selected.filter(x => x !== id) : [...p.selected, id].slice(-2);
    } else {
      p.selected = [id];
    }
    redraw();
  };
  let grid;
  if (swap) {
    const names = G.players.filter(n => n !== G.me);
    grid = h('div', { class: 'option-grid players' }, names.map(n => h('button', {
      type: 'button', class: 'option target' + (p.selected.includes(n) ? ' on' : ''), style: { '--c': colorOf(n) },
      'aria-pressed': p.selected.includes(n) ? 'true' : 'false', onclick: () => pick(n),
    }, avatar(n, { size: 'sm' }), h('span', { class: 'option-name' }, n))));
  } else {
    grid = h('div', { class: 'option-grid' + (vote ? ' players' : '') }, main.map((o) => {
      const target = targetOf(o.id);
      const on = p.selected.includes(o.id);
      const verb = target && !vote ? ACTION_VERBS[o.id.split(':')[0]] : null;
      return h('button', {
        type: 'button', class: 'option' + (target ? ' target' : ' plain') + (on ? ' on' : ''), title: o.label,
        style: target ? { '--c': colorOf(target) } : {}, 'aria-pressed': on ? 'true' : 'false', onclick: () => pick(o.id),
      }, target ? avatar(target, { size: 'sm', ai: isAISeat(target) }) : h('span', { class: 'option-icon' }, '🎴'),
      target
        ? h('span', { class: 'option-text' }, h('span', { class: 'option-name' }, target), verb ? h('span', { class: 'option-sub' }, verb) : null)
        : h('span', { class: 'option-name' }, o.label));
    }));
  }
  const choice = chosen();
  const hint = swap
    ? (p.selected.length < 2 ? `Pick two players (${p.selected.length}/2)` : `Swap ${p.selected[0]} and ${p.selected[1]}`)
    : choice ? (vote ? `Vote for ${targetOf(choice.id)}` : choice.label) : vote ? 'Pick a player' : 'Pick one';
  return [
    h('div', { class: 'dock-head' },
      h('span', { class: 'dock-icon', 'aria-hidden': 'true' }, icon),
      h('div', { class: 'dock-title' }, vote ? 'Your vote' : `You wake up: ${req.acting_as || 'night action'}`),
      timer(p)),
    h('p', { class: 'dock-prompt' }, rich(req.prompt)),
    grid,
    h('div', { class: 'dock-actions' },
      h('span', { class: 'muted small' }, hint),
      skip ? btn(skip.label, () => answer('skip'), 'ghost') : null,
      btn(vote ? 'Cast vote' : 'Confirm', () => choice && answer(choice.id), 'primary', { disabled: !choice })),
  ];
}

function speakPanel(p, focus) {
  const req = p.request;
  const debrief = req.kind === 'debrief';
  const area = h('textarea', {
    class: 'composer-input', rows: 2, maxlength: req.max_chars,
    placeholder: debrief ? 'Your take on how it went…' : 'Make your case to the table…',
    'aria-label': 'What you say',
  });
  const count = h('span', { class: 'muted small count' }, `0/${req.max_chars}`);
  const say = () => {
    const text = area.value.trim();
    if (text) answer(text);
  };
  area.addEventListener('input', () => {
    count.textContent = `${area.value.length}/${req.max_chars}`;
    area.style.height = 'auto';
    area.style.height = Math.min(area.scrollHeight, 200) + 'px';
  });
  area.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); say(); }
  });
  if (focus) setTimeout(() => area.focus(), 30);
  return [
    h('div', { class: 'dock-head' },
      h('span', { class: 'dock-icon', 'aria-hidden': 'true' }, debrief ? '💬' : '🎙️'),
      h('div', { class: 'dock-title' }, debrief ? 'Your take on the game' : `Your turn to speak · round ${req.round} of ${req.rounds}`),
      timer(p)),
    h('p', { class: 'dock-prompt' }, debrief ? 'Everything is revealed. Anything to say to the table? (optional)' : req.prompt),
    h('div', { class: 'composer' }, area),
    h('div', { class: 'dock-actions' },
      count,
      h('span', { class: 'muted small hide-narrow' }, 'Enter to send · Shift+Enter for a new line'),
      btn(debrief ? 'Skip' : 'Stay quiet', () => answer(''), 'ghost'),
      btn('Say it', say, 'primary')),
  ];
}

function waitingPanel() {
  let icon = '⏳';
  let text = 'Waiting…';
  if (G.phase === 'setup') {
    icon = '🃏'; text = 'Dealing the cards…';
  } else if (G.phase === 'night') {
    icon = '🌙';
    text = G.answered === 'night' ? 'You close your eyes again. The night goes on…' : 'The village sleeps. You wake only if your card acts.';
  } else if (G.phase === 'day') {
    text = G.turn && G.turn !== G.me ? `${G.turn} has the floor.` : 'The discussion continues…';
    icon = '☀️';
  } else if (G.phase === 'vote') {
    icon = '🗳️';
    text = G.answered === 'vote' ? 'Vote cast. Waiting for everyone else…' : 'Votes are being cast…';
  } else if (G.phase === 'debrief') {
    icon = '💬'; text = G.turn ? `${G.turn} is giving their take…` : 'Takes on the game…';
  } else if (G.phase === 'end') {
    icon = '🏁'; text = 'Counting up…';
  }
  return h('div', { class: 'waiting' }, h('span', { class: 'dock-icon', 'aria-hidden': 'true' }, icon), h('span', {}, text));
}

function postGamePanel() {
  return [
    h('div', { class: 'post-game' },
      chatForm('Talk it over…'),
      h('div', { class: 'post-actions' },
        isHost() ? btn('Back to the lobby', () => send('reopen'), 'primary') : h('span', { class: 'muted small' }, 'The host can take everyone back to the lobby for another game.'),
        btn('Leave room', () => send('leave_room'), 'ghost'))),
  ];
}

// ------------------------------------------------------------------ game: sidebar

function renderSidebar() {
  const side = $('#sidebar');
  if (!side) return;
  fill(side, cardPanel(), playersPanel(), deckPanel(), sideActions());
}

function cardPanel() {
  if (!G.dealt) return h('div', { class: 'side-card my-card waiting-card' }, h('div', { class: 'muted' }, 'Your card is on its way…'));
  const r = role(G.dealt);
  const known = G.privates;
  const ended = G.final && G.me ? G.final[G.me] : null;
  return h('div', { class: 'side-card my-card', style: { '--c': TEAM[r.team]?.color } },
    h('div', { class: 'side-label' }, 'Your card'),
    h('button', { type: 'button', class: 'my-role', onclick: () => revealCard(true), title: 'Show card' },
      h('span', { class: 'my-role-icon' }, r.icon),
      h('div', {}, h('div', { class: 'my-role-name' }, r.label), h('div', { class: 'my-role-team' }, TEAM[r.team]?.label))),
    h('p', { class: 'small muted' }, rich(r.summary)),
    ended ? h('div', { class: 'ended-as' }, 'You ended as ', roleChip(ended, 'small')) : null,
    known.length ? h('div', { class: 'known' },
      h('div', { class: 'side-label' }, 'What you learned'),
      h('ul', {}, known.map(t => h('li', {}, rich(t))))) : null);
}

function playersPanel() {
  const host = isHost();
  const names = G.players.length ? G.players : (S.room?.seats || []).map(s => s.name);
  const winners = G.result?.winners || [];
  return h('div', { class: 'side-card' },
    h('div', { class: 'side-label' }, 'Players'),
    h('div', { class: 'player-list' }, names.map((name) => {
      const seat = seatOf(name);
      const ai = seat?.kind === 'ai';
      const me = name === G.me;
      const speaking = G.turn === name;
      const canKick = host && seat?.kind === 'human' && !me && S.room.status === 'playing';
      return h('div', { class: 'player' + (speaking ? ' speaking' : '') + (winners.includes(name) ? ' winner' : ''), style: { '--c': colorOf(name) } },
        avatar(name, { ai, size: 'sm' }),
        h('div', { class: 'player-info' },
          h('div', { class: 'player-name' }, name, me ? pill('You', 'you') : null, winners.includes(name) ? h('span', { title: 'Winner' }, ' 🏆') : null),
          h('div', { class: 'player-sub muted tiny' },
            ai ? (seat.taken_over ? `AI took over · ${modelLabel(seat.model)}` : modelLabel(seat.model)) : seat && !seat.online ? 'offline' : 'human',
            speaking ? h('span', { class: 'speaking-tag' }, ' · speaking') : null)),
        canKick ? h('button', {
          type: 'button', class: 'icon-btn', title: `Kick ${name}`, 'aria-label': `Kick ${name}`,
          onclick: () => confirmBox(`Kick ${name}?`,
            `An AI (${modelLabel(S.catalog.takeover_model)}) plays ${name}'s seat for the rest of the game, starting from everything ${name} has seen.`,
            'Kick', () => send('kick', { seat: seat.index }), { danger: true }),
        }, '✕') : null);
    })));
}

function deckPanel() {
  if (!G.deck.length) return null;
  const counts = {};
  for (const id of G.deck) counts[id] = (counts[id] || 0) + 1;
  return h('details', { class: 'side-card deck-panel', open: S.deckOpen, ontoggle: (e) => { S.deckOpen = e.target.open; } },
    h('summary', { class: 'side-label' }, `Roles in this game (${G.deck.length} cards)`),
    h('div', { class: 'deck-list' }, sortRoles(Object.keys(counts)).map((id) => {
      const r = role(id);
      return h('div', { class: 'deck-item', style: { '--c': TEAM[r.team]?.color } },
        h('div', { class: 'deck-item-head' }, h('span', { class: 'role-icon' }, r.icon), h('b', {}, r.label), counts[id] > 1 ? h('span', { class: 'muted' }, ` ×${counts[id]}`) : null),
        h('div', { class: 'muted tiny' }, r.summary));
    })),
    h('p', { class: 'muted tiny' }, 'Three of these cards are in the center.'));
}

function sideActions() {
  const playing = S.room?.status === 'playing';
  return h('div', { class: 'side-actions' },
    playing && isHost() ? btn('End game', () => confirmBox('End the game for everyone?', 'Nobody wins and the table goes back to the lobby.', 'End game', () => send('end_game'), { danger: true }), 'small danger-ghost') : null,
    playing
      ? btn('Leave game', () => confirmBox('Leave the game?', `An AI plays your seat for the rest of the game.`, 'Leave', () => send('leave_room'), { danger: true }), 'small ghost')
      : null);
}

// ------------------------------------------------------------------ start

if (S.token) connect();
render();
