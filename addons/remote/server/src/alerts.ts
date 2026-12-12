// Meldungen bei Problemen der Fotobox an einen Webhook (z. B. Home Assistant → Handy).
// Ein Problem wird erst gemeldet, wenn es eine Weile anhält – genau einmal, mit Entwarnung, wenn es vorbei ist.
//   NOTIFY_URL          Webhook (POST JSON {title, message, key, state: "problem"|"ok"}); leer = keine Meldungen
//   NOTIFY_OFFLINE_MIN  Box offline melden nach so vielen Minuten (Standard 0 = aus; zwischen Feiern ist sie aus)
import { readJson, writeJsonAtomic } from './auth.ts';

export interface Rule { key: string; title: string; message: string; delayMs: number }
interface Active { since: number; notified: boolean; title: string }

const URL_ = process.env.NOTIFY_URL ?? '';
const OFFLINE_MIN = Number(process.env.NOTIFY_OFFLINE_MIN ?? 0);
const MIN = 60_000;
let active: Record<string, Active> = readJson<Record<string, Active>>('alerts.json', {});

export type Sender = (body: { title: string; message: string; key: string; state: 'problem' | 'ok' }) => Promise<void>;
export const webhookSender: Sender = async (body) => {
  if (!URL_) return;
  try {
    const r = await fetch(URL_, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body), signal: AbortSignal.timeout(10_000) });
    if (!r.ok) console.error(`Meldung ${body.key}: Webhook antwortet ${r.status}`);
  } catch (e) {
    console.error(`Meldung ${body.key} nicht zustellbar:`, (e as Error).message);
  }
};
let send: Sender = webhookSender;
export const setSender = (s: Sender) => { send = s; };
export const alertsEnabled = () => !!URL_ || send !== webhookSender;

/** Welche Probleme liegen gerade vor? */
export function currentProblems(box: any, online: boolean, now = Date.now()): Rule[] {
  const out: Rule[] = [];
  const st = box?.status ?? {};
  const lastSeen = box?.last_seen ? Date.parse(box.last_seen) : 0;
  if (!online) {
    if (OFFLINE_MIN > 0 && lastSeen && now - lastSeen < 24 * 60 * MIN) {
      out.push({ key: 'offline', title: 'Fotobox offline', message: 'Die Fotobox meldet sich nicht mehr (Strom, Mobilfunk oder VPN prüfen).', delayMs: Math.max(0, OFFLINE_MIN * MIN - 2 * MIN) });
    }
    return out; // ohne frische Meldung der Box nichts weiter bewerten
  }
  const up = st.upload ?? {};
  if (up.ok === false) out.push({ key: 'upload_broken', title: 'Upload gestört', message: `Upload-Warteschlange nicht lesbar: ${up.error ?? ''}`.trim(), delayMs: 5 * MIN });
  else if (up.retrying > 0) out.push({ key: 'upload_retry', title: 'Fotos werden nicht hochgeladen', message: `${up.pending} Foto(s) warten, Fehler: ${up.last_error || 'unbekannt'}`, delayMs: 10 * MIN });
  if (st.camera === false) out.push({ key: 'camera', title: 'Kamera fehlt', message: 'Die Kamera ist nicht am USB angemeldet (Kabel, Akku, Kamera eingeschaltet?).', delayMs: 3 * MIN });
  if (/disabled|deaktiviert/i.test(String(st.printer ?? '')) && st.print_jobs > 0) {
    out.push({ key: 'printer_paused', title: 'Drucker steht', message: `${st.print_jobs} Druckauftrag/-aufträge warten. Papier und Farbband prüfen.`, delayMs: 3 * MIN });
  }
  if (typeof st.disk_free === 'number' && st.disk_free < 5e9) out.push({ key: 'disk', title: 'Speicher fast voll', message: `Nur noch ${(st.disk_free / 1e9).toFixed(1)} GB frei auf der Fotobox.`, delayMs: 0 });
  return out;
}

/** Zustand fortschreiben und fällige Meldungen verschicken. */
export async function evaluate(box: any, online: boolean, now = Date.now()): Promise<void> {
  const problems = currentProblems(box, online, now);
  const seen = new Set(problems.map((p) => p.key));
  let changed = false;
  for (const p of problems) {
    const a = active[p.key] ?? (active[p.key] = { since: now, notified: false, title: p.title });
    if (!active[p.key].notified && now - a.since >= p.delayMs) {
      a.notified = true; changed = true;
      await send({ title: `Fotobox: ${p.title}`, message: p.message, key: p.key, state: 'problem' });
    } else if (a.since === now) changed = true;
  }
  for (const [key, a] of Object.entries(active)) {
    // Ohne frische Box-Meldung bleiben Geräte-Probleme offen (keine Entwarnung, nur weil die Box schweigt)
    if (seen.has(key) || (!online && key !== 'offline')) continue;
    if (a.notified) await send({ title: `Fotobox: wieder in Ordnung – ${a.title}`, message: 'Problem behoben.', key, state: 'ok' });
    delete active[key]; changed = true;
  }
  if (changed) writeJsonAtomic('alerts.json', active);
}

/** Fehlgeschlagener Auftrag: sofort melden. */
export async function jobFailed(summary: string, message: string): Promise<void> {
  await send({ title: 'Fotobox: Auftrag fehlgeschlagen', message: `${summary}: ${message}`.slice(0, 500), key: 'job_failed', state: 'problem' });
}

export const activeAlerts = () => Object.entries(active).filter(([, a]) => a.notified).map(([key, a]) => ({ key, title: a.title, since: new Date(a.since).toISOString() }));
export const resetAlerts = () => { active = {}; };
