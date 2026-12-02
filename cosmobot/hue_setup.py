"""One-time interactive Hue Bridge pairing. Never print the application key."""

import argparse
import json
import os
import re
import sys

from .hue import CONFIG, HueError, certificate_fingerprint, checked_host, request


def main(argv=None):
    parser = argparse.ArgumentParser(description='CosmoBot lokal mit einer Hue Bridge v2 koppeln')
    parser.add_argument('host', help='Lokale IPv4-Adresse der Hue Bridge aus der Hue-App')
    args = parser.parse_args(argv)
    try:
        host = checked_host(args.host)
        if CONFIG.exists():
            raise HueError('Hue ist bereits eingerichtet. Für eine neue Kopplung die bestehende Konfiguration zuerst selbst sichern und entfernen.')
        fingerprint = certificate_fingerprint(host)
        print('Bridge-Adresse:', host)
        print('Zertifikat-Fingerabdruck (SHA-256):', fingerprint)
        print('Beim ersten Verbinden wird dieses Zertifikat für die angegebene Adresse gespeichert.')
        if input('Ist dies deine Hue Bridge? Tippe ja: ').strip().casefold() != 'ja':
            print('Kopplung abgebrochen.')
            return 1
        input('Drücke jetzt die Taste an der Bridge und anschließend Enter. ')
        response = request(host, fingerprint, 'POST', '/api', body={'devicetype': 'cosmobot#mac'})
        if not isinstance(response, list) or len(response) != 1 or not isinstance(response[0], dict):
            raise HueError('Die Bridge hat keine gültige Kopplungsantwort geliefert.')
        success = response[0].get('success', {})
        key = success.get('username') if isinstance(success, dict) else None
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', key):
            raise HueError('Kopplung nicht bestätigt. Drücke die Bridge-Taste und versuche es erneut.')
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        fd = os.open(CONFIG, flags, 0o600)
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            json.dump({'host': host, 'fingerprint': fingerprint, 'application_key': key}, output)
            output.write('\n')
        print('Hue ist lokal eingerichtet. Der Zugangsschlüssel wurde nicht ausgegeben.')
        return 0
    except (HueError, OSError, EOFError) as exc:
        print('Hue-Einrichtung fehlgeschlagen: ' + (str(exc) if isinstance(exc, HueError) else type(exc).__name__), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
