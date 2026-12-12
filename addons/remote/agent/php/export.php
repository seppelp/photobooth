<?php
// Photobooth-Fernsteuerung: liest die Einstellungsbeschreibung des Adminpanels (lib/configsetup.inc.php)
// samt aktueller Werte und deutscher Beschriftung und gibt sie als JSON aus. Rein lesend.
// Aufruf (als www-data): php export.php /var/www/html
declare(strict_types=1);

// Nur für den lokalen Agenten – liegt der Fork im Web-Verzeichnis, darf das hier nie per HTTP laufen.
if (PHP_SAPI !== 'cli') {
    http_response_code(404);
    exit(1);
}

use Photobooth\Service\LanguageService;

$root = rtrim($argv[1] ?? '/var/www/html', '/');
$_SERVER['DOCUMENT_ROOT'] = $root;
$_SERVER['HTTP_HOST'] = 'localhost';
$_SERVER['PHP_SELF'] = '/api/export.php';
chdir($root . '/api');

ob_start();
require $root . '/lib/boot.php';
$configsetup = require $root . '/lib/configsetup.inc.php';
ob_end_clean();

const SECRET_RE = '/\[(password|pin|rental_pin|token|secret|key_password)\]$/';

$lang = LanguageService::getInstance();
$t = static function (string $id) use ($lang): string {
    $s = $lang->translate($id);
    return $s === $id ? '' : $s;
};

$options = static function (array $opts): array {
    $out = [];
    foreach ($opts as $value => $option) {
        if ($option instanceof \BackedEnum) {
            $label = method_exists($option, 'label') ? $option->label() : $option->name;
            $out[] = ['value' => (string) $option->value, 'label' => (string) $label];
        } elseif ($option instanceof \UnitEnum) {
            $out[] = ['value' => $option->name, 'label' => $option->name];
        } else {
            $out[] = ['value' => (string) $value, 'label' => is_scalar($option) ? (string) $option : (string) $value];
        }
    }
    return $out;
};

$normalize = static function ($v) {
    if ($v instanceof \BackedEnum) {
        return $v->value;
    }
    if (is_array($v)) {
        return array_values(array_map(static fn ($x) => $x instanceof \BackedEnum ? $x->value : $x, $v));
    }
    return $v;
};

// Wert aus der echten Config lesen (configsetup kodiert manche Texte mit htmlentities nur für das HTML-Formular)
$fromConfig = static function (string $name) use ($config) {
    if (!preg_match('/^([A-Za-z0-9_]+)((?:\[[A-Za-z0-9_]+\])*)$/', $name, $m)) {
        return [false, null];
    }
    $node = $config[$m[1]] ?? null;
    $found = array_key_exists($m[1], $config);
    if ($m[2] !== '') {
        preg_match_all('/\[([A-Za-z0-9_]+)\]/', $m[2], $mm);
        foreach ($mm[1] as $p) {
            if (!is_array($node) || !array_key_exists($p, $node)) {
                return [false, null];
            }
            $node = $node[$p];
        }
    }
    return [$found, $node];
};

$sections = [];
$values = [];
foreach ($configsetup as $sectionKey => $fields) {
    $section = [
        'key' => (string) $sectionKey,
        'label' => $t((string) $sectionKey) ?: (string) $sectionKey,
        'view' => $fields['view'] ?? 'expert',
        'settings' => [],
    ];
    foreach ($fields as $key => $setting) {
        if (in_array($key, ['platform', 'view'], true) || !is_array($setting)) {
            continue;
        }
        $type = (string) ($setting['type'] ?? '');
        if ($type === 'button' || $type === 'hidden' || empty($setting['name'])) {
            continue;
        }
        $name = (string) $setting['name'];
        $tag = $sectionKey . ':' . $key;
        $secret = (bool) preg_match(SECRET_RE, $name);
        $item = [
            'key' => (string) $key,
            'name' => $name,
            'type' => $type,
            'label' => $t($tag) ?: (string) $key,
            'help' => $t('manual:' . $tag),
            'view' => $setting['view'] ?? 'expert',
        ];
        if ($secret) {
            $item['secret'] = true;
        }
        if ($sectionKey === 'remotecontrol') {
            $item['readonly'] = true; // nur am Gerät änderbar (Schutz vor Aussperren)
        }
        if (isset($setting['placeholder']) && is_scalar($setting['placeholder'])) {
            $item['placeholder'] = (string) $setting['placeholder'];
        }
        foreach (['range_min', 'range_max', 'range_step', 'unit'] as $p) {
            if (isset($setting[$p])) {
                $item[$p] = $setting[$p];
            }
        }
        if (isset($setting['options']) && is_array($setting['options'])) {
            $item['options'] = $options($setting['options']);
        }
        $section['settings'][] = $item;
        [$found, $raw] = $fromConfig($name);
        $value = $normalize($found ? $raw : ($setting['value'] ?? null));
        $values[$name] = $secret ? ['secret' => true, 'set' => $value !== null && $value !== ''] : $value;
    }
    if ($section['settings']) {
        $sections[] = $section;
    }
}

$package = json_decode((string) @file_get_contents($root . '/package.json'), true);
echo json_encode([
    'photobooth_version' => (string) ($package['version'] ?? ''),
    'sections' => $sections,
    'values' => $values,
], JSON_UNESCAPED_UNICODE | JSON_UNESCAPED_SLASHES | JSON_PARTIAL_OUTPUT_ON_ERROR);
