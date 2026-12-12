document.getElementById('f').addEventListener('submit', async (e) => {
  e.preventDefault();
  const b = document.getElementById('b'), err = document.getElementById('err');
  b.disabled = true; err.textContent = '';
  try {
    const r = await fetch('/api/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json', 'X-PBR': '1' },
      body: JSON.stringify({ user: document.getElementById('u').value, password: document.getElementById('p').value }),
    });
    if (r.ok) { location.href = '/'; return; }
    err.textContent = (await r.json().catch(() => ({}))).error || 'Anmeldung fehlgeschlagen';
  } catch (x) { err.textContent = 'Server nicht erreichbar'; }
  b.disabled = false;
});
