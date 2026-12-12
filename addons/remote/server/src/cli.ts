// Verwaltung auf der Kommandozeile (im Container: docker exec -it photobooth-remote node src/cli.ts …)
//   user add <name>      Benutzer anlegen / Passwort neu setzen (Passwort wird verdeckt abgefragt, nie als Argument)
//   user remove <name> | user list
//   box-token            neues Token für die Fotobox erzeugen (ersetzt das alte; wird nur EINMAL angezeigt)
import readline from 'node:readline';
import { setUser, deleteUser, userListFull, NAME_RE, MIN_PW } from './auth.ts';
import { newBoxToken } from './box.ts';

function ask(q: string): Promise<string> {
  return new Promise((resolve) => {
    if (!process.stdin.isTTY) {
      const rl = readline.createInterface({ input: process.stdin });
      rl.once('line', (l) => { rl.close(); resolve(l); });
      return;
    }
    process.stdout.write(q);
    const rl = readline.createInterface({ input: process.stdin, terminal: true });
    (rl as any)._writeToOutput = () => {};
    rl.question('', (a) => { rl.close(); process.stdout.write('\n'); resolve(a); });
  });
}

const [area, cmd, name] = process.argv.slice(2);
if (area === 'user' && cmd === 'list') {
  console.log(userListFull().map((u) => u.name + (u.mustChange ? ' [Passwortwechsel offen]' : '')).join('\n') || '(keine Benutzer)');
} else if (area === 'user' && cmd === 'remove' && name) {
  console.log(deleteUser(name) ? `Benutzer ${name} entfernt` : 'Benutzer nicht gefunden');
} else if (area === 'user' && cmd === 'add' && NAME_RE.test(name ?? '')) {
  const pw = await ask(`Passwort für ${name}: `);
  if (pw.length < MIN_PW) { console.error(`Passwort zu kurz (mindestens ${MIN_PW} Zeichen).`); process.exit(1); }
  const again = process.stdin.isTTY ? await ask('Wiederholen: ') : pw;
  if (again !== pw) { console.error('Passwörter stimmen nicht überein.'); process.exit(1); }
  setUser(name, pw, { admin: true });
  console.log(`Benutzer ${name} gespeichert`);
} else if (area === 'box-token') {
  const t = newBoxToken();
  console.log('Neues Box-Token (nur jetzt sichtbar, das alte gilt nicht mehr):\n' + t);
} else {
  console.error('Aufruf: cli.ts user add <name> | user remove <name> | user list | box-token');
  process.exit(1);
}
