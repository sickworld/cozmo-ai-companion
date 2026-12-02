"""Interactive microphone selection for the shell launchers."""

import sys


def choose_microphone(sounddevice, source=sys.stdin, display=sys.stderr):
    try:
        devices = sounddevice.query_devices()
        inputs = [(index, device['name']) for index, device in enumerate(devices) if device['max_input_channels'] > 0]
        default = sounddevice.default.device[0]
    except Exception:
        print('Mikrofone konnten nicht aufgelistet werden; der Systemstandard wird verwendet.', file=display, flush=True)
        return 'system'
    default_name = next((name for index, name in inputs if index == default), 'nicht verfügbar')
    print('\nWelches Mikrofon soll Cozmo verwenden?', file=display)
    print(f'  Enter: macOS-Standard ({default_name})', file=display)
    for index, name in inputs:
        print(f'  {index}: {name}', file=display)
    if not inputs:
        print('Kein Eingabegerät gefunden; der Systemstandard wird versucht.', file=display, flush=True)
        return 'system'
    valid = {index for index, _ in inputs}
    while True:
        print('Auswahl: ', end='', file=display, flush=True)
        line = source.readline()
        if line == '':
            raise EOFError('Mikrofonauswahl abgebrochen.')
        value = line.strip()
        if not value:
            return 'system'
        if value.isdecimal() and int(value) in valid:
            return str(int(value))
        print('Bitte eine angezeigte Nummer wählen oder Enter für den Standard drücken.', file=display, flush=True)


def main():
    try:
        import sounddevice
        print(choose_microphone(sounddevice))
        return 0
    except (ImportError, EOFError, KeyboardInterrupt) as exc:
        print('\nMikrofonauswahl abgebrochen: ' + type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
