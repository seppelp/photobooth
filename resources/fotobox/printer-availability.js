/*
 * Fotobox: Druck-Knöpfe nur anbieten, wenn der Drucker angeschlossen ist (print.only_when_connected).
 * Eigenständiges Skript ohne Build-Schritt. Fragt alle 3 s api/printerStatus.php.
 * - Ergebnisseite (.printbtn) und Galerie (.pswp__button--print) werden aus-/eingeblendet,
 *   automatisches Drucken wird solange ausgesetzt.
 * - Ausblenden erst nach 10 s ohne Drucker (kurzes USB-Neuanmelden flackert nicht),
 *   beim Laden der Seite und beim Wiedereinstecken sofort.
 * - Fehlt die Verbindung zum Webserver, bleibt der letzte Zustand.
 */
(function () {
    'use strict';
    if (typeof config === 'undefined' || typeof environment === 'undefined' || !config.print) {
        return;
    }
    if (!config.print.only_when_connected) {
        return;
    }
    if (!config.print.from_result && !config.print.from_gallery && !config.print.auto) {
        return;
    }

    const url = environment.publicFolders.api + '/printerStatus.php';
    const autoConfigured = config.print.auto;
    const hideAfterMs = 10000;
    let offlineSince = null;
    let first = true;

    const style = document.createElement('style');
    style.textContent =
        'body.fotobox-printer-offline .printbtn,' +
        'body.fotobox-printer-offline .pswp__button--print { display: none !important; }';
    document.head.appendChild(style);

    function apply(available) {
        document.body.classList.toggle('fotobox-printer-offline', !available);
        config.print.auto = autoConfigured && available;
    }

    async function poll() {
        try {
            const response = await fetch(url, { cache: 'no-store' });
            const status = await response.json();
            if (status.available) {
                offlineSince = null;
                apply(true);
            } else {
                offlineSince = offlineSince || Date.now();
                if (first || Date.now() - offlineSince >= hideAfterMs) {
                    apply(false);
                }
            }
            first = false;
        } catch (error) {
            // Webserver gerade nicht erreichbar: Zustand beibehalten.
        }
        setTimeout(poll, 3000);
    }

    poll();
})();
