// Zustand der Fotobox und Auftragsliste. Die Box meldet sich selbst (Polling), der Server schickt nie etwas aktiv.
import crypto from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';
import { DATA_DIR, readJson, writeJsonAtomic } from './auth.ts';

export const SECRET_RE = /\[(password|pin|rental_pin|token|secret|key_password)\]$/;
/** Nur am Gerät änderbar: Verbindung zur Fernsteuerung (Schutz vor Aussperren). */
export const READONLY_RE = /^remotecontrol\[/;
export const FOLDER_RE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$/;
export const ONLINE_MS = 120_000;

/** Felder des Event-Profils (oben auf der Seite). Reihenfolge = Anzeige. */
export const EVENT_FIELDS = [
  'ftp[title]', 'ftp[folder]',
  'start_screen[title]', 'start_screen[title_visible]', 'start_screen[subtitle]', 'start_screen[subtitle_visible]',
  'event[enabled]', 'event[textLeft]', 'event[symbol]', 'event[textRight]',
  'print[from_result]', 'print[from_gallery]', 'print[auto]', 'print[only_when_connected]',
  'collage[enabled]', 'textoncollage[line1]', 'textoncollage[line2]', 'textoncollage[line3]',
  'picture[take_frame]', 'picture[frame]',
];

/* ---------- Box-Token (nur der SHA-256 liegt auf dem Server) ---------- */
const TOKEN_FILE = path.join(DATA_DIR, 'box-token.sha256');
const sha256 = (s: string) => crypto.createHash('sha256').update(s).digest();
export function newBoxToken(): string {
  const token = crypto.randomBytes(32).toString('base64url');
  fs.writeFileSync(TOKEN_FILE, sha256(token).toString('hex') + '\n', { mode: 0o600 });
  return token;
}
export function boxTokenOk(header: string | undefined): boolean {
  const m = /^Bearer ([A-Za-z0-9_-]{32,128})$/.exec(header ?? '');
  let want: Buffer;
  try { want = Buffer.from(fs.readFileSync(TOKEN_FILE, 'utf8').trim(), 'hex'); } catch { return false; }
  if (want.length !== 32) return false;
  const got = sha256(m ? m[1] : 'x');
  return crypto.timingSafeEqual(got, want) && !!m;
}

/* ---------- Box-Zustand ---------- */
export interface BoxState {
  last_seen: string | null; agent_version?: string; photobooth_version?: string;
  config_hash?: string; schema_hash?: string; status?: any;
}
export interface ExportData {
  received: string; photobooth_version: string; config_hash: string; schema_hash: string;
  sections: Section[]; values: Record<string, unknown>;
}
export interface Setting {
  key: string; name: string; type: string; label: string; help?: string; view?: string; secret?: boolean;
  placeholder?: string; options?: { value: string; label: string }[]; range_min?: number; range_max?: number; range_step?: number; unit?: string;
  readonly?: boolean;
}
export interface Section { key: string; label: string; view?: string; settings: Setting[] }

let box: BoxState = readJson<BoxState>('box.json', { last_seen: null });
let exp: ExportData | null = readJson<ExportData | null>('export.json', null);
let settingIndex = new Map<string, Setting>();
const reindex = () => { settingIndex = new Map((exp?.sections ?? []).flatMap((s) => s.settings.map((x) => [x.name, x] as [string, Setting]))); };
reindex();

export const getBox = () => box;
export const getExport = () => exp;
export const isOnline = () => !!box.last_seen && Date.now() - Date.parse(box.last_seen) < ONLINE_MS;

export function recordPoll(b: any): { need_export: boolean } {
  box = {
    last_seen: new Date().toISOString(),
    agent_version: clip(b?.agent_version, 20), photobooth_version: clip(b?.photobooth_version, 20),
    config_hash: clip(b?.config_hash, 64), schema_hash: clip(b?.schema_hash, 64),
    status: sanitizeStatus(b?.status),
  };
  writeJsonAtomic('box.json', box);
  return { need_export: !exp || exp.config_hash !== box.config_hash || exp.schema_hash !== box.schema_hash };
}

export function recordExport(b: any): string | null {
  if (!Array.isArray(b?.sections) || typeof b?.values !== 'object' || b.values === null) return 'sections/values fehlen';
  const sections: Section[] = b.sections.slice(0, 100).map((s: any) => ({
    key: clip(s?.key, 64), label: clip(s?.label, 200), view: clip(s?.view, 16),
    settings: (Array.isArray(s?.settings) ? s.settings : []).slice(0, 400).map((x: any) => ({
      key: clip(x?.key, 64), name: clip(x?.name, 128), type: clip(x?.type, 24), label: clip(x?.label, 300),
      help: clip(x?.help, 2000), view: clip(x?.view, 16), secret: x?.secret === true || SECRET_RE.test(String(x?.name ?? '')),
      readonly: x?.readonly === true || READONLY_RE.test(String(x?.name ?? '')),
      placeholder: x?.placeholder === undefined ? undefined : clip(x.placeholder, 500),
      options: Array.isArray(x?.options) ? x.options.slice(0, 600).map((o: any) => ({ value: clip(o?.value, 200), label: clip(o?.label, 200) })) : undefined,
      range_min: num(x?.range_min), range_max: num(x?.range_max), range_step: num(x?.range_step), unit: x?.unit === undefined ? undefined : clip(x.unit, 32),
    })).filter((x: Setting) => /^[A-Za-z0-9_]+(\[[A-Za-z0-9_]+\])*$/.test(x.name)),
  }));
  const values: Record<string, unknown> = {};
  for (const s of sections) for (const x of s.settings) {
    const v = (b.values as Record<string, unknown>)[x.name];
    values[x.name] = x.secret ? { secret: true, set: !!(v && typeof v === 'object' ? (v as any).set : v) } : v;
  }
  exp = { received: new Date().toISOString(), photobooth_version: clip(b.photobooth_version, 20), config_hash: clip(b.config_hash, 64),
          schema_hash: clip(b.schema_hash, 64), sections, values };
  writeJsonAtomic('export.json', exp);
  reindex();
  return null;
}

/* ---------- Aufträge ---------- */
export type JobState = 'pending' | 'waiting' | 'running' | 'done' | 'failed' | 'cancelled';
export const ACTIVE: JobState[] = ['pending', 'waiting', 'running'];
export interface Job {
  id: string; type: 'config' | 'new-event'; created: string; by: string; updated: string; state: JobState;
  apply_now: boolean; payload: any; summary: string; message: string; log: string[]; result?: any; attempts: number;
  base_config_hash?: string;
}
let jobs: Job[] = readJson<Job[]>('jobs.json', []);
const saveJobs = () => { jobs = jobs.slice(-300); writeJsonAtomic('jobs.json', jobs); };
export const listJobs = (n = 60) => jobs.slice(-n).reverse().map(publicJob);
export const activeJobs = () => jobs.filter((j) => ACTIVE.includes(j.state));

/** Passwörter nie zurück an den Browser. */
function publicJob(j: Job): Job {
  return { ...j, payload: redactPayload(j.payload) };
}
function redactPayload(p: any): any {
  if (!p || typeof p !== 'object') return p;
  const out = { ...p };
  if (out.changes && typeof out.changes === 'object') {
    out.changes = Object.fromEntries(Object.entries(out.changes).map(([k, v]) => [k, SECRET_RE.test(k) ? '••••' : v]));
  }
  return out;
}

export interface Validated { changes: Record<string, unknown>; errors: string[] }
/** Prüft Änderungen gegen die Einstellungsbeschreibung der Box. */
export function validateChanges(input: unknown): Validated {
  const errors: string[] = [];
  const changes: Record<string, unknown> = {};
  if (!input || typeof input !== 'object' || Array.isArray(input)) return { changes, errors: ['changes fehlt'] };
  if (!exp) return { changes, errors: ['Die Box hat ihre Einstellungen noch nicht gemeldet'] };
  for (const [name, raw] of Object.entries(input as Record<string, unknown>)) {
    const s = settingIndex.get(name);
    if (!s) { errors.push(`Unbekannte Einstellung: ${name}`); continue; }
    if (s.readonly) { errors.push(`${s.label}: nur im Adminpanel der Box änderbar`); continue; }
    if (s.secret && (raw === '' || raw === null || raw === undefined)) continue;
    let v: unknown = raw;
    if (s.type === 'checkbox') v = raw === true || raw === 'true';
    else if (s.type === 'multi-select') {
      if (!Array.isArray(raw)) { errors.push(`${s.label}: Liste erwartet`); continue; }
      v = raw.map(String);
    } else if (s.type === 'number' || s.type === 'range') {
      const n = Number(raw);
      if (raw === '' || !Number.isFinite(n)) { errors.push(`${s.label}: Zahl erwartet`); continue; }
      if (s.range_min !== undefined && n < s.range_min) { errors.push(`${s.label}: mindestens ${s.range_min}`); continue; }
      if (s.range_max !== undefined && n > s.range_max) { errors.push(`${s.label}: höchstens ${s.range_max}`); continue; }
      v = n;
    } else {
      if (typeof raw !== 'string' && typeof raw !== 'number') { errors.push(`${s.label}: Text erwartet`); continue; }
      v = String(raw);
      if ((v as string).length > 4000 || /[\u0000]/.test(v as string)) { errors.push(`${s.label}: ungültiger Text`); continue; }
    }
    if (s.type === 'select' && s.options && !s.options.some((o) => o.value === String(v))) { errors.push(`${s.label}: ungültige Auswahl`); continue; }
    if (s.type === 'multi-select' && s.options && (v as string[]).some((x) => !s.options!.some((o) => o.value === x))) { errors.push(`${s.label}: ungültige Auswahl`); continue; }
    if (name === 'ftp[folder]' && !FOLDER_RE.test(String(v))) { errors.push('Ordner: nur Buchstaben, Ziffern, . _ - (z. B. bilder202612)'); continue; }
    changes[name] = v;
  }
  return { changes, errors };
}

const labelOf = (name: string) => settingIndex.get(name)?.label || name;

export function createConfigJob(by: string, changes: Record<string, unknown>, applyNow: boolean): Job {
  const deriveQr = ('ftp[title]' in changes || 'ftp[folder]' in changes) && !('qr[url]' in changes);
  const names = Object.keys(changes);
  const job = newJob(by, 'config', applyNow, { changes, derive_qr: deriveQr },
    `${names.length} Einstellung${names.length === 1 ? '' : 'en'}: ${names.slice(0, 4).map(labelOf).join(', ')}${names.length > 4 ? ' …' : ''}`);
  return job;
}

export function createEventJob(by: string, title: string, folder: string, extra: Record<string, unknown>, applyNow: boolean): Job | string {
  if (!title.trim() || title.length > 200) return 'Name der Feier fehlt';
  if (!FOLDER_RE.test(folder)) return 'Ordner: nur Buchstaben, Ziffern, . _ - (z. B. bilder202612)';
  if (activeJobs().some((j) => j.type === 'new-event')) return 'Es läuft schon „Neue Feier starten"';
  delete extra['ftp[title]']; delete extra['ftp[folder]'];
  return newJob(by, 'new-event', applyNow, { title: title.trim(), folder, changes: extra }, `Neue Feier „${title.trim()}“ (${folder})`);
}

function newJob(by: string, type: Job['type'], applyNow: boolean, payload: any, summary: string): Job {
  const now = new Date().toISOString();
  const job: Job = { id: crypto.randomUUID(), type, created: now, updated: now, by, state: 'pending', apply_now: applyNow,
    payload, summary, message: 'Wartet auf die Box', log: [], attempts: 0, base_config_hash: box.config_hash };
  jobs.push(job);
  saveJobs();
  return publicJob(job);
}

export function cancelJob(id: string, by: string): string | null {
  const j = jobs.find((x) => x.id === id);
  if (!j) return 'Auftrag nicht gefunden';
  if (j.state === 'running') return 'Läuft gerade auf der Box — kann nicht mehr abgebrochen werden';
  if (!ACTIVE.includes(j.state)) return 'Auftrag ist schon abgeschlossen';
  finish(j, 'cancelled', `Abgebrochen von ${by}`);
  saveJobs();
  return null;
}

function finish(j: Job, state: JobState, message: string) {
  j.state = state; j.message = message; j.updated = new Date().toISOString();
  // Passwörter nach Abschluss nicht weiter aufbewahren
  j.payload = redactPayload(j.payload);
}

/** Aufträge, die die Box abarbeiten soll (älteste zuerst). Enthält Passwörter im Klartext — nur an die Box. */
export const jobsForBox = () => activeJobs().map((j) => ({ id: j.id, type: j.type, state: j.state, apply_now: j.apply_now, attempts: j.attempts, payload: j.payload }));

const NEXT: Record<JobState, JobState[]> = {
  pending: ['waiting', 'running', 'done', 'failed'], waiting: ['waiting', 'running', 'done', 'failed'],
  running: ['running', 'waiting', 'done', 'failed'], done: [], failed: [], cancelled: [],
};
export function updateJobFromBox(id: string, b: any): { ok: boolean; cancelled?: boolean; error?: string; failed?: { summary: string; message: string } } {
  const j = jobs.find((x) => x.id === id);
  if (!j) return { ok: false, error: 'unbekannt' };
  if (j.state === 'cancelled') return { ok: true, cancelled: true };
  const state = String(b?.state ?? '') as JobState;
  if (!NEXT[j.state]?.includes(state)) return { ok: false, error: `Übergang ${j.state} → ${state} nicht erlaubt` };
  if (state === 'running' && (j.state !== 'running' || b?.attempt === true)) j.attempts += 1;
  const message = clip(b?.message, 1000);
  if (Array.isArray(b?.log)) j.log = j.log.concat(b.log.slice(0, 100).map((l: unknown) => clip(l, 1000))).slice(-200);
  if (b?.result !== undefined) j.result = sanitize(b.result, 3);
  if (state === 'done' || state === 'failed') finish(j, state, message);
  else { j.state = state; j.message = message; j.updated = new Date().toISOString(); }
  saveJobs();
  return state === 'failed' ? { ok: true, failed: { summary: j.summary, message } } : { ok: true };
}

/* ---------- Hilfen ---------- */
function clip(v: unknown, n: number): string {
  return String(v ?? '').replace(/[\u0000-\u0008\u000b\u000c\u000e-\u001f]/g, '').slice(0, n);
}
function num(v: unknown): number | undefined {
  const n = Number(v);
  return v === undefined || v === null || v === '' || !Number.isFinite(n) ? undefined : n;
}
function sanitize(v: unknown, depth: number): unknown {
  if (v === null || typeof v === 'boolean' || typeof v === 'number') return v;
  if (typeof v === 'string') return clip(v, 2000);
  if (depth <= 0) return null;
  if (Array.isArray(v)) return v.slice(0, 100).map((x) => sanitize(x, depth - 1));
  if (typeof v === 'object') return Object.fromEntries(Object.entries(v as object).slice(0, 60).map(([k, x]) => [clip(k, 64), sanitize(x, depth - 1)]));
  return null;
}
function sanitizeStatus(s: unknown): unknown { return sanitize(s, 4); }
