<?php

declare(strict_types=1);

namespace Photobooth\Utility;

/**
 * Fotobox: Ist der Drucker gerade angeschlossen?
 *
 * Fragt nur CUPS (lpstat) und den USB-Bus (/sys), nie den Drucker selbst – das ist schnell und weckt ihn nicht.
 * Ergebnis connected: true = angeschlossen, false = USB-Drucker fehlt, null = unbekannt
 * (kein CUPS, kein Drucker eingerichtet, Netzwerkdrucker). Unbekannt gilt als verfügbar.
 */
final class PrinterUtility
{
    /** Druckername aus dem Photobooth-Druckbefehl (lp -d NAME / lpr -P NAME). */
    public static function nameFromCommand(string $command): string
    {
        return preg_match('/(?:^|\s)-[dP]\s*([^\s%]+)/', $command, $m) ? $m[1] : '';
    }

    /**
     * Erkennungsmerkmal aus der CUPS-Geräteadresse:
     * usb://Canon/SELPHY%20CP1300?serial=Z81…, gutenprint53+usb://canon-cp1300/Z81…
     *
     * @return array{serial: string, model: string}|null null = kein USB-Drucker
     */
    public static function usbIdentity(string $uri): ?array
    {
        if (!preg_match('~^(?:[a-z0-9]+\+)?usb://([^/?]*)/?([^?]*)(?:\?(.*))?$~i', trim($uri), $m)) {
            return null;
        }
        parse_str($m[3] ?? '', $query);
        $serial = is_string($query['serial'] ?? null) ? $query['serial'] : '';
        $model = rawurldecode($m[2]);
        if ($serial === '' && str_contains(strtolower($m[0]), 'gutenprint') && $model !== '') {
            $serial = $model; // gutenprint: usb://<modell>/<seriennummer>
            $model = rawurldecode($m[1]);
        }
        return ['serial' => $serial, 'model' => $model];
    }

    /** Steckt ein USB-Gerät mit dieser Seriennummer (bzw. diesem Modell) am Bus? */
    public static function usbPresent(array $identity, string $sysfs = '/sys/bus/usb/devices'): bool
    {
        foreach (glob($sysfs . '/*', GLOB_ONLYDIR) ?: [] as $device) {
            if ($identity['serial'] !== '') {
                if (is_file($device . '/serial') && trim((string) @file_get_contents($device . '/serial')) === $identity['serial']) {
                    return true;
                }
                continue;
            }
            $product = is_file($device . '/product') ? trim((string) @file_get_contents($device . '/product')) : '';
            if ($product !== '' && $identity['model'] !== '' && stripos($product, $identity['model']) !== false) {
                return true;
            }
        }
        return false;
    }

    /**
     * @return array{printer: string, connected: bool|null}
     */
    public static function status(string $printCommand, string $sysfs = '/sys/bus/usb/devices'): array
    {
        $name = self::nameFromCommand($printCommand);
        if ($name === '') {
            $default = (string) shell_exec('LC_ALL=C lpstat -d 2>/dev/null');
            $name = preg_match('/destination:\s*(\S+)/', $default, $m) ? $m[1] : '';
        }
        if ($name === '') {
            return ['printer' => '', 'connected' => null];
        }
        $line = (string) shell_exec('LC_ALL=C lpstat -v ' . escapeshellarg($name) . ' 2>/dev/null');
        if (!preg_match('/:\s*(\S+)\s*$/', trim($line), $m)) {
            return ['printer' => $name, 'connected' => null];
        }
        $identity = self::usbIdentity($m[1]);
        return ['printer' => $name, 'connected' => $identity === null ? null : self::usbPresent($identity, $sysfs)];
    }
}
