// Benutzer, Sitzungen und Login-Bremse (übernommen aus sf-map). Zustand liegt in DATA_DIR.
import fs from 'node:fs';
import path from 'node:path';
import crypto from 'node:crypto';
import { fileURLToPath } from 'node:url';

export const DATA_DIR = path.resolve(process.env.DATA_DIR ?? path.join(path.dirname(fileURLToPath(import.meta.url)), '..', 'data'));
fs.mkdirSync(DATA_DIR, { recursive: true });

export function readJson<T>(name: string, fallback: T): T {
  try { return JSON.parse(fs.readFileSync(path.join(DATA_DIR, name), 'utf8')) as T; } catch { return fallback; }
}
export function writeJsonAtomic(name: string, value: unknown): void {
  const f = path.join(DATA_DIR, name), tmp = `${f}.${process.pid}.tmp`;
  fs.writeFileSync(tmp, JSON.stringify(value), { mode: 0o600 });
  fs.renameSync(tmp, f);
}

/* ---------- Benutzer (scrypt) ---------- */
export interface UserRec { hash: string; admin: boolean; mustChange: boolean; created: string; createdBy: string }
export interface UserInfo { name: string; admin: boolean; mustChange: boolean }
export const NAME_RE = /^[A-Za-z0-9._-]{2,32}$/;
export const MIN_PW = 10;

export const hashPassword = (pw: string): string => {
  const salt = crypto.randomBytes(16);
  return `scrypt$${salt.toString('base64')}$${crypto.scryptSync(pw, salt, 64).toString('base64')}`;
};
const DUMMY = `scrypt$${Buffer.alloc(16).toString('base64')}$${Buffer.alloc(64).toString('base64')}`;

function loadUsers(): Record<string, UserRec> {
  const raw = readJson<Record<string, UserRec | string>>('users.json', {});
  const out: Record<string, UserRec> = {};
  for (const [k, v] of Object.entries(raw)) // ältere Dateien kennen nur den Hash
    out[k] = typeof v === 'string' ? { hash: v, admin: false, mustChange: false, created: '', createdBy: '' } : v;
  return out;
}
const saveUsers = (u: Record<string, UserRec>) => writeJsonAtomic('users.json', u);
const has = (u: Record<string, UserRec>, name: string) => Object.prototype.hasOwnProperty.call(u, name);
const taken = (u: Record<string, UserRec>, name: string) => Object.keys(u).some((k) => k.toLowerCase() === name.toLowerCase());

export function verifyPassword(user: string, pw: string): boolean {
  const users = loadUsers();
  const rec = has(users, user) ? users[user] : null;
  // Konstante Arbeit auch bei unbekanntem Benutzer (kein Timing-Orakel)
  const [, saltB64, hashB64] = (rec?.hash ?? DUMMY).split('$');
  const calc = crypto.scryptSync(pw, Buffer.from(saltB64, 'base64'), 64);
  const ok = crypto.timingSafeEqual(calc, Buffer.from(hashB64, 'base64'));
  return rec !== null && ok;
}
export function getUser(name: string): UserInfo | null {
  const u = loadUsers();
  return has(u, name) ? { name, admin: !!u[name].admin, mustChange: !!u[name].mustChange } : null;
}
export const userList = (): string[] => Object.keys(loadUsers());
export const userListFull = () =>
  Object.entries(loadUsers())
    .map(([name, r]) => ({ name, admin: !!r.admin, mustChange: !!r.mustChange, created: r.created, createdBy: r.createdBy }))
    .sort((a, b) => a.name.localeCompare(b.name, 'de'));
export const newTempPassword = (): string => crypto.randomBytes(12).toString('base64url');

/** Legt an oder überschreibt (CLI). */
export function setUser(name: string, pw: string, opts: { admin?: boolean; mustChange?: boolean; createdBy?: string } = {}): void {
  const u = loadUsers();
  const old = has(u, name) ? u[name] : null;
  u[name] = {
    hash: hashPassword(pw),
    admin: opts.admin ?? old?.admin ?? false,
    mustChange: opts.mustChange ?? false,
    created: old?.created || new Date().toISOString(),
    createdBy: old?.createdBy || opts.createdBy || 'cli',
  };
  saveUsers(u);
}
/** Admin legt Benutzer an: zufälliges Start-Passwort, muss beim ersten Login geändert werden. */
export function createUserTemp(name: string, by: string): { password: string } | string {
  if (!NAME_RE.test(name)) return 'Name: 2–32 Zeichen aus Buchstaben, Ziffern, . _ -';
  const u = loadUsers();
  if (taken(u, name)) return 'Benutzer existiert bereits';
  const password = newTempPassword();
  u[name] = { hash: hashPassword(password), admin: false, mustChange: true, created: new Date().toISOString(), createdBy: by };
  saveUsers(u);
  return { password };
}
export function resetPassword(name: string): { password: string } | string {
  const u = loadUsers();
  if (!has(u, name)) return 'Benutzer nicht gefunden';
  const password = newTempPassword();
  u[name].hash = hashPassword(password);
  u[name].mustChange = true;
  saveUsers(u);
  endUserSessions(name);
  return { password };
}
export function changePassword(name: string, next: string): string | null {
  if (next.length < MIN_PW) return `Passwort zu kurz (mindestens ${MIN_PW} Zeichen)`;
  if (next.length > 256) return 'Passwort zu lang';
  const u = loadUsers();
  if (!has(u, name)) return 'Benutzer nicht gefunden';
  u[name].hash = hashPassword(next);
  u[name].mustChange = false;
  saveUsers(u);
  endUserSessions(name);
  return null;
}
export function deleteUser(name: string): boolean {
  const u = loadUsers();
  if (!has(u, name)) return false;
  saveUsers(Object.fromEntries(Object.entries(u).filter(([k]) => k !== name)));
  endUserSessions(name);
  return true;
}

/* ---------- Sitzungen (nur Hash des Tokens wird gespeichert) ---------- */
const SESSION_MS = 30 * 24 * 3600 * 1000;
type Sessions = Record<string, { user: string; exp: number }>;
let sessions = readJson<Sessions>('sessions.json', {});
const sha = (t: string) => crypto.createHash('sha256').update(t).digest('hex');
const persistSessions = () => writeJsonAtomic('sessions.json', sessions);
export function createSession(user: string): { token: string; maxAge: number } {
  const token = crypto.randomBytes(32).toString('base64url');
  const now = Date.now();
  sessions = Object.fromEntries(Object.entries(sessions).filter(([, v]) => v.exp > now));
  sessions[sha(token)] = { user, exp: now + SESSION_MS };
  persistSessions();
  return { token, maxAge: SESSION_MS / 1000 };
}
export function sessionInfo(token: string | undefined): UserInfo | null {
  if (!token) return null;
  const s = sessions[sha(token)];
  if (!s || s.exp < Date.now()) return null;
  return getUser(s.user);
}
export function endSession(token: string | undefined): void {
  if (!token) return;
  sessions = Object.fromEntries(Object.entries(sessions).filter(([k]) => k !== sha(token)));
  persistSessions();
}
export function endUserSessions(user: string): void {
  sessions = Object.fromEntries(Object.entries(sessions).filter(([, v]) => v.user !== user));
  persistSessions();
}

/* ---------- Login-Bremse (pro IP) ---------- */
const fails = new Map<string, { n: number; until: number }>();
export function loginBlocked(ip: string): number {
  const f = fails.get(ip);
  return f && f.until > Date.now() ? Math.ceil((f.until - Date.now()) / 1000) : 0;
}
export function loginFailed(ip: string): void {
  const f = fails.get(ip) ?? { n: 0, until: 0 };
  f.n++;
  if (f.n >= 5) f.until = Date.now() + Math.min(900, 30 * 2 ** (f.n - 5)) * 1000;
  fails.set(ip, f);
}
export const loginOk = (ip: string): void => { fails.delete(ip); };
