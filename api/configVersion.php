<?php

// Fotobox: Stand der Photobooth-Konfiguration (Änderungszeit + Größe von config/my.config.inc.php).
// Die Oberfläche (resources/fotobox/config-reload.js) lädt neu, sobald sich das ändert und die Box ruht.
// Bewusst ohne lib/boot.php: keine Sitzung, nichts zu schreiben, gibt keine Inhalte preis.

header('Content-Type: application/json');
header('Cache-Control: no-store');

$file = dirname(__DIR__) . '/config/my.config.inc.php';
clearstatcache(true, $file);
$version = is_file($file) ? filemtime($file) . '-' . filesize($file) : 'none';

echo json_encode(['version' => $version]);
