"""Add local timestamps to terminal output without changing SDK protocol data."""

from datetime import datetime
import os
from pathlib import Path
import re
import tempfile
import threading


_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}[,.]\d{3}")


class DiagnosticLog:
    def __init__(self, stream):
        self.stream = stream
        self.lock = threading.Lock()
        self.failed = False

    def write(self, text):
        with self.lock:
            if self.failed:
                return
            try:
                self.stream.write(text)
                self.stream.flush()
            except OSError:
                self.failed = True
                return False


class TeeStream:
    def __init__(self, stream, log):
        self.stream = stream
        self.log = log

    def write(self, text):
        count = self.stream.write(text)
        if self.log.write(text) is False:
            self.stream.write("\nDiagnose: Logdatei konnte nicht weitergeschrieben werden.\n")
            self.stream.flush()
        return count

    def flush(self):
        self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)


def open_diagnostic_log(root=None):
    directory = (Path(root) if root else Path(__file__).resolve().parent.parent) / ".diagnostics"
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    descriptor, path = tempfile.mkstemp(prefix="cosmobot-", suffix=".log", dir=str(directory))
    return Path(path), os.fdopen(descriptor, "w", encoding="utf-8", buffering=1)


class TimestampStream:
    def __init__(self, stream):
        self.stream = stream
        self._line_start = True
        self._lock = threading.RLock()

    def write(self, text):
        with self._lock:
            for part in text.splitlines(keepends=True):
                prefix = ""
                if self._line_start and part.strip() and not _TIMESTAMP.match(part):
                    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]
                    prefix = stamp + " "
                self.stream.write(prefix + part)
                self._line_start = part.endswith(("\n", "\r"))
        return len(text)

    def flush(self):
        with self._lock:
            self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)
