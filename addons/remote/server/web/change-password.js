const $ = (id) => document.getElementById(id);
const H = { 'Content-Type': 'application/json', 'X-PBR': '1' };
let forced = false;
fetch('/api/me', { cache: 'no-store' }).then((r) => (r.status === 401 ? (location.href = '/login.html') : r.json())).then((m) => {
  if (!m) return;
  forced = !!m.mustChange;
  if (forced) { $('hint').textContent = 'Dein Startpasswort muss jetzt geändert werden (mindestens 10 Zeichen).'; $('back').hidden = true; }
});
$('out').onclick = async (e) => { e.preventDefault(); await fetch('/api/logout', { method: 'POST', headers: H }); location.href = '/login.html'; };
$('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const err = $('err'); err.textContent = '';
  if ($('n').value !== $('n2').value) { err.textContent = 'Die beiden neuen Passwörter stimmen nicht überein'; return; }
  $('b').disabled = true;
  try {
    const r = await fetch('/api/change-password', { method: 'POST', headers: H, body: JSON.stringify({ current: $('c').value, next: $('n').value }) });
    if (r.ok) { location.href = '/'; return; }
    err.textContent = (await r.json().catch(() => ({}))).error || 'Speichern fehlgeschlagen';
  } catch (x) { err.textContent = 'Server nicht erreichbar'; }
  $('b').disabled = false;
});
