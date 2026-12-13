<?php

// Fotobox: Stand der Photobooth-Konfiguration (Änderungszeit + Größe von config/my.config.inc.php) und des Builds.
// Die Oberfläche (resources/fotobox/config-reload.js) lädt neu, sobald sich das ändert und die Box ruht.
// Bewusst ohne lib/boot.php: keine Sitzung, nichts zu schreiben, gibt keine Inhalte preis.

header('Content-Type: application/json');
header('Cache-Control: no-store');

$file = dirname(__DIR__) . '/config/my.config.inc.php';
// resources/revisions.json entsteht bei jedem Build neu (gulp): so lädt die Oberfläche auch nach einem
// Photobooth-Update (update-photobooth.sh switch) den neuen Code statt mit dem alten weiterzulaufen.
$build = dirname(__DIR__) . '/resources/revisions.json';
clearstatcache(true, $file);
clearstatcache(true, $build);
$version = (is_file($file) ? filemtime($file) . '-' . filesize($file) : 'none')
    . '/' . (is_file($build) ? filemtime($build) : 'none');

echo json_encode(['version' => $version]);
