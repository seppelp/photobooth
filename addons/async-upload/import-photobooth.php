<?php
// Only called locally by upload.py configure; never place this in the web root.
if (PHP_SAPI !== 'cli') {
    http_response_code(403);
    exit();
}
ini_set('display_errors', '0');
ini_set('log_errors', '0');

function galleryFiles(string $root, array $config): array
{
    $ftp = $config['ftp'] ?? [];
    $location = (string)($ftp['template_location'] ?? 'resources/template/index.php');
    if (preg_match('~^[a-z]+://~i', $location)) {
        throw new RuntimeException('Die Galerievorlage muss eine lokale Datei sein.');
    }
    $path = str_starts_with($location, '/') ? $location : $root . '/' . $location;
    if (!is_file($path) || !is_readable($path)) {
        throw new RuntimeException('Galerievorlage fehlt oder ist nicht lesbar. ftp.template_location in Photobooth pruefen.');
    }
    $template = file_get_contents($path);
    if ($template === false || $template === '') {
        throw new RuntimeException('Galerievorlage ist leer oder konnte nicht gelesen werden.');
    }
    $language = (string)($config['ui']['language'] ?? 'en');
    if (!preg_match('/^[a-zA-Z0-9_-]+$/', $language)) {
        throw new RuntimeException('Ungueltige Galerie-Sprache.');
    }
    $labels = [
        'close' => 'Close', 'shareMessage' => 'Here is your photo: %s',
        'download' => 'Download', 'download_confirmation_images' => 'Download %s images?',
    ];
    foreach (array_unique(['en', $language]) as $locale) {
        $file = $root . '/resources/lang/' . $locale . '.json';
        if (is_file($file)) {
            $translations = json_decode((string)file_get_contents($file), true, 512, JSON_THROW_ON_ERROR);
            $labels = array_replace($labels, $translations);
        }
    }
    $title = (string)($ftp['title'] ?? 'Photobooth');
    $parameters = [
        'meta' => ['sitename' => 'Photobooth', 'lang' => $language,
            'title' => htmlspecialchars($title, ENT_QUOTES | ENT_SUBSTITUTE, 'UTF-8'), 'max-age' => 60],
        'paths' => ['images' => 'images', 'thumbs' => 'thumbs'],
        'files' => ['download_prefix' => Photobooth\Utility\SlugUtility::create($title)],
        'labels' => ['close' => $labels['close'], 'share' => $labels['shareMessage'],
            'download' => $labels['download'], 'download_confirmation_images' => $labels['download_confirmation_images']],
        'theme' => [
            '--primary-color' => $config['colors']['primary'] ?? '#1b3faa',
            '--secondary-color' => $config['colors']['secondary'] ?? '#5f78c3',
            '--button-font-color' => $config['colors']['button_font'] ?? $config['fonts']['button_font_color'] ?? '#ffffff',
            '--font-color' => $config['colors']['font'] ?? '#c9c9c9',
        ],
    ];
    // Export only public presentation settings, never the complete Photobooth config.
    return [
        'config.inc.php' => base64_encode("<?php\n\nreturn " . var_export($parameters, true) . ";\n"),
        'index.php' => base64_encode($template),
    ];
}

try {
    $root = realpath($argv[1] ?? '');
    if (!$root || !is_file($root . '/config/my.config.inc.php')) {
        throw new RuntimeException('Photobooth-Pfad oder config/my.config.inc.php fehlt.');
    }
    // Resolve enum values without boot.php (no sessions, processes or network connections).
    if (is_file($root . '/vendor/autoload.php')) {
        require_once $root . '/vendor/autoload.php';
    }
    if (!class_exists('Photobooth\\Utility\\SlugUtility')) {
        if (!is_file($root . '/src/Utility/SlugUtility.php')) {
            throw new RuntimeException('Automatischer Import unterstuetzt diese Version nicht. config.example.json verwenden.');
        }
        require_once $root . '/src/Utility/SlugUtility.php';
    }
    $config = [];
    ob_start();
    $returned = require $root . '/config/my.config.inc.php';
    ob_end_clean();
    $config = is_array($returned) ? $returned : $config;
    $gallery = galleryFiles($root, $config);
    if (($argv[2] ?? '') === '--gallery-only') {
        echo json_encode(['gallery_files' => $gallery], JSON_THROW_ON_ERROR);
        exit();
    }
    $ftp = $config['ftp'] ?? [];
    // my.config.inc.php enthaelt nur Abweichungen vom Standard: ftp.enabled ist standardmaessig aus,
    // ftp.async (Upload im Hintergrund) standardmaessig an.
    $enabled = !empty($ftp['enabled']) && (bool)($ftp['async'] ?? true);
    if (empty($ftp['baseURL']) || empty($ftp['username'])) {
        if (!$enabled && ($argv[2] ?? '') === '--live') {
            echo json_encode(['enabled' => false, 'remote' => new stdClass(), 'remote_dir' => '/', 'gallery_files' => $gallery], JSON_THROW_ON_ERROR);
            exit();
        }
        throw new RuntimeException('Kein FTP-/SFTP-Zugang in Photobooth gespeichert. config.example.json verwenden.');
    }
    $type = $ftp['type'] ?? 'ftp';
    if ($type instanceof BackedEnum) {
        $type = $type->value;
    }
    if (!in_array($type, ['ftp', 'sftp'], true)) {
        throw new RuntimeException('Unbekannter Remote-Typ in Photobooth. config.example.json verwenden.');
    }
    if ($type === 'ftp' && !empty($ftp['tls'])) {
        $type = 'ftps'; // explizites TLS (Fotobox-Einstellung ftp.tls)
    }
    $folder = Photobooth\Utility\SlugUtility::create((string)($ftp['folder'] ?? ''));
    $title = Photobooth\Utility\SlugUtility::create((string)($ftp['title'] ?? ''));
    $base = trim((string)($ftp['baseFolder'] ?? ''), '/');
    $remoteDir = '/' . ($base !== '' ? $base . '/' : '') . $folder . '/' . $title;
    $website = (string)($ftp['website'] ?? '');
    $template = (string)($ftp['urlTemplate'] ?? '%website%/%folder%/%title%');
    $qrUrl = $website === '' ? '' : rtrim(str_replace(
        ['%website%', '%folder%', '%title%'],
        [$website, (string)($ftp['folder'] ?? ''), $title], $template
    ), '/') . '/images/';
    echo json_encode([
        'enabled' => $enabled,
        'remote' => [
            'protocol' => $type,
            'host' => (string)$ftp['baseURL'],
            'port' => (int)($ftp['port'] ?? 21),
            'username' => (string)$ftp['username'],
            'password' => (string)($ftp['password'] ?? ''),
        ],
        'remote_dir' => $remoteDir,
        'suggested_qr_url' => $qrUrl,
        'gallery_files' => $gallery,
    ], JSON_UNESCAPED_SLASHES | JSON_THROW_ON_ERROR);
} catch (Throwable $error) {
    while (ob_get_level()) {
        ob_end_clean();
    }
    // Do not echo unexpected PHP error messages: they could contain config data.
    $message = $error instanceof RuntimeException ? $error->getMessage()
        : 'Konfiguration konnte nicht importiert werden. PHP-CLI-Version pruefen oder config.example.json verwenden.';
    fwrite(STDERR, $message . PHP_EOL);
    exit(1);
}
