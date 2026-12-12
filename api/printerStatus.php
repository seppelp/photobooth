<?php

/** @var array $config */

// Fotobox: Ist der Drucker angeschlossen? Für die Druck-Knöpfe (resources/fotobox/printer-availability.js)
// und die Fernsteuerung. Gibt keine Geräteadresse/Seriennummer aus.

require_once '../lib/boot.php';

use Photobooth\Utility\PrinterUtility;

header('Content-Type: application/json');
header('Cache-Control: no-store');

$status = PrinterUtility::status((string) ($config['commands']['print'] ?? ''));
$onlyWhenConnected = (bool) ($config['print']['only_when_connected'] ?? true);

echo json_encode([
    'printer' => $status['printer'],
    'connected' => $status['connected'],
    'only_when_connected' => $onlyWhenConnected,
    'available' => !$onlyWhenConnected || $status['connected'] !== false,
]);
