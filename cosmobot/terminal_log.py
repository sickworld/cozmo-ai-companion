"""Add local timestamps to terminal output without changing SDK protocol data."""

from datetime import datetime
import re
import threading


_TIMESTAMP = re.compile(r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}[,.]\d{3}")


class TimestampStream:
    def __init__(self, stream):
        self.stream = stream
        self._line_start = True
        self._lock = threading.RLock()

    def write(self, text):
        with self._lock:
            for part in text.splitlines(keepends=True):
                if self._line_start and part.strip() and not _TIMESTAMP.match(part):
                    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S,%f")[:-3]
                    self.stream.write(stamp + " ")
                self.stream.write(part)
                self._line_start = part.endswith(("\n", "\r"))
        return len(text)

    def flush(self):
        with self._lock:
            self.stream.flush()

    def __getattr__(self, name):
        return getattr(self.stream, name)
