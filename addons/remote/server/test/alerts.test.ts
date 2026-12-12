import { test, beforeEach } from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';

process.env.DATA_DIR = fs.mkdtempSync(path.join(os.tmpdir(), 'pbr-alerts-'));
const { evaluate, setSender, resetAlerts, activeAlerts, currentProblems } = await import('../src/alerts.ts');

const sent: { title: string; state: string; key: string }[] = [];
setSender(async (b) => { sent.push(b); });
const MIN = 60_000;
const T0 = Date.parse('2026-12-20T18:00:00Z');
const box = (status: any, seenAgoMs = 0, now = T0) => ({ last_seen: new Date(now - seenAgoMs).toISOString(), status });
const ok = { upload: { ok: true, pending: 0, retrying: 0 }, camera: true, printer: 'Drucker X ist im Leerlauf.', print_jobs: 0, disk_free: 100e9 };

beforeEach(() => { sent.length = 0; resetAlerts(); });

test('alles in Ordnung: keine Meldung', async () => {
  await evaluate(box(ok), true, T0);
  assert.equal(sent.length, 0);
  assert.deepEqual(currentProblems(box(ok), true, T0), []);
});

test('Kamera fehlt: erst nach 3 min, nur einmal, dann Entwarnung', async () => {
  const bad = { ...ok, camera: false };
  await evaluate(box(bad), true, T0);
  await evaluate(box(bad), true, T0 + 2 * MIN);
  assert.equal(sent.length, 0, 'kurze Aussetzer melden nicht');
  await evaluate(box(bad), true, T0 + 3 * MIN);
  await evaluate(box(bad), true, T0 + 10 * MIN);
  assert.deepEqual(sent.map((s) => s.state), ['problem']);
  assert.equal(activeAlerts().length, 1);
  await evaluate(box(ok), true, T0 + 11 * MIN);
  assert.deepEqual(sent.map((s) => s.state), ['problem', 'ok']);
  assert.match(sent[1].title, /wieder in Ordnung/);
});

test('kurzes Problem verschwindet von selbst: weder Meldung noch Entwarnung', async () => {
  await evaluate(box({ ...ok, camera: false }), true, T0);
  await evaluate(box(ok), true, T0 + MIN);
  assert.equal(sent.length, 0);
});

test('Drucker steht nur mit wartenden Aufträgen; Upload-Fehler nach 10 min', async () => {
  assert.deepEqual(currentProblems(box({ ...ok, printer: 'Drucker X ist deaktiviert' }), true).map((p) => p.key), []);
  const bad = { ...ok, printer: 'printer X disabled since …', print_jobs: 2, upload: { ok: true, pending: 4, retrying: 4, last_error: '530 Login incorrect' } };
  assert.deepEqual(currentProblems(box(bad), true).map((p) => p.key).sort(), ['printer_paused', 'upload_retry']);
  await evaluate(box(bad), true, T0);
  await evaluate(box(bad), true, T0 + 10 * MIN);
  assert.deepEqual(sent.map((s) => s.key).sort(), ['printer_paused', 'upload_retry']);
});

test('Box schweigt: keine falsche Entwarnung, Offline-Meldung standardmäßig aus', async () => {
  const bad = { ...ok, camera: false };
  await evaluate(box(bad), true, T0);
  await evaluate(box(bad), true, T0 + 5 * MIN);
  assert.equal(sent.length, 1);
  await evaluate(box(bad, 30 * MIN, T0 + 35 * MIN), false, T0 + 35 * MIN);
  assert.equal(sent.length, 1, 'keine Entwarnung und keine Offline-Meldung');
  assert.deepEqual(currentProblems(box(ok, 30 * MIN), false), []);
});
