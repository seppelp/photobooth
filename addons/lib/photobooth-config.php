<?php
// Gibt die vollständige Photobooth-Konfiguration (inkl. Standardwerte) als JSON aus.
// Nur für lokale Zusatzdienste (Uploader, Druckerwächter, Fernsteuerung) – nie ins Web-Verzeichnis legen.
// Bewusst ohne lib/boot.php: keine Sitzung, keine Verzeichnisse anlegen, keine Rechteänderungen.
// Aufruf: php photobooth-config.php /var/www/html [abschnitt ...]      -> JSON
//        php photobooth-config.php /var/www/html --get print.auto_resume -> einzelner Wert (true/false als 1/0)
declare(strict_types=1);

if (PHP_SAPI !== 'cli') {
    http_response_code(403);
    exit(1);
}
ini_set('display_errors', 'stderr');

$root = realpath($argv[1] ?? '/var/www/html');
if ($root === false || !is_file($root . '/vendor/autoload.php')) {
    fwrite(STDERR, "Photobooth-Verzeichnis nicht gefunden\n");
    exit(2);
}
$_SERVER['DOCUMENT_ROOT'] = $root;
$_SERVER['HTTP_HOST'] = $_SERVER['HTTP_HOST'] ?? 'localhost';
chdir($root);
require $root . '/vendor/autoload.php';

try {
    $config = Photobooth\Service\ConfigurationService::getInstance()->getConfiguration();
} catch (Throwable $e) {
    // Keine Rohmeldung ausgeben: sie könnte Teile der Konfiguration enthalten.
    fwrite(STDERR, "Photobooth-Konfiguration konnte nicht gelesen werden (" . get_class($e) . ")\n");
    exit(3);
}
if (($argv[2] ?? '') === '--get') {
    $value = $config;
    foreach (explode('.', (string) ($argv[3] ?? '')) as $part) {
        if (!is_array($value) || !array_key_exists($part, $value)) {
            fwrite(STDERR, "Unbekannte Einstellung\n");
            exit(4);
        }
        $value = $value[$part];
    }
    if ($value instanceof BackedEnum) {
        $value = $value->value;
    }
    if (is_array($value)) {
        echo json_encode($value, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE), "\n";
    } else {
        echo is_bool($value) ? ($value ? '1' : '0') : (string) $value, "\n";
    }
    exit(0);
}
$sections = array_slice($argv, 2);
if ($sections) {
    $config = array_intersect_key($config, array_flip($sections));
}
echo json_encode($config, JSON_UNESCAPED_SLASHES | JSON_UNESCAPED_UNICODE | JSON_PARTIAL_OUTPUT_ON_ERROR), "\n";
