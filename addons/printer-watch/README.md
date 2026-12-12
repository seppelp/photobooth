# Druckerwächter (photobooth-printer-watch)

Fotodrucker wie der Canon SELPHY halten die CUPS-Warteschlange an, wenn Papier oder Farbband leer sind oder sie sich im
Standby vom USB abmelden. Danach druckt nichts mehr, bis jemand die Warteschlange von Hand freigibt – auf einer Feier
merkt das niemand.

`printer-watch.sh` gibt die Warteschlange **beim nächsten Druckauftrag** wieder frei: Wer auslöst, will ein Bild.

- Eingeschaltet über Photobooth → Drucken → *Angehaltene Druckerwarteschlange automatisch fortsetzen*
  (`print.auto_resume`, Standard an). Wirkt ohne Neustart.
- Drucker: aus dem Photobooth-Druckbefehl (`lp -d NAME …` / `lpr -P NAME …`), sonst der CUPS-Standarddrucker.
- Ältere wartende Aufträge werden verworfen, damit nach dem Papierwechsel nicht alles auf einmal kommt.
  Das Foto, bei dem das Papier ausging, muss neu ausgelöst werden.
- Ein laufender Druck (~50 s beim SELPHY) wird nie unterbrochen.
- Kein fester Takt am Drucker: abgefragt wird nur CUPS, alle 2 s. So fährt der Drucker nicht an, während die
  Kassette zum Nachlegen herausgezogen ist.

Läuft als `www-data` mit Zusatzgruppe `lpadmin` (darf Warteschlangen freigeben). Log: `journalctl -u photobooth-printer-watch`.
Ersetzt den früheren Benutzerdienst `selphy-wach`.

Wenn trotzdem nichts kommt: `cupsenable <Drucker>` von Hand, sonst den Drucker aus- und einschalten (der CP1300 meldet
sich im Standby vom USB ab; ein Auftrag schlägt dann mit „Unable to attach to printer“ fehl).
