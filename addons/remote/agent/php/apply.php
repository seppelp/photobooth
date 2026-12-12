<?php
// Photobooth-Fernsteuerung: übernimmt einzelne Einstellungsänderungen über die Speicherlogik des Adminpanels
// (api/admin.php, type=config) — dieselben Prüfungen und Korrekturen wie beim Speichern im Browser.
// Eingabe (stdin, JSON): {"changes": {"ftp[title]": "…", …}, "derive_qr": "https://fotos.example.net/"}
//   derive_qr (optional): QR-Adresse aus Galerie-Basis + ftp[folder] + Slug(ftp[title]) setzen, Dateiname nicht anhängen.
//              true = Galerie-Basis ist ftp[website] aus Photobooth (muss https sein).
// Ausgabe (stdout, JSON): {"status": "success"|"error", "message": "…", "applied": [...], "qr_url": "…"}
// Aufruf (als www-data): php apply.php /var/www/html < changes.json
//   --local (nur Installer/Admin an der Box): erlaubt auch remotecontrol[*]; der Agent übergibt das nie.
declare(strict_types=1);

// Nur für den lokalen Agenten – liegt der Fork im Web-Verzeichnis, darf das hier nie per HTTP laufen.
if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit(1);
}

use Photobooth\Utility\SlugUtility;

$root = rtrim($argv[1] ?? '/var/www/html', '/');
$_SERVER['DOCUMENT_ROOT'] = $root;
$_SERVER['HTTP_HOST'] = 'localhost';
$_SERVER['PHP_SELF'] = '/api/admin.php';
chdir($root . '/api');

function fail(string $msg): never
{
    echo json_encode(['status' => 'error', 'message' => $msg], JSON_UNESCAPED_UNICODE);
    exit(1);
}

$input = json_decode((string) stream_get_contents(STDIN), true);
if (!is_array($input) || !isset($input['changes']) || !is_array($input['changes'])) {
    fail('Eingabe: {"changes": {...}} erwartet');
}

ob_start();
require $root . '/lib/boot.php';
$configsetup = require $root . '/lib/configsetup.inc.php';
ob_end_clean();
/** @var array $config aus boot.php */

// Nur Namen, die das Adminpanel selbst kennt, dürfen geändert werden.
$known = [];
foreach ($configsetup as $section => $fields) {
    foreach ($fields as $key => $setting) {
        if (is_array($setting) && !empty($setting['name']) && !in_array($setting['type'] ?? '', ['button', 'hidden'], true)) {
            $known[(string) $setting['name']] = (string) $setting['type'];
        }
    }
}

function path_of(string $name): array
{
    if (!preg_match('/^([A-Za-z0-9_]+)((?:\[[A-Za-z0-9_]+\])*)$/', $name, $m)) {
        fail('Ungültiger Name: ' . $name);
    }
    $path = [$m[1]];
    if ($m[2] !== '') {
        preg_match_all('/\[([A-Za-z0-9_]+)\]/', $m[2], $mm);
        $path = array_merge($path, $mm[1]);
    }
    return $path;
}

function &ref(array &$arr, array $path)
{
    $node = &$arr;
    foreach ($path as $p) {
        if (!isset($node[$p]) || !is_array($node)) {
            $node[$p] = null;
        }
        $node = &$node[$p];
    }
    return $node;
}

function cast($old, $new, string $type)
{
    if ($type === 'checkbox' || is_bool($old)) {
        if (is_bool($new)) {
            return $new;
        }
        return in_array(strtolower((string) $new), ['1', 'true', 'on', 'yes'], true);
    }
    if ($type === 'multi-select') {
        return array_values(array_map('strval', is_array($new) ? $new : [$new]));
    }
    if (is_int($old) && is_numeric($new) && (string) (int) $new === (string) $new) {
        return (int) $new;
    }
    if (is_float($old) && is_numeric($new)) {
        return (float) $new;
    }
    return is_scalar($new) || $new === null ? $new : fail('Wert für Liste/Objekt nicht erlaubt');
}

$post = $config;
$applied = [];
foreach ($input['changes'] as $name => $value) {
    $name = (string) $name;
    if (!isset($known[$name])) {
        fail('Unbekannte Einstellung: ' . $name);
    }
    if (str_starts_with($name, 'remotecontrol[') && ($argv[2] ?? '') !== '--local') {
        // Schutz vor Aussperren: die Verbindung zur Fernsteuerung wird nur am Gerät geändert.
        fail('Fernsteuerungs-Einstellungen sind nur im Adminpanel der Box änderbar: ' . $name);
    }
    $isSecret = (bool) preg_match('/\[(password|pin|rental_pin|token|secret|key_password)\]$/', $name);
    if ($isSecret && ($value === null || $value === '')) {
        continue; // leeres Passwortfeld = unverändert lassen
    }
    $slot = &ref($post, path_of($name));
    $slot = cast($slot, $value, $known[$name]);
    unset($slot);
    $applied[] = $name;
}

$qrUrl = null;
if (!empty($input['derive_qr'])) {
    // true = Galerie-Adresse aus Photobooth (FTP → Webseite), sonst die übergebene Adresse
    $base = rtrim($input['derive_qr'] === true ? (string) ($post['ftp']['website'] ?? '') : (string) $input['derive_qr'], '/') . '/';
    if (!preg_match('~^https://[A-Za-z0-9.-]+/~', $base)) {
        fail('Galerie-Adresse (Photobooth → FTP → Webseite) muss mit https:// beginnen');
    }
    $folder = trim((string) ($post['ftp']['folder'] ?? ''), '/');
    $title = SlugUtility::create((string) ($post['ftp']['title'] ?? ''));
    if ($folder === '' || $title === 'n-a') {
        fail('Für die QR-Adresse fehlen Ordner oder Titel');
    }
    $qrUrl = $base . rawurlencode($folder) . '/' . $title . '/';
    $post['qr']['url'] = $qrUrl;
    $post['qr']['append_filename'] = false;
    $post['ftp']['useForQr'] = false;
    array_push($applied, 'qr[url]', 'qr[append_filename]');
}

if (!$applied) {
    echo json_encode(['status' => 'success', 'message' => 'Nichts zu ändern', 'applied' => []], JSON_UNESCAPED_UNICODE);
    exit(0);
}

// Booleans so übergeben, wie das Formular sie schickt; admin.php wandelt 'true'/'false' selbst zurück.
$toForm = static function ($v) use (&$toForm) {
    if (is_array($v)) {
        return array_map($toForm, $v);
    }
    if (is_bool($v)) {
        return $v ? 'true' : 'false';
    }
    if ($v instanceof \BackedEnum) {
        return $v->value;
    }
    return $v;
};
$_POST = $toForm($post);
$_POST['type'] = 'config';

// admin.php beendet das Skript teils selbst (exit) — Ergebnis deshalb im Shutdown auswerten.
$finished = false;
register_shutdown_function(static function () use (&$finished, $applied, $qrUrl): void {
    if ($finished) {
        return;
    }
    $out = '';
    while (ob_get_level() > 0) {
        $out = (string) ob_get_clean() . $out;
    }
    $res = json_decode(trim($out), true);
    if (!is_array($res) || ($res['status'] ?? '') !== 'success') {
        echo json_encode(['status' => 'error', 'message' => 'Adminpanel-Logik meldet: ' . ($res['message'] ?? trim($out))], JSON_UNESCAPED_UNICODE);
        exit(1);
    }
    echo json_encode(['status' => 'success', 'message' => $res['message'] ?? 'gespeichert', 'applied' => $applied, 'qr_url' => $qrUrl], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES);
});

ob_start();
try {
    require $root . '/api/admin.php';
} catch (\Throwable $e) {
    $finished = true;
    while (ob_get_level() > 0) {
        ob_end_clean();
    }
    fail('Speichern fehlgeschlagen: ' . $e->getMessage());
}
