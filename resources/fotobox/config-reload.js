/*
 * Fotobox: Seite neu laden, wenn sich die Photobooth-Konfiguration geändert hat (Adminpanel, Fernsteuerung,
 * „Neue Feier“) oder eine neue Version installiert wurde – sonst behält der Kiosk-Browser den alten Stand.
 * Neu geladen wird nur, wenn die Box ruht: Startseite aktiv, keine Aufnahme, Galerie geschlossen.
 * Eigenständiges Skript ohne Build-Schritt. Fragt alle 10 s api/configVersion.php.
 */
(function () {
    'use strict';
    if (typeof environment === 'undefined') {
        return;
    }
    const url = environment.publicFolders.api + '/configVersion.php';
    let known = null;
    let changed = false;

    function idle() {
        const start = document.querySelector('.stage[data-stage="start"]');
        if (start && !start.classList.contains('stage--active')) {
            return false; // Countdown, Ergebnis oder Ladeanzeige
        }
        // eslint-disable-next-line no-undef
        if (typeof photoBooth !== 'undefined' && photoBooth.takingPic) {
            return false;
        }
        return !document.querySelector('.pswp--open'); // Galerie offen
    }

    async function poll() {
        try {
            const response = await fetch(url, { cache: 'no-store' });
            const version = (await response.json()).version;
            if (known === null) {
                known = version;
            } else if (version !== known) {
                changed = true;
            }
        } catch (error) {
            // Webserver gerade nicht erreichbar: später erneut
        }
        if (changed && idle()) {
            location.reload();
            return;
        }
        setTimeout(poll, changed ? 2000 : 10000);
    }

    setTimeout(poll, 2000);
})();
