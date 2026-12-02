"""Local, explicitly targeted Hue Bridge v2 control over pinned HTTPS."""

import hashlib
import hmac
import http.client
import ipaddress
import json
from pathlib import Path
import re
import ssl

CONFIG = Path(__file__).resolve().parent.parent / '.cosmobot-hue.json'
COLORS = {'rot': (0.675, 0.322), 'grün': (0.409, 0.518), 'blau': (0.167, 0.040),
          'gelb': (0.444, 0.517), 'orange': (0.556, 0.408), 'lila': (0.272, 0.110),
          'pink': (0.382, 0.160)}


class HueError(Exception):
    pass


def checked_host(host):
    try:
        address = ipaddress.ip_address(host)
    except ValueError as exc:
        raise HueError('Bitte eine lokale IPv4-Adresse der Hue Bridge konfigurieren.') from exc
    if address.version != 4 or not (address.is_private or address.is_link_local):
        raise HueError('Die Hue Bridge muss über eine lokale IPv4-Adresse erreichbar sein.')
    return str(address)


def certificate_fingerprint(host):
    """Obtain a fingerprint for the explicit, interactive pairing flow."""
    conn = http.client.HTTPSConnection(checked_host(host), timeout=5, context=ssl._create_unverified_context())
    try:
        conn.connect()
        return hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
    finally:
        conn.close()


def request(host, fingerprint, method, path, key=None, body=None):
    host = checked_host(host)
    if not re.fullmatch(r'[0-9a-f]{64}', fingerprint or ''):
        raise HueError('Der gespeicherte Zertifikat-Fingerabdruck ist ungültig.')
    conn = http.client.HTTPSConnection(host, timeout=5, context=ssl._create_unverified_context())
    try:
        # Verify the exact certificate before sending a key or request body.
        conn.connect()
        actual = hashlib.sha256(conn.sock.getpeercert(binary_form=True)).hexdigest()
        if not hmac.compare_digest(actual, fingerprint):
            raise HueError('Das Bridge-Zertifikat hat sich geändert. Bitte die Verbindung neu einrichten.')
        headers = {'Accept': 'application/json'}
        if key:
            headers['hue-application-key'] = key
        payload = None
        if body is not None:
            payload = json.dumps(body).encode('utf-8')
            headers['Content-Type'] = 'application/json'
        conn.request(method, path, body=payload, headers=headers)
        response = conn.getresponse()
        raw = response.read(1_000_001)
        if len(raw) > 1_000_000 or response.status >= 400:
            raise HueError('Die Hue Bridge hat die Anfrage abgelehnt oder ist nicht erreichbar.')
        return json.loads(raw)
    except HueError:
        raise
    except (OSError, ValueError, http.client.HTTPException) as exc:
        raise HueError('Die Hue Bridge antwortet nicht. Prüfe Netzwerk und Einrichtung.') from exc
    finally:
        conn.close()


def load_config(path=CONFIG):
    try:
        data = json.loads(path.read_text(encoding='utf-8'))
        host = checked_host(data['host'])
        fingerprint = data['fingerprint']
        key = data['application_key']
        if not isinstance(key, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', key):
            raise ValueError('invalid key')
        if not isinstance(fingerprint, str) or not re.fullmatch(r'[0-9a-f]{64}', fingerprint):
            raise ValueError('invalid fingerprint')
        return host, fingerprint, key
    except FileNotFoundError as exc:
        raise HueError('Hue ist noch nicht eingerichtet. Starte die Hue-Einrichtung im Terminal.') from exc
    except (OSError, ValueError, TypeError, KeyError) as exc:
        raise HueError('Die lokale Hue-Konfiguration ist ungültig. Bitte richte Hue erneut ein.') from exc


def _named_switch_target(text):
    match = re.fullmatch(
        r'(?:(?:bitte|cozmo|cosmo)\s+)*(?:schalt(?:e)?|mach(?:e)?)\s+'
        r'(?:(?:das|den|die|dem)\s+)?(.+?)\s+(?:an|ein|aus)\s*(?:bitte)?[.!?]*',
        text.casefold().strip())
    return match.group(1).strip() if match else None


def _named_adjustment_target(text):
    match = re.fullmatch(
        r'(?:(?:bitte|cozmo|cosmo)\s+)*(?:mach(?:e)?|stell(?:e)?|setz(?:e)?|dimm(?:e)?)\s+'
        r'(?:(?:das|den|die|dem)\s+)?(.+?)\s+(?:auf\s+)?'
        r'(?:rot|grün|blau|gelb|orange|lila|pink|\d{1,3}\s*(?:%|prozent))\s*(?:bitte)?[.!?]*',
        text.casefold().strip())
    return match.group(1).strip() if match else None


def hue_intent(text):
    """Return a bounded intent; None means the request is unrelated to Hue."""
    text = text.casefold().strip()
    has_light_word = re.search(r'\b(?:[\wäöüß]*(?:licht|lichter|lampe|lampen|leuchte|leuchten)|hue)\b', text)
    # A directly named Hue target can be used without the word "Licht".
    named_target = _named_switch_target(text) or _named_adjustment_target(text)
    if not has_light_word and not named_target:
        return None
    if re.search(r'\b(?:nicht|kein(?:e|en|em|er|es)?|nie|niemals|ohne|falls|wenn|vielleicht|oder|minus)\b', text):
        return ('clarify', None)
    if re.search(r'\b(?:welche|liste|auflisten)\b', text):
        return ('list', None)
    # Only imperative requests execute physical actions, never questions or hypotheticals.
    imperative = re.match(r'^(?:(?:bitte|cozmo|cosmo)\s+)*(?:schalt(?:e)?|mach(?:e)?|stell(?:e)?|setz(?:e)?|dimm(?:e)?)\b', text)
    polite = re.match(r'^(?:kannst|könntest)\s+du\b', text) and re.search(r'\b(?:einschalten|anschalten|anmachen|ausschalten|ausmachen|dimmen)\b', text)
    if not imperative and not polite:
        return ('clarify', None)
    percents = re.findall(r'(?<![\d-])(\d{1,3})\s*(?:%|prozent\b)', text)
    colors = [name for name in COLORS if re.search(r'(?<!\w)' + re.escape(name) + r'(?!\w)', text)]
    on = bool(re.search(r'\b(?:an|ein)\s*(?:bitte)?[.!?]*$', text) or re.search(r'\b(?:einschalten|anschalten|anmachen)\b', text))
    off = bool(re.search(r'\baus\s*(?:bitte)?[.!?]*$', text) or re.search(r'\b(?:ausschalten|ausmachen)\b', text))
    if re.search(r'\b(?:an|ein)\s+und\s+(?:dann\s+)?aus\b|\baus\s+und\s+(?:dann\s+)?(?:an|ein)\b', text):
        return ('clarify', None)
    if len(percents) > 1 or len(colors) > 1 or (on and off) or (off and (percents or colors)):
        return ('clarify', None)
    if percents:
        number = int(percents[0])
        if not 1 <= number <= 100:
            return ('invalid_brightness', None)
        if colors:
            return ('clarify', None)
        return ('brightness', number)
    if colors:
        return ('color', colors[0])
    if on != off:
        return ('on' if on else 'off', None)
    return ('clarify', None)


def _named_targets(resources):
    targets = []
    for item in resources:
        if not isinstance(item, dict):
            continue
        typ = item.get('type')
        metadata = item.get('metadata')
        name = metadata.get('name') if isinstance(metadata, dict) else None
        if not isinstance(name, str) or not name.strip():
            continue
        if typ == 'light':
            target_id = item.get('id')
            resource_type = 'light'
        elif typ in ('room', 'zone'):
            services = [s.get('rid') for s in (item.get('services') or []) if isinstance(s, dict) and s.get('rtype') == 'grouped_light']
            if len(services) != 1:
                continue
            target_id = services[0]
            resource_type = 'grouped_light'
        else:
            continue
        if isinstance(target_id, str) and re.fullmatch(r'[0-9a-fA-F-]{36}', target_id):
            targets.append({'name': name, 'type': resource_type, 'id': target_id, 'resource': item})
    return targets


def _resolve(text, targets, resources):
    text = text.casefold()
    found = []
    for target in targets:
        name = target['name'].casefold().strip()
        match = re.search(r'(?<!\w)' + re.escape(name) + r'(?!\w)', text)
        if match:
            found.append((target, match.span()))
    # A shorter name wholly inside a longer name does not count as another target.
    found = [entry for entry in found if not any(other[1][0] <= entry[1][0] and other[1][1] >= entry[1][1]
             and other[1] != entry[1] for other in found)]
    # Hue commonly gives a one-light room and its light the same name. Treat
    # them as equivalent only when every room child resolves to that light.
    if len(found) == 2 and found[0][1] == found[1][1]:
        singles = [target for target, _ in found if target['type'] == 'light']
        groups = [target for target, _ in found if target['type'] == 'grouped_light']
        if len(singles) == len(groups) == 1:
            children = groups[0]['resource'].get('children')
            lights = [item for item in resources if isinstance(item, dict) and item.get('type') == 'light']
            resolved = set()
            if isinstance(children, list) and children:
                for child in children:
                    if not isinstance(child, dict):
                        break
                    matches = [light.get('id') for light in lights if
                               (child.get('rtype') == 'light' and child.get('rid') == light.get('id')) or
                               (child.get('rtype') == 'device' and isinstance(light.get('owner'), dict)
                                and child.get('rid') == light['owner'].get('rid'))]
                    if not matches:
                        break
                    resolved.update(matches)
                else:
                    if resolved == {singles[0]['id']}:
                        return singles[0]
    if len(found) != 1:
        return None
    return found[0][0]


def handle_hue(text, intent, config_path=CONFIG, request_fn=request):
    action, value = intent
    if action == 'clarify':
        return 'Sag mir bitte eindeutig, welches Licht ich wie einstellen soll.'
    if action == 'invalid_brightness':
        return 'Bitte nenne eine Helligkeit zwischen 1 und 100 Prozent.'
    try:
        host, fingerprint, key = load_config(config_path)
        response = request_fn(host, fingerprint, 'GET', '/clip/v2/resource', key)
        if not isinstance(response, dict) or response.get('errors') or not isinstance(response.get('data'), list):
            raise HueError('Die Hue Bridge hat keine gültige Geräteliste geliefert.')
        targets = _named_targets(response['data'])
        if action == 'list':
            names = list(dict.fromkeys(t['name'] for t in targets))
            return 'Ich kenne diese Hue-Lichter und Räume: ' + ', '.join(names[:20]) + '.' if names else 'Ich habe keine Hue-Lichter oder Räume gefunden.'
        named_target = _named_switch_target(text) or _named_adjustment_target(text)
        has_light_word = re.search(r'\b(?:[\wäöüß]*(?:licht|lichter|lampe|lampen|leuchte|leuchten)|hue)\b', text.casefold())
        if named_target and not has_light_word:
            targets = [target for target in targets if target['name'].casefold().strip() == named_target]
        target = _resolve(text, targets, response['data'])
        if target is None:
            return 'Bitte wiederhole den Befehl mit genau einem eindeutigen Hue-Licht- oder Raumnamen.'
        if action == 'on':
            body = {'on': {'on': True}}
        elif action == 'off':
            body = {'on': {'on': False}}
        elif action == 'brightness':
            body = {'on': {'on': True}, 'dimming': {'brightness': value}}
        elif action == 'color':
            if target['type'] == 'light' and 'color' not in target['resource']:
                return 'Dieses Licht unterstützt laut Bridge keine Farben.'
            x, y = COLORS[value]
            body = {'on': {'on': True}, 'color': {'xy': {'x': x, 'y': y}}}
        else:
            return 'Diesen Hue-Befehl kann ich noch nicht ausführen.'
        path = '/clip/v2/resource/' + target['type'] + '/' + target['id']
        result = request_fn(host, fingerprint, 'PUT', path, key, body)
        if not isinstance(result, dict) or result.get('errors') or not isinstance(result.get('data'), list) or not any(
                isinstance(entry, dict) and entry.get('rid') == target['id'] and entry.get('rtype') == target['type']
                for entry in result['data']):
            raise HueError('Die Hue Bridge hat den Befehl nicht bestätigt.')
        return 'Die Hue Bridge hat den Befehl für ' + target['name'] + ' angenommen.'
    except HueError as exc:
        return str(exc)
