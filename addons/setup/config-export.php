<?php

// Fotobox: config/my.config.inc.php OHNE Geheimnisse ausgeben (für das Box-Profil im Repo).
// Entfernt alle Schlüssel password, pin, rental_pin, token, secret, key_password, key_passphrase.
// Aufruf: php config-export.php /var/www/html > photobooth-config.php
declare(strict_types=1);

if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit(1);
}

const SECRET_KEYS = ['password', 'pin', 'rental_pin', 'token', 'secret', 'key_password', 'key_passphrase'];

$root = rtrim($argv[1] ?? '/var/www/html', '/');
$file = $root . '/config/my.config.inc.php';
if (!is_file($file)) {
    fwrite(STDERR, "Keine Konfiguration: $file\n");
    exit(2);
}
// Enum-Werte in der Config auflösen können
if (is_file($root . '/vendor/autoload.php')) {
    require $root . '/vendor/autoload.php';
}
$config = require $file;
if (!is_array($config)) {
    fwrite(STDERR, "Konfiguration ist kein Array\n");
    exit(3);
}

$removed = [];
$strip = static function (array $a, string $path = '') use (&$strip, &$removed): array {
    foreach ($a as $k => $v) {
        $p = $path === '' ? (string) $k : $path . '.' . $k;
        if (in_array((string) $k, SECRET_KEYS, true)) {
            unset($a[$k]);
            $removed[] = $p;
        } elseif (is_array($v)) {
            $a[$k] = $strip($v, $p);
        } elseif ($v instanceof BackedEnum) {
            $a[$k] = $v->value;
        }
    }
    return $a;
};
$config = $strip($config);

echo "<?php\n\n// Photobooth-Konfiguration der Fotobox, OHNE Passwörter/PINs (entfernt: "
    . ($removed ? implode(', ', $removed) : 'nichts') . ").\n"
    . "// Erzeugt von „fotobox-setup snapshot“ – nicht von Hand pflegen, Feinwerte gehören in fotobox.toml.\n\n"
    . 'return ' . var_export($config, true) . ";\n";
