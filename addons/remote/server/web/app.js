'use strict';
// Fotobox-Fernsteuerung — Oberfläche. Alle Texte von der Box werden als Text gesetzt (nie als HTML).
const H = { 'Content-Type': 'application/json', 'X-PBR': '1' };
const $ = (id) => document.getElementById(id);
let state = null;       // /api/state
let settings = null;    // /api/settings {sections, values}
let index = new Map();  // name -> Einstellung
const draft = new Map(); // offene Änderungen name -> Wert
let view = 'overview';
const openSections = new Set();

function el(tag, props = {}, ...kids) {
  const n = document.createElement(tag);
  for (const [k, v] of Object.entries(props)) {
    if (v === undefined || v === null || v === false) continue;
    if (k === 'class') n.className = v;
    else if (k === 'text') n.textContent = v;
    else if (k.startsWith('on')) n.addEventListener(k.slice(2), v);
    else if (k in n && typeof v !== 'string') n[k] = v;
    else n.setAttribute(k, v === true ? '' : v);
  }
  for (const c of kids.flat()) if (c !== null && c !== undefined && c !== false) n.append(c instanceof Node ? c : String(c));
  return n;
}
const plain = (s) => String(s ?? '').replace(/<[^>]*>/g, ' ').replace(/&nbsp;/g, ' ').replace(/&amp;/g, '&').replace(/\s+/g, ' ').trim();

async function api(path, opts = {}) {
  const r = await fetch(path, { cache: 'no-store', ...opts, headers: { ...H, ...(opts.headers || {}) } });
  if (r.status === 401) { location.href = '/login.html'; throw new Error('abgemeldet'); }
  const body = await r.json().catch(() => ({}));
  if (r.status === 403 && body.error === 'password_change_required') { location.href = '/change-password.html'; throw new Error('Passwort'); }
  if (!r.ok) throw new Error(body.error || `Fehler ${r.status}`);
  return body;
}

/* ---------- Formatierung ---------- */
const fmtBytes = (b) => (b == null ? '–' : b >= 1e9 ? (b / 1e9).toFixed(1) + ' GB' : b >= 1e6 ? (b / 1e6).toFixed(0) + ' MB' : Math.round(b / 1e3) + ' kB');
function ago(iso) {
  if (!iso) return '–';
  const s = Math.max(0, (Date.now() - Date.parse(iso)) / 1000);
  if (s < 60) return `vor ${Math.round(s)} s`;
  if (s < 3600) return `vor ${Math.round(s / 60)} min`;
  if (s < 86400) return `vor ${Math.round(s / 3600)} h`;
  return new Date(iso).toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' });
}
function dur(s) {
  if (s == null) return '–';
  if (s >= 1e6) return 'lange';
  if (s < 60) return `${s} s`;
  if (s < 3600) return `${Math.floor(s / 60)} min`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ${Math.floor((s % 3600) / 60)} min`;
  return `${Math.floor(s / 86400)} Tage`;
}
const when = (iso) => (iso ? new Date(iso).toLocaleString('de-DE', { dateStyle: 'short', timeStyle: 'short' }) : '–');
// entspricht grob Photobooths SlugUtility (nur Vorschau; die Box rechnet selbst)
const slug = (t) => (String(t).replace(/ß/g, 'ss').replace(/[^\p{L}\p{N}]+/gu, '-').normalize('NFKD').replace(/[̀-ͯ]/g, '')
  .replace(/[^-\w]+/g, '').replace(/^-+|-+$/g, '').replace(/-+/g, '-').toLowerCase()) || 'n-a';
const STATE_TXT = { pending: 'wartet auf Box', waiting: 'wartet', running: 'läuft', done: 'fertig', failed: 'fehlgeschlagen', cancelled: 'abgebrochen' };

/* ---------- Laden ---------- */
async function loadState() {
  state = await api('/api/state');
  renderHeader(); renderBanners();
  if (view === 'overview') renderOverview();
  if (view === 'jobs') renderJobs();
  if (view === 'event') renderEventPreview();
}
async function loadSettings() {
  try { settings = await api('/api/settings'); } catch { settings = null; }
  index = new Map((settings?.sections ?? []).flatMap((s) => s.settings.map((x) => [x.name, x])));
  for (const k of [...draft.keys()]) if (!index.has(k)) draft.delete(k);
  if (view === 'settings') renderSettings();
  if (view === 'profile') renderProfile();
  if (view === 'event') renderEventFields();
  renderChangebar(); renderBanners();
}
let stTimer = null;
const loadStateSoon = () => { clearTimeout(stTimer); stTimer = setTimeout(() => loadState().catch(() => {}), 300); };

/* ---------- Kopf, Hinweise ---------- */
function renderHeader() {
  const p = $('online'); const on = state.online;
  p.replaceChildren(el('span', { class: 'dot ' + (on ? 'ok' : 'bad') }), el('span', { text: on ? `Box online · ${ago(state.box.last_seen)}` : `Box offline · zuletzt ${ago(state.box.last_seen)}` }));
}
function renderBanners() {
  const b = $('banners'); b.replaceChildren();
  if (!state) return;
  if (!state.box.last_seen) b.append(el('div', { class: 'banner info', text: 'Die Fotobox hat sich noch nie gemeldet. Ist der Agent auf der Box eingerichtet und das VPN verbunden?' }));
  else if (!state.online) b.append(el('div', { class: 'banner bad', text: `Die Fotobox ist gerade nicht erreichbar (zuletzt ${ago(state.box.last_seen)}). Aufträge bleiben stehen und laufen, sobald sie sich wieder meldet.` }));
  if (state.export && !state.export.in_sync) b.append(el('div', { class: 'banner', text: 'Auf der Box wurden Einstellungen geändert (z. B. direkt im Photobooth-Adminbereich). Die Anzeige aktualisiert sich bei der nächsten Meldung der Box.' }));
  for (const a of state.alerts || []) b.append(el('div', { class: 'banner bad', text: `${a.title} (seit ${ago(a.since).replace('vor ', '')})` }));
  const up = state.box.status?.upload;
  if (up && up.ok === false) b.append(el('div', { class: 'banner bad', text: 'Upload-Status nicht lesbar: ' + up.error }));
  else if (up?.retrying) b.append(el('div', { class: 'banner', text: `${up.retrying} Foto(s) konnten noch nicht hochgeladen werden: ${up.last_error || 'unbekannter Fehler'}` }));
}

/* ---------- Übersicht ---------- */
function printerCard(st) {
  const paused = /disabled|deaktiviert/i.test(st.printer || '');
  if (st.printer_connected === false) {
    return card('Drucker', 'nicht angeschlossen', 'Druck-Knöpfe sind ausgeblendet, bis er dran und an ist', 'warn');
  }
  const v = st.print_jobs ? `${st.print_jobs} Druck(e)` : paused ? 'angehalten' : 'bereit';
  const s = (st.printer_connected === true ? 'angeschlossen · ' : '') + plain(st.printer).slice(0, 70);
  return card('Drucker', v, s, paused ? 'bad' : 'ok');
}

function card(k, v, s, cls) {
  return el('div', { class: 'card' }, el('div', { class: 'k', text: k }), el('div', { class: 'v' }, cls ? el('span', { class: 'dot ' + cls }) : null, cls ? ' ' : null, v), s ? el('div', { class: 's', text: s }) : null);
}
function renderOverview() {
  const st = state.box.status || {};
  const up = st.upload || {};
  const cards = [
    card('Fotos dieser Feier', st.photos ?? '–', st.last_photo ? 'letztes ' + ago(st.last_photo) : ''),
    card('Upload', up.ok === false ? 'Fehler' : up.pending ? `${up.pending} offen` : 'alles oben', up.pending ? fmtBytes(up.pending_bytes) + ' warten' : `${up.done ?? 0} hochgeladen`, up.ok === false || up.retrying ? 'bad' : up.pending ? 'warn' : 'ok'),
    card('Kamera', st.camera ? 'verbunden' : 'nicht gefunden', st.camera_name || '', st.camera ? 'ok' : 'bad'),
    printerCard(st),
    card('Box ruht seit', dur(st.idle_seconds), 'Änderungen warten auf 60 s Ruhe'),
    card('Speicher frei', fmtBytes(st.disk_free), st.disk_total ? 'von ' + fmtBytes(st.disk_total) : ''),
    card('Versionen', 'Photobooth ' + (state.box.photobooth_version || '–'), 'Agent ' + (state.box.agent_version || '–')),
  ];
  $('cards').replaceChildren(...cards);
  const ev = st.event || {};
  $('current').replaceChildren(
    el('tr', {}, el('th', { text: 'Name' }), el('td', { text: ev.title || '–' })),
    el('tr', {}, el('th', { text: 'Ordner' }), el('td', { class: 'mono', text: ev.folder || '–' })),
    el('tr', {}, el('th', { text: 'QR-Code' }), el('td', {}, ev.qr_url ? el('a', { href: ev.qr_url, target: '_blank', rel: 'noopener', class: 'mono', text: ev.qr_url }) : '–')),
  );
  const act = state.jobs.filter((j) => ['pending', 'waiting', 'running'].includes(j.state));
  $('active-jobs').replaceChildren(...(act.length ? act.map(jobEl) : [el('p', { class: 'dim', text: 'Keine.' })]));
  const arch = st.archives || [];
  $('archives').replaceChildren(
    el('tr', {}, el('th', { text: 'Ordner' }), el('th', { text: 'Feier' }), el('th', { text: 'Fotos' }), el('th', { text: 'Größe' }), el('th', { text: 'archiviert' })),
    ...(arch.length ? arch.map((a) => el('tr', {}, el('td', { class: 'mono', text: a.name }), el('td', { text: a.title || '–' }), el('td', { text: a.photos ?? '–' }), el('td', { text: fmtBytes(a.bytes) }), el('td', { text: when(a.created) })))
      : [el('tr', {}, el('td', { colspan: '5', class: 'dim', text: 'Noch keine Archive.' }))]),
  );
}

/* ---------- Aufträge ---------- */
function jobEl(j) {
  const cancel = ['pending', 'waiting'].includes(j.state)
    ? el('button', { class: 'small danger', text: 'Abbrechen', onclick: async (e) => {
      if (!confirm('Auftrag abbrechen?')) return;
      e.target.disabled = true;
      try { await api(`/api/jobs/${j.id}/cancel`, { method: 'POST', body: '{}' }); } catch (x) { alert(x.message); }
      loadStateSoon();
    } }) : null;
  const changes = j.payload?.changes && Object.keys(j.payload.changes).length
    ? el('details', {}, el('summary', { class: 'small', text: 'Änderungen' }), el('pre', { text: Object.entries(j.payload.changes).map(([k, v]) => `${index.get(k)?.label || k}: ${JSON.stringify(v)}`).join('\n') })) : null;
  const res = j.result?.qr_url ? el('div', { class: 'small' }, 'QR-Code: ', el('a', { href: j.result.qr_url, target: '_blank', rel: 'noopener', text: j.result.qr_url })) : null;
  return el('div', { class: 'job' },
    el('div', { class: 'head' }, el('span', { class: 'state ' + j.state, text: STATE_TXT[j.state] || j.state }), el('b', { class: 'grow', text: j.summary }),
      el('span', { class: 'dim small', text: `${j.by} · ${when(j.created)}${j.apply_now ? ' · sofort' : ''}` }), cancel),
    el('div', { class: 'small', text: j.message }), res, changes,
    j.log?.length ? el('details', {}, el('summary', { class: 'small', text: 'Protokoll' }), el('pre', { text: j.log.join('\n') })) : null);
}
function renderJobs() {
  $('jobs').replaceChildren(...(state.jobs.length ? state.jobs.map(jobEl) : [el('p', { class: 'dim', text: 'Noch keine Aufträge.' })]));
}

/* ---------- Einstellungsfelder ---------- */
const orig = (name) => settings?.values?.[name];
// Zwei getrennte Änderungslisten: Einstellungen/Event-Profil (Leiste unten) und „Neue Feier“ (eigener Auftrag)
const MAIN = { draft, onChange: () => renderChangebar() };
const evDraft = new Map();
const EVENT = { draft: evDraft, onChange: (s) => onEventFieldChange(s) };
const cur = (name, store = MAIN) => (store.draft.has(name) ? store.draft.get(name) : orig(name));
function same(s, a, b) {
  if (s.type === 'checkbox') return !!a === !!b;
  if (s.type === 'number' || s.type === 'range') return Number(a) === Number(b);
  if (s.type === 'multi-select') return JSON.stringify([...(a || [])].map(String).sort()) === JSON.stringify([...(b || [])].map(String).sort());
  return String(a ?? '') === String(b ?? '');
}
function setDraft(s, v, row, store = MAIN) {
  const d = store.draft;
  if (s.secret) { if (v === '') d.delete(s.name); else d.set(s.name, v); }
  else if (same(s, v, orig(s.name))) d.delete(s.name); else d.set(s.name, v);
  row?.classList.toggle('changed', d.has(s.name));
  store.onChange(s);
}
const setDraftStore = (s, v, row, store) => setDraft(s, v, row, store);
function control(s, row, store = MAIN) {
  const c = controlInner(s, row, store);
  if (s.readonly) {
    for (const i of (c.matches?.('input,select') ? [c] : c.querySelectorAll('input,select'))) i.disabled = true;
    return el('span', { class: 'ctl' }, c, el('span', { class: 'dim small', text: 'nur an der Box änderbar' }));
  }
  return c;
}
function controlInner(s, row, store = MAIN) {
  const v = cur(s.name, store);
  const setDraft = (sx, vx, rx) => setDraftStore(sx, vx, rx, store);
  const id = 'f_' + s.name.replace(/[^\w]/g, '_') + '_' + view;
  if (s.secret) {
    const set = v && typeof v === 'object' ? v.set : false;
    return el('input', { id, type: 'password', autocomplete: 'new-password', value: store.draft.get(s.name) || '', placeholder: set ? 'gesetzt – leer lassen = unverändert' : 'nicht gesetzt', oninput: (e) => setDraft(s, e.target.value, row) });
  }
  switch (s.type) {
    case 'checkbox':
      return el('input', { id, type: 'checkbox', checked: !!v, onchange: (e) => setDraft(s, e.target.checked, row) });
    case 'select': {
      const opts = (s.options || []).map((o) => el('option', { value: o.value, text: o.label || o.value, selected: String(v) === o.value }));
      if (!(s.options || []).some((o) => o.value === String(v))) opts.unshift(el('option', { value: String(v ?? ''), text: `(${v ?? 'leer'})`, selected: true }));
      return el('select', { id, onchange: (e) => setDraft(s, e.target.value, row) }, opts);
    }
    case 'multi-select': {
      const chosen = new Set((Array.isArray(v) ? v : []).map(String));
      const box = el('div', { class: 'multi' });
      for (const o of s.options || []) {
        box.append(el('label', {}, el('input', { type: 'checkbox', checked: chosen.has(o.value), onchange: (e) => {
          if (e.target.checked) chosen.add(o.value); else chosen.delete(o.value);
          setDraft(s, [...chosen], row);
        } }), o.label || o.value));
      }
      return box;
    }
    case 'range': {
      const out = el('output', { text: String(v ?? '') + (s.unit ? ' ' + s.unit : '') });
      const inp = el('input', { id, type: 'range', min: s.range_min ?? 0, max: s.range_max ?? 100, step: s.range_step ?? 1, value: v ?? 0,
        oninput: (e) => { out.textContent = e.target.value + (s.unit ? ' ' + s.unit : ''); setDraft(s, Number(e.target.value), row); } });
      return el('span', { class: 'ctl' }, inp, out);
    }
    case 'number':
      return el('span', { class: 'ctl' }, el('input', { id, type: 'number', value: v ?? '', min: s.range_min, max: s.range_max, step: s.range_step ?? 'any',
        oninput: (e) => { if (e.target.value !== '') setDraft(s, Number(e.target.value), row); } }), s.unit ? el('span', { class: 'dim', text: s.unit }) : null);
    case 'color':
      return el('span', { class: 'ctl' },
        el('input', { id, type: 'text', value: v ?? '', oninput: (e) => setDraft(s, e.target.value, row) }));
    default: {
      // Photobooth trägt für leere Bild-Einstellungen Ersatzwerte ein (z. B. zufälliger Demo-Rahmen) – nicht als echten Wert zeigen
      const fallback = typeof v === 'string' && /api\/randomImg\.php/.test(v) && !store.draft.has(s.name);
      return el('input', { id, type: 'text', value: fallback ? '' : (v ?? ''),
        placeholder: fallback ? 'kein Rahmen/Bild gewählt (Photobooth nimmt ein zufälliges Demo-Bild)' : (s.placeholder ? String(s.placeholder) : undefined),
        oninput: (e) => setDraft(s, e.target.value, row) });
    }
  }
}
function fieldEl(s, store = MAIN) {
  const row = el('div', { class: 'field' + (store.draft.has(s.name) ? ' changed' : ''), 'data-name': s.name, 'data-search': (s.label + ' ' + s.name + ' ' + plain(s.help)).toLowerCase() });
  const id = 'f_' + s.name.replace(/[^\w]/g, '_') + '_' + view;
  row.append(el('div', {}, el('label', { class: 'lbl', for: id, text: s.label || s.key }), el('div', { class: 'nm', text: s.name })), control(s, row, store));
  if (s.help) row.append(el('div', { class: 'help', text: plain(s.help) }));
  return row;
}
function noSettings(target) {
  target.replaceChildren(el('p', { class: 'dim', text: 'Die Box hat ihre Einstellungen noch nicht gemeldet. Sobald sie online ist, erscheinen sie hier.' }));
}

function renderProfile() {
  const t = $('profile');
  if (!settings) return noSettings(t);
  const fields = state.event_fields.map((n) => index.get(n)).filter(Boolean);
  const box = el('section', { class: 'box' }, el('h2', { text: 'Event-Profil' }),
    el('p', { class: 'dim small', text: 'Ändern sich Name oder Ordner, passt die Box die QR-Adresse automatisch an (Galerie-Basis + Ordner + Name). Für eine ganz neue Feier lieber „Neue Feier" nutzen — dann werden auch die alten Fotos archiviert.' }),
    ...fields.map((f) => fieldEl(f)));
  t.replaceChildren(box);
}

function renderSettings() {
  const t = $('settings');
  if (!settings) return noSettings(t);
  const showExpert = $('adv').checked;
  const nodes = settings.sections.map((sec) => {
    const d = el('details', { class: 'sec', open: openSections.has(sec.key), 'data-key': sec.key },
      el('summary', {}, sec.label || sec.key, ' ', el('span', { class: 'dim', text: `(${sec.settings.length})` })),
      ...sec.settings.map((s) => { const f = fieldEl(s, MAIN); f.dataset.view = s.view || ''; return f; }));
    d.addEventListener('toggle', () => { if (d.open) openSections.add(sec.key); else openSections.delete(sec.key); });
    d.dataset.view = sec.view || '';
    return d;
  });
  t.replaceChildren(...nodes);
  applyFilter(showExpert);
}
function applyFilter(showExpert = $('adv').checked) {
  const q = $('search').value.trim().toLowerCase();
  for (const d of $('settings').querySelectorAll('details.sec')) {
    let any = 0;
    for (const f of d.querySelectorAll('.field')) {
      const ok = (showExpert || f.dataset.view !== 'expert' || draft.has(f.dataset.name)) && (!q || f.dataset.search.includes(q));
      f.hidden = !ok; if (ok) any++;
    }
    d.hidden = !any || (!showExpert && d.dataset.view === 'expert' && !q);
    if (q) d.open = any > 0; else d.open = openSections.has(d.dataset.key);
    const sum = d.querySelector('summary .dim'); if (sum) sum.textContent = `(${any})`;
  }
}

/* ---------- Änderungsleiste ---------- */
function renderChangebar() {
  const bar = $('changebar');
  bar.hidden = draft.size === 0;
  if (!draft.size) return;
  const names = [...draft.keys()].map((n) => index.get(n)?.label || n);
  const qr = draft.has('ftp[title]') || draft.has('ftp[folder]') ? ' · QR-Adresse wird angepasst' : '';
  $('cb-text').textContent = `${draft.size} Änderung${draft.size === 1 ? '' : 'en'}: ${names.slice(0, 3).join(', ')}${names.length > 3 ? ' …' : ''}${qr}`;
}
async function submitDraft(applyNow) {
  if (!draft.size) return;
  if (applyNow && !confirm('Sofort übernehmen — auch wenn gerade jemand Fotos macht oder druckt?')) return;
  for (const b of $('changebar').querySelectorAll('button')) b.disabled = true;
  try {
    await api('/api/jobs', { method: 'POST', body: JSON.stringify({ type: 'config', changes: Object.fromEntries(draft), apply_now: applyNow }) });
    draft.clear(); renderChangebar(); show('jobs');
  } catch (x) { alert(x.message); }
  for (const b of $('changebar').querySelectorAll('button')) b.disabled = false;
}

/* ---------- Neue Feier ---------- */
function suggestFolder() {
  const d = new Date();
  let f = `bilder${d.getFullYear()}${String(d.getMonth() + 1).padStart(2, '0')}`;
  const current = state?.box?.status?.event?.folder;
  if (f === current) f += 'b';
  return f;
}
const EVENT_SKIP = new Set(['ftp[title]', 'ftp[folder]']);
// Texte gehören zur jeweiligen Feier: in „Neue Feier“ starten sie leer (der Startbildschirm-Titel folgt dem Namen).
const EVENT_TEXTS = ['start_screen[subtitle]', 'event[textLeft]', 'event[textRight]', 'textoncollage[line1]', 'textoncollage[line2]', 'textoncollage[line3]'];
function renderEventFields(force = false) {
  const t = $('ev-fields');
  if (!settings) return noSettings(t);
  if (!force && t.childElementCount) return; // laufende Eingaben nicht verwerfen
  evDraft.clear();
  for (const n of EVENT_TEXTS) if (index.has(n) && String(orig(n) ?? '') !== '') evDraft.set(n, '');
  const fields = state.event_fields.filter((n) => !EVENT_SKIP.has(n)).map((n) => index.get(n)).filter(Boolean);
  t.replaceChildren(...fields.map((f) => fieldEl(f, EVENT)));
  mirrorTitle();
}
// „Startbildschirm-Titel = Name der Feier“: Feld läuft mit, bis man es selbst ändert
function mirrorTitle() {
  if (!$('ev-copy').checked) return;
  const s = index.get('start_screen[title]');
  const input = $('ev-fields').querySelector('[data-name="start_screen[title]"] input');
  const title = $('ev-title').value.trim();
  if (!s || !input || !title) return;
  input.value = title;
  setDraft(s, title, input.closest('.field'), { draft: evDraft, onChange: () => {} });
}
function onEventFieldChange(s) {
  if (s.name === 'start_screen[title]' && document.activeElement?.closest?.('[data-name="start_screen[title]"]')) $('ev-copy').checked = false;
  $('ev-count').textContent = evDraft.size ? (evDraft.size === 1 ? '1 Einstellung weicht' : `${evDraft.size} Einstellungen weichen`) + ' von der laufenden Feier ab' : 'Alles wie bei der laufenden Feier';
}
function renderEventPreview() {
  if (!$('ev-folder').value && !$('ev-folder').dataset.touched) $('ev-folder').value = suggestFolder();
  const title = $('ev-title').value.trim(), folder = $('ev-folder').value.trim();
  $('ev-qr').textContent = title && folder ? `${state?.gallery_base || ''}${folder}/${slug(title)}/` : '–';
  const busy = state?.jobs?.some((j) => j.type === 'new-event' && ['pending', 'waiting', 'running'].includes(j.state));
  $('ev-start').disabled = !!busy;
  $('ev-msg').textContent = busy ? 'Es läuft bereits „Neue Feier starten" (siehe Aufträge).' : '';
}
async function startEvent() {
  const title = $('ev-title').value.trim(), folder = $('ev-folder').value.trim();
  if (!title) return alert('Bitte einen Namen für die Feier eingeben.');
  if (!/^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/.test(folder)) return alert('Ordner: nur Buchstaben, Ziffern, Punkt, Unterstrich und Bindestrich.');
  const curEv = state?.box?.status?.event || {};
  if (folder === curEv.folder && slug(title) === slug(curEv.title || '')) return alert('Name und Ordner sind dieselben wie bei der laufenden Feier — die Galerie würde gemischt.');
  mirrorTitle();
  const n = state?.box?.status?.photos ?? 0;
  const extra = evDraft.size ? `\n\nAußerdem ${evDraft.size} geänderte Einstellung(en): ${[...evDraft.keys()].map((k) => index.get(k)?.label || k).join(', ')}.` : '';
  if (!confirm(`Neue Feier „${title}" starten?\n\nDie ${n} Fotos der laufenden Feier „${curEv.title || '–'}" werden auf der Box ins Archiv verschoben, die Galerie der Fotobox ist danach leer.${extra}`)) return;
  $('ev-start').disabled = true;
  try {
    await api('/api/jobs', { method: 'POST', body: JSON.stringify({ type: 'new-event', title, folder, changes: Object.fromEntries(evDraft), apply_now: $('ev-now').checked }) });
    $('ev-title').value = ''; $('ev-folder').value = ''; delete $('ev-folder').dataset.touched;
    evDraft.clear(); $('ev-copy').checked = true; renderEventFields(true); onEventFieldChange({});
    show('jobs');
  } catch (x) { alert(x.message); $('ev-start').disabled = false; }
}

/* ---------- Navigation ---------- */
function show(v) {
  view = v;
  for (const b of $('nav').querySelectorAll('button')) b.classList.toggle('on', b.dataset.view === v);
  for (const p of document.querySelectorAll('[data-page]')) p.hidden = p.dataset.page !== v;
  if (!state) return;
  if (v === 'overview') renderOverview();
  if (v === 'jobs') renderJobs();
  if (v === 'event') { renderEventPreview(); renderEventFields(); onEventFieldChange({}); }
  if (v === 'profile') renderProfile();
  if (v === 'settings') renderSettings();
  history.replaceState(null, '', '#' + v);
}

$('nav').addEventListener('click', (e) => { const b = e.target.closest('button'); if (b) show(b.dataset.view); });
$('logout').onclick = async () => { await api('/api/logout', { method: 'POST', body: '{}' }).catch(() => {}); location.href = '/login.html'; };
$('search').addEventListener('input', () => applyFilter());
$('adv').addEventListener('change', () => applyFilter());
$('cb-apply').onclick = () => submitDraft(false);
$('cb-now').onclick = () => submitDraft(true);
$('cb-discard').onclick = () => { if (confirm('Alle offenen Änderungen verwerfen?')) { draft.clear(); renderChangebar(); show(view); } };
$('ev-title').addEventListener('input', () => { renderEventPreview(); mirrorTitle(); onEventFieldChange({}); });
$('ev-copy').addEventListener('change', () => { mirrorTitle(); onEventFieldChange({}); });
$('ev-folder').addEventListener('input', () => { $('ev-folder').dataset.touched = '1'; renderEventPreview(); });
$('ev-start').onclick = startEvent;
window.addEventListener('hashchange', () => { const v = location.hash.slice(1); if (v !== view && $('nav').querySelector(`[data-view="${v}"]`)) show(v); });
window.addEventListener('beforeunload', (e) => { if (draft.size || evDraft.size) { e.preventDefault(); e.returnValue = ''; } });
setInterval(() => { if (state) renderHeader(); }, 5000);

(async () => {
  const me = await api('/api/me');
  $('me').textContent = me.user;
  await loadState();
  await loadSettings();
  const start = location.hash.slice(1);
  show(['overview', 'event', 'profile', 'settings', 'jobs'].includes(start) ? start : 'overview');
  const es = new EventSource('/api/events');
  es.addEventListener('state', loadStateSoon);
  es.addEventListener('settings', () => loadSettings().catch(() => {}));
})().catch((x) => { $('banners').replaceChildren(el('div', { class: 'banner bad', text: 'Fehler beim Laden: ' + x.message })); });
