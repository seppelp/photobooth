import { test, before, after } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import type { AddressInfo } from 'node:net';

const dir = fs.mkdtempSync(path.join(os.tmpdir(), 'pbr-test-'));
process.env.DATA_DIR = dir;
process.env.WEB_DIR = path.resolve(import.meta.dirname, '..', 'web');
const { server } = await import('../src/server.ts');
const { setUser } = await import('../src/auth.ts');
const { newBoxToken } = await import('../src/box.ts');

let base = '';
let token = '';
let cookie = '';
const PW = 'sehr-geheimes-passwort';

const box = (p: string, body: unknown, t = token) =>
  fetch(base + p, { method: 'POST', headers: { 'Content-Type': 'application/json', Authorization: 'Bearer ' + t }, body: JSON.stringify(body) });
const ui = (p: string, body?: unknown, extra: Record<string, string> = {}) =>
  fetch(base + p, body === undefined ? { headers: { Cookie: cookie } } : {
    method: 'POST', headers: { 'Content-Type': 'application/json', 'X-PBR': '1', Cookie: cookie, ...extra }, body: JSON.stringify(body),
  });

const EXPORT = {
  photobooth_version: '4.99.0', config_hash: 'h1', schema_hash: 's1',
  sections: [{ key: 'ftp', label: 'FTP', settings: [
    { key: 'title', name: 'ftp[title]', type: 'input', label: 'Titel' },
    { key: 'folder', name: 'ftp[folder]', type: 'input', label: 'Ordner' },
    { key: 'password', name: 'ftp[password]', type: 'input', label: 'Passwort', secret: true },
    { key: 'enabled', name: 'ftp[enabled]', type: 'checkbox', label: 'An' },
    { key: 'port', name: 'ftp[port]', type: 'number', label: 'Port', range_min: 1, range_max: 65535 },
    { key: 'type', name: 'ftp[type]', type: 'select', label: 'Typ', options: [{ value: 'ftp', label: 'FTP' }, { value: 'sftp', label: 'SFTP' }] },
  ] }, { key: 'start', label: 'Start', settings: [{ key: 'title', name: 'start_screen[title]', type: 'input', label: 'Titel Start' }] },
  { key: 'remotecontrol', label: 'Fernsteuerung', settings: [{ key: 'server_url', name: 'remotecontrol[server_url]', type: 'input', label: 'Server' }] }],
  values: { 'ftp[title]': 'Alt', 'ftp[folder]': 'bilder202611', 'ftp[password]': 'KLARTEXT-DARF-NICHT-GESPEICHERT-WERDEN', 'ftp[enabled]': false, 'ftp[port]': 21, 'ftp[type]': 'ftp', 'start_screen[title]': 'x' },
};

before(async () => {
  await new Promise<void>((r) => server.listen(0, '127.0.0.1', () => r()));
  base = `http://127.0.0.1:${(server.address() as AddressInfo).port}`;
  token = newBoxToken();
  setUser('seb', PW, { admin: true });
});
after(() => { server.close(); fs.rmSync(dir, { recursive: true, force: true }); });

test('Box ohne/mit falschem Token wird abgewiesen', async () => {
  assert.equal((await box('/api/box/poll', {}, '')).status, 401);
  assert.equal((await box('/api/box/poll', {}, 'x'.repeat(43))).status, 401);
  assert.equal(fs.readFileSync(path.join(dir, 'box-token.sha256'), 'utf8').includes(token), false, 'Token nur als Hash');
});

test('Poll verlangt Export, Export speichert Passwörter nie im Klartext', async () => {
  let r = await (await box('/api/box/poll', { agent_version: '1.0.0', photobooth_version: '4.99.0', config_hash: 'h1', schema_hash: 's1', status: { photos: 3 } })).json();
  assert.equal(r.need_export, true);
  assert.equal((await box('/api/box/export', EXPORT)).status, 200);
  assert.equal(fs.readFileSync(path.join(dir, 'export.json'), 'utf8').includes('KLARTEXT'), false);
  r = await (await box('/api/box/poll', { config_hash: 'h1', schema_hash: 's1', status: {} })).json();
  assert.equal(r.need_export, false);
  r = await (await box('/api/box/poll', { config_hash: 'h2', schema_hash: 's1', status: {} })).json();
  assert.equal(r.need_export, true, 'lokale Änderung an der Box wird erkannt');
});

test('Ohne Login kein Zugriff, Seiten leiten auf Login', async () => {
  assert.equal((await fetch(base + '/api/state')).status, 401);
  const r = await fetch(base + '/', { redirect: 'manual' });
  assert.equal(r.status, 302);
  assert.equal(r.headers.get('location'), '/login.html');
  assert.equal((await fetch(base + '/login.html')).status, 200);
});

test('Login: falsches Passwort, CSRF-Header fehlt, dann ok', async () => {
  assert.equal((await ui('/api/login', { user: 'seb', password: 'falsch-falsch' })).status, 401);
  const noHdr = await fetch(base + '/api/login', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ user: 'seb', password: PW }) });
  assert.equal(noHdr.status, 403);
  const foreign = await ui('/api/login', { user: 'seb', password: PW }, { Origin: 'https://evil.example' });
  assert.equal(foreign.status, 403);
  const r = await ui('/api/login', { user: 'seb', password: PW });
  assert.equal(r.status, 200);
  cookie = r.headers.get('set-cookie')!.split(';')[0];
  assert.match(r.headers.get('set-cookie')!, /HttpOnly; SameSite=Strict/);
});

test('Einstellungen: Passwort nur als „gesetzt"', async () => {
  const s = await (await ui('/api/settings')).json();
  assert.deepEqual(s.values['ftp[password]'], { secret: true, set: true });
});

test('Config-Auftrag: Prüfung, Weitergabe an die Box, Schwärzung im Browser', async () => {
  let r = await ui('/api/jobs', { type: 'config', changes: { 'foo[bar]': 1 } });
  assert.equal(r.status, 400);
  r = await ui('/api/jobs', { type: 'config', changes: { 'ftp[port]': 70000 } });
  assert.equal(r.status, 400);
  r = await ui('/api/jobs', { type: 'config', changes: { 'ftp[type]': 'scp' } });
  assert.equal(r.status, 400);
  r = await ui('/api/jobs', { type: 'config', changes: { 'ftp[folder]': '../etc' } });
  assert.equal(r.status, 400);
  r = await ui('/api/jobs', { type: 'config', changes: { 'remotecontrol[server_url]': 'https://evil.example' } });
  assert.equal(r.status, 400, 'Fernsteuerungs-Verbindung nur an der Box änderbar');
  assert.match((await r.json()).error, /nur im Adminpanel der Box/);
  r = await ui('/api/jobs', { type: 'config', changes: { 'ftp[title]': 'Neu', 'ftp[password]': 'geheim123', 'ftp[enabled]': 'true', 'ftp[port]': '22' } });
  assert.equal(r.status, 201);
  const job = await r.json();
  assert.equal(job.payload.changes['ftp[password]'], '••••');
  assert.equal(job.payload.derive_qr, true);
  const st = await (await ui('/api/state')).json();
  assert.equal(JSON.stringify(st).includes('geheim123'), false);
  const p = await (await box('/api/box/poll', { config_hash: 'h1', schema_hash: 's1', status: {} })).json();
  const forBox = p.jobs.find((j: any) => j.id === job.id);
  assert.equal(forBox.payload.changes['ftp[password]'], 'geheim123');
  assert.equal(forBox.payload.changes['ftp[enabled]'], true);
  assert.equal(forBox.payload.changes['ftp[port]'], 22);

  assert.equal((await box(`/api/box/jobs/${job.id}`, { state: 'waiting', message: 'wartet' })).status, 200);
  assert.equal((await box(`/api/box/jobs/${job.id}`, { state: 'running', message: 'läuft' })).status, 200);
  assert.equal((await ui(`/api/jobs/${job.id}/cancel`, {})).status, 409, 'laufende Aufträge nicht abbrechbar');
  assert.equal((await box(`/api/box/jobs/${job.id}`, { state: 'done', message: 'ok', log: ['a', 'b'], result: { upload_ok: true } })).status, 200);
  assert.equal((await box(`/api/box/jobs/${job.id}`, { state: 'running' })).status, 409, 'fertig bleibt fertig');
  assert.equal(fs.readFileSync(path.join(dir, 'jobs.json'), 'utf8').includes('geheim123'), false, 'nach Abschluss kein Passwort mehr gespeichert');
  const p2 = await (await box('/api/box/poll', { config_hash: 'h1', schema_hash: 's1', status: {} })).json();
  assert.equal(p2.jobs.length, 0);
});

test('Neue Feier: Prüfung, nur eine gleichzeitig, Abbrechen', async () => {
  assert.equal((await ui('/api/jobs', { type: 'new-event', title: 'X', folder: 'a b' })).status, 400);
  assert.equal((await ui('/api/jobs', { type: 'new-event', title: '', folder: 'bilder202612' })).status, 400);
  const r = await ui('/api/jobs', { type: 'new-event', title: 'Hochzeit Anna & Tom', folder: 'bilder202612', changes: { 'start_screen[title]': 'Hochzeit' } });
  assert.equal(r.status, 201);
  const job = await r.json();
  assert.equal((await ui('/api/jobs', { type: 'new-event', title: 'Noch eine', folder: 'bilder202701' })).status, 400);
  const p = await (await box('/api/box/poll', { config_hash: 'h1', schema_hash: 's1', status: {} })).json();
  assert.deepEqual(p.jobs[0].payload, { title: 'Hochzeit Anna & Tom', folder: 'bilder202612', changes: { 'start_screen[title]': 'Hochzeit' } });
  assert.equal((await ui(`/api/jobs/${job.id}/cancel`, {})).status, 200);
  const res = await (await box(`/api/box/jobs/${job.id}`, { state: 'running' })).json();
  assert.equal(res.cancelled, true, 'Box erfährt vom Abbruch');
});

test('Statische Dateien: kein Ausbruch aus dem Web-Ordner, Sicherheits-Header', async () => {
  const r = await fetch(base + '/..%2fpackage.json', { headers: { Cookie: cookie } });
  assert.ok([403, 404].includes(r.status));
  const i = await fetch(base + '/', { headers: { Cookie: cookie } });
  assert.equal(i.status, 200);
  assert.match(i.headers.get('content-security-policy')!, /default-src 'self'/);
});
