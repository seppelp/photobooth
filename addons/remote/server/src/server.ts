// Photobooth-Fernsteuerung — Webserver.
// Browser: Login (Sitzungs-Cookie), Status, Event-Profil, alle Einstellungen, Aufträge (/api/...).
// Fotobox: meldet sich per Bearer-Token unter /api/box/... (Polling); der Server ruft die Box nie selbst auf.
import http from 'node:http';
import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath } from 'node:url';
import {
  verifyPassword, createSession, sessionInfo, endSession, loginBlocked, loginFailed, loginOk, getUser, changePassword, type UserInfo,
} from './auth.ts';
import {
  boxTokenOk, recordPoll, recordExport, jobsForBox, updateJobFromBox, getBox, getExport, isOnline, listJobs, activeJobs,
  validateChanges, createConfigJob, createEventJob, cancelJob, EVENT_FIELDS, ONLINE_MS,
} from './box.ts';
import { evaluate, jobFailed, activeAlerts, alertsEnabled } from './alerts.ts';

const here = path.dirname(fileURLToPath(import.meta.url));
const WEB = path.resolve(process.env.WEB_DIR ?? path.join(here, '..', 'web'));
const PORT = Number(process.env.PORT ?? 8098);
const HOST = process.env.HOST ?? '0.0.0.0';
const AUTH = process.env.AUTH !== 'off'; // nur für lokale Entwicklung abschaltbar
const GALLERY_BASE = (process.env.GALLERY_BASE ?? '').replace(/\/?$/, '/');
const PUBLIC = new Set(['/login.html', '/login.js', '/style.css', '/api/login', '/health']);
const CHANGE_ONLY = new Set(['/change-password.html', '/change-password.js', '/style.css', '/api/me', '/api/logout', '/api/change-password']);
const COOKIE = 'pbr_sid';

const MIME: Record<string, string> = {
  '.html': 'text/html; charset=utf-8', '.js': 'text/javascript; charset=utf-8', '.css': 'text/css; charset=utf-8',
  '.json': 'application/json; charset=utf-8', '.svg': 'image/svg+xml', '.png': 'image/png',
};
const COMMON: Record<string, string> = {
  'X-Robots-Tag': 'noindex, nofollow', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
  'Content-Security-Policy': "default-src 'self'; img-src 'self' data:; style-src 'self'; frame-ancestors 'none'; form-action 'self'",
};

function respond(req: http.IncomingMessage, res: http.ServerResponse, status: number, headers: Record<string, string>, body: Buffer | string): void {
  let payload = typeof body === 'string' ? Buffer.from(body) : body;
  const h = { ...COMMON, ...headers };
  if (payload.length > 1024 && /\bgzip\b/.test(String(req.headers['accept-encoding'] ?? '')) && /json|html|javascript|css|svg/.test(h['Content-Type'] ?? '')) {
    payload = zlib.gzipSync(payload); h['Content-Encoding'] = 'gzip'; h['Vary'] = 'Accept-Encoding';
  }
  h['Content-Length'] = String(payload.length);
  res.writeHead(status, h);
  res.end(req.method === 'HEAD' ? undefined : payload);
}
const json = (req: http.IncomingMessage, res: http.ServerResponse, status: number, body: unknown, extra: Record<string, string> = {}) =>
  respond(req, res, status, { 'Content-Type': MIME['.json'], 'Cache-Control': 'no-store', ...extra }, JSON.stringify(body));
const parseCookies = (h: string | undefined): Record<string, string> =>
  Object.fromEntries((h ?? '').split(';').map((c) => c.trim().split('=')).filter((p) => p.length >= 2).map(([k, ...v]) => [k, v.join('=')]));
// Hinter Traefik hängt der Proxy die echte Client-Adresse ans Ende von X-Forwarded-For an.
const clientIp = (req: http.IncomingMessage) => String(req.headers['x-forwarded-for'] ?? req.socket.remoteAddress ?? '').split(',').pop()!.trim();
const isHttps = (req: http.IncomingMessage) => process.env.COOKIE_SECURE === '1' || req.headers['x-forwarded-proto'] === 'https';
const setCookie = (req: http.IncomingMessage, token: string, maxAge: number) =>
  `${COOKIE}=${token}; HttpOnly; SameSite=Strict; Path=/; Max-Age=${maxAge}${isHttps(req) ? '; Secure' : ''}`;

function readBody(req: http.IncomingMessage, limit = 16384): Promise<any> {
  return new Promise((resolve, reject) => {
    let n = 0; const chunks: Buffer[] = [];
    req.on('data', (c: Buffer) => { n += c.length; if (n > limit) { reject(new Error('zu groß')); req.destroy(); } else chunks.push(c); });
    req.on('end', () => { try { resolve(chunks.length ? JSON.parse(Buffer.concat(chunks).toString('utf8')) : {}); } catch { reject(new Error('ungültiges JSON')); } });
    req.on('error', reject);
  });
}

/* ---------- Live-Updates an offene Browser ---------- */
const clients = new Set<http.ServerResponse>();
const broadcast = (event: string, data: unknown = {}) => { for (const c of clients) c.write(`event: ${event}\ndata: ${JSON.stringify(data)}\n\n`); };
setInterval(() => { for (const c of clients) c.write(': ping\n\n'); }, 25000).unref();
// Online/Offline-Wechsel auch ohne neue Meldung der Box anzeigen
let wasOnline = isOnline();
setInterval(() => { const o = isOnline(); if (o !== wasOnline) { wasOnline = o; broadcast('state'); } }, 10000).unref();
// Meldungen (Webhook) – auch ohne Meldung der Box, damit „offline“ erkannt wird
const checkAlerts = () => { evaluate(getBox(), isOnline()).catch((e) => console.error('Meldungen:', e)); };
setInterval(checkAlerts, 30000).unref();

/** Galerie-Adresse wie auf der Box: Photobooth → FTP → Webseite (https), sonst GALLERY_BASE. */
function galleryBase(): string {
  const site = String(getExport()?.values?.['ftp[website]'] ?? '');
  return /^https:\/\/[A-Za-z0-9.-]+/.test(site) ? site.replace(/\/?$/, '/') : GALLERY_BASE;
}

function stateView() {
  const b = getBox();
  const e = getExport();
  return {
    online: isOnline(), online_ms: ONLINE_MS, box: b, gallery_base: galleryBase(),
    export: e ? { received: e.received, photobooth_version: e.photobooth_version, config_hash: e.config_hash, in_sync: e.config_hash === b.config_hash } : null,
    event_fields: EVENT_FIELDS, jobs: listJobs(), active: activeJobs().length,
    alerts: activeAlerts(), alerts_enabled: alertsEnabled(),
  };
}

/* ---------- Box-Schnittstelle ---------- */
async function boxApi(req: http.IncomingMessage, res: http.ServerResponse, pathname: string): Promise<void> {
  if (!boxTokenOk(req.headers.authorization)) return json(req, res, 401, { error: 'Token ungültig' });
  if (req.method !== 'POST') return json(req, res, 405, { error: 'nur POST' });
  if (pathname === '/api/box/poll') {
    const b = await readBody(req, 256 * 1024).catch(() => null);
    if (!b) return json(req, res, 400, { error: 'ungültig' });
    const r = recordPoll(b);
    checkAlerts();
    broadcast('state');
    const jobs = jobsForBox();
    return json(req, res, 200, { need_export: r.need_export, jobs, poll_seconds: jobs.length ? 10 : 30, server_time: new Date().toISOString() });
  }
  if (pathname === '/api/box/export') {
    const b = await readBody(req, 4 * 1024 * 1024).catch(() => null);
    const err = b ? recordExport(b) : 'ungültig';
    if (err) return json(req, res, 400, { error: err });
    broadcast('settings');
    return json(req, res, 200, { ok: true });
  }
  const m = /^\/api\/box\/jobs\/([0-9a-f-]{36})$/.exec(pathname);
  if (m) {
    const b = await readBody(req, 256 * 1024).catch(() => null);
    const r = updateJobFromBox(m[1], b);
    if (r.failed) jobFailed(r.failed.summary, r.failed.message).catch(() => {});
    broadcast('state');
    return json(req, res, r.ok ? 200 : 409, r);
  }
  return json(req, res, 404, { error: 'unbekannt' });
}

/* ---------- Browser-Schnittstelle ---------- */
async function api(req: http.IncomingMessage, res: http.ServerResponse, pathname: string, me: UserInfo | null): Promise<void> {
  const user = me?.name ?? null;
  const method = req.method ?? 'GET';
  if (method !== 'GET' && method !== 'HEAD') {
    // CSRF: eigener Header (löst bei Cross-Origin einen Preflight aus, den wir nie erlauben) + Origin-Prüfung
    const origin = req.headers.origin;
    if (req.headers['x-pbr'] !== '1' || (origin && new URL(origin).host !== req.headers.host)) return json(req, res, 403, { error: 'verboten' });
  }
  if (pathname === '/api/login' && method === 'POST') {
    const ip = clientIp(req); const wait = loginBlocked(ip);
    if (wait) return json(req, res, 429, { error: `Zu viele Versuche — bitte ${wait} s warten` }, { 'Retry-After': String(wait) });
    const b = await readBody(req).catch(() => null);
    if (!b || typeof b.user !== 'string' || typeof b.password !== 'string' || b.password.length > 256) return json(req, res, 400, { error: 'Ungültige Eingabe' });
    if (!verifyPassword(b.user.trim(), b.password)) { loginFailed(ip); return json(req, res, 401, { error: 'Benutzer oder Passwort falsch' }); }
    loginOk(ip);
    const name = b.user.trim(), s = createSession(name);
    return json(req, res, 200, { ok: true, user: name, mustChange: !!getUser(name)?.mustChange }, { 'Set-Cookie': setCookie(req, s.token, s.maxAge) });
  }
  if (!me || !user) return json(req, res, 401, { error: 'nicht angemeldet' });
  if (AUTH && me.mustChange && !CHANGE_ONLY.has(pathname)) return json(req, res, 403, { error: 'password_change_required' });

  if (pathname === '/api/change-password' && method === 'POST') {
    const ip = clientIp(req); const wait = loginBlocked(ip);
    if (wait) return json(req, res, 429, { error: `Zu viele Versuche — bitte ${wait} s warten` }, { 'Retry-After': String(wait) });
    const b = await readBody(req).catch(() => null);
    if (!b || typeof b.current !== 'string' || typeof b.next !== 'string') return json(req, res, 400, { error: 'Ungültige Eingabe' });
    if (!verifyPassword(user, b.current)) { loginFailed(ip); return json(req, res, 403, { error: 'Aktuelles Passwort falsch' }); }
    if (b.next === b.current) return json(req, res, 400, { error: 'Das neue Passwort muss sich vom alten unterscheiden' });
    const err = changePassword(user, b.next);
    if (err) return json(req, res, 400, { error: err });
    loginOk(ip);
    const s = createSession(user);
    return json(req, res, 200, { ok: true }, { 'Set-Cookie': setCookie(req, s.token, s.maxAge) });
  }
  if (pathname === '/api/logout' && method === 'POST') {
    endSession(parseCookies(req.headers.cookie)[COOKIE]);
    return json(req, res, 200, { ok: true }, { 'Set-Cookie': `${COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0` });
  }
  if (pathname === '/api/me') return json(req, res, 200, { user, admin: me.admin, mustChange: me.mustChange });
  if (pathname === '/api/state' && method === 'GET') return json(req, res, 200, stateView());
  if (pathname === '/api/settings' && method === 'GET') {
    const e = getExport();
    if (!e) return json(req, res, 404, { error: 'Die Box hat ihre Einstellungen noch nicht gemeldet' });
    return json(req, res, 200, { received: e.received, photobooth_version: e.photobooth_version, sections: e.sections, values: e.values });
  }
  if (pathname === '/api/jobs' && method === 'POST') {
    const b = await readBody(req, 512 * 1024).catch(() => null);
    if (!b) return json(req, res, 400, { error: 'Ungültige Eingabe' });
    const v = validateChanges(b.changes ?? {});
    if (v.errors.length) return json(req, res, 400, { error: v.errors.join(' · ') });
    if (b.type === 'config') {
      if (!Object.keys(v.changes).length) return json(req, res, 400, { error: 'Keine Änderungen' });
      const job = createConfigJob(user, v.changes, b.apply_now === true);
      broadcast('state');
      return json(req, res, 201, job);
    }
    if (b.type === 'new-event') {
      const r = createEventJob(user, String(b.title ?? ''), String(b.folder ?? '').trim(), v.changes, b.apply_now === true);
      if (typeof r === 'string') return json(req, res, 400, { error: r });
      broadcast('state');
      return json(req, res, 201, r);
    }
    return json(req, res, 400, { error: 'Unbekannte Auftragsart' });
  }
  const cm = /^\/api\/jobs\/([0-9a-f-]{36})\/cancel$/.exec(pathname);
  if (cm && method === 'POST') {
    const err = cancelJob(cm[1], user);
    if (err) return json(req, res, 409, { error: err });
    broadcast('state');
    return json(req, res, 200, { ok: true });
  }
  if (pathname === '/api/events') {
    res.writeHead(200, { ...COMMON, 'Content-Type': 'text/event-stream', 'Cache-Control': 'no-store', Connection: 'keep-alive', 'X-Accel-Buffering': 'no' });
    res.write('retry: 3000\n\n'); clients.add(res); req.on('close', () => clients.delete(res)); return;
  }
  return json(req, res, 404, { error: 'unbekannt' });
}

export const server = http.createServer(async (req, res) => {
  try {
    const url = new URL(req.url ?? '/', 'http://localhost');
    const pathname = decodeURIComponent(url.pathname);
    if (pathname.startsWith('/api/box/')) return await boxApi(req, res, pathname);

    const me: UserInfo | null = AUTH ? sessionInfo(parseCookies(req.headers.cookie)[COOKIE]) : { name: 'lokal', admin: true, mustChange: false };
    const user = me?.name ?? null;
    if (pathname.startsWith('/api/')) return await api(req, res, pathname, me);
    if (req.method !== 'GET' && req.method !== 'HEAD') return respond(req, res, 405, { 'Content-Type': 'text/plain', Allow: 'GET, HEAD' }, 'Method Not Allowed');
    if (pathname === '/health') return json(req, res, 200, { ok: true, box_online: isOnline(), last_seen: getBox().last_seen });
    if (AUTH && !user && !PUBLIC.has(pathname)) {
      if (pathname === '/' || pathname.endsWith('.html')) return respond(req, res, 302, { Location: '/login.html', 'Cache-Control': 'no-store' }, '');
      return json(req, res, 401, { error: 'nicht angemeldet' });
    }
    if (AUTH && me?.mustChange && !CHANGE_ONLY.has(pathname)) {
      if (pathname === '/' || pathname.endsWith('.html')) return respond(req, res, 302, { Location: '/change-password.html', 'Cache-Control': 'no-store' }, '');
      return json(req, res, 403, { error: 'password_change_required' });
    }
    if (pathname === '/login.html' && user && AUTH) return respond(req, res, 302, { Location: me?.mustChange ? '/change-password.html' : '/' }, '');
    const rel = pathname === '/' ? 'index.html' : pathname.replace(/^\/+/, '');
    const file = path.resolve(WEB, rel);
    if (file !== WEB && !file.startsWith(WEB + path.sep)) return respond(req, res, 403, { 'Content-Type': 'text/plain' }, 'Forbidden');
    if (!fs.existsSync(file) || !fs.statSync(file).isFile()) return respond(req, res, 404, { 'Content-Type': 'text/plain' }, 'Not Found');
    return respond(req, res, 200, { 'Content-Type': MIME[path.extname(file).toLowerCase()] ?? 'application/octet-stream', 'Cache-Control': 'no-cache' }, fs.readFileSync(file));
  } catch (e) {
    console.error('Fehler:', e);
    if (!res.headersSent) return respond(req, res, 500, { 'Content-Type': 'text/plain' }, 'Internal Server Error');
  }
});

if (process.argv[1] && path.resolve(process.argv[1]) === fileURLToPath(import.meta.url)) {
  server.listen(PORT, HOST, () => console.log(`photobooth-remote: http://${HOST}:${PORT}  (web=${WEB})`));
}
