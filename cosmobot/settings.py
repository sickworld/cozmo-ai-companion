"""Read optional settings without logging secrets."""

import os
from pathlib import Path


def setting(name, path=None):
    value = os.environ.get(name)
    if value is not None:
        return value.strip()
    path = path or Path(__file__).resolve().parent.parent / '.env'
    if not path.exists():
        return ''
    for line in path.read_text(encoding='utf-8').splitlines():
        key, sep, value = line.partition('=')
        if sep and key.strip() == name:
            value = value.strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            return value
    return ''
