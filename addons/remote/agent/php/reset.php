<?php
// Photobooth-Fernsteuerung: Photobooth-eigener Reset (api/admin.php, type=reset) für Restbilder, Bilddatenbank,
// Druck- und Mail-Datenbank. Die Konfiguration bleibt IMMER erhalten.
// Der Agent hat die Fotos vorher ins Archiv verschoben — hier wird nur noch aufgeräumt.
// Aufruf (als www-data): php reset.php /var/www/html
declare(strict_types=1);

// Nur für den lokalen Agenten – liegt der Fork im Web-Verzeichnis, darf das hier nie per HTTP laufen.
if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit(1);
}

$root = rtrim($argv[1] ?? '/var/www/html', '/');
$_SERVER['DOCUMENT_ROOT'] = $root;
$_SERVER['HTTP_HOST'] = 'localhost';
$_SERVER['PHP_SELF'] = '/api/admin.php';
chdir($root . '/api');

$_POST = [
    'type' => 'reset',
    'reset' => [
        'remove_media' => 'true',
        'remove_print_db' => 'true',
        'remove_mail_db' => 'true',
        'remove_config' => 'false',
    ],
];

// admin.php beendet das Skript teils selbst (exit) — Ergebnis deshalb im Shutdown auswerten.
$finished = false;
register_shutdown_function(static function () use (&$finished): void {
    if ($finished) {
        return;
    }
    $out = '';
    while (ob_get_level() > 0) {
        $out = (string) ob_get_clean() . $out;
    }
    $res = json_decode(trim($out), true);
    if (!is_array($res) || ($res['status'] ?? '') !== 'success') {
        echo json_encode(['status' => 'error', 'message' => 'Reset meldet: ' . ($res['message'] ?? trim($out))], JSON_UNESCAPED_UNICODE);
        exit(1);
    }
    echo json_encode(['status' => 'success', 'message' => 'Photobooth zurückgesetzt (Konfiguration unverändert)'], JSON_UNESCAPED_UNICODE);
});

ob_start();
try {
    require $root . '/api/admin.php';
} catch (\Throwable $e) {
    $finished = true;
    while (ob_get_level() > 0) {
        ob_end_clean();
    }
    echo json_encode(['status' => 'error', 'message' => 'Reset fehlgeschlagen: ' . $e->getMessage()], JSON_UNESCAPED_UNICODE);
    exit(1);
}
