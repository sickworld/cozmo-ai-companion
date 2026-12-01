"""Manage a Cozmo SDK worker without giving it the OpenAI API key."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import select
import subprocess
import sys
import threading


class SDKRobot:
    def __init__(self, process):
        self.process = process
        self.interrupt_listener = None
        self.last_move_interrupted = False

    def receive(self, timeout=30):
        ready, _, _ = select.select([self.process.stdout], [], [], timeout)
        if not ready:
            raise RuntimeError("Zeitüberschreitung beim offiziellen Cozmo-SDK.")
        line = self.process.stdout.readline()
        if not line:
            raise RuntimeError("Das Cozmo-SDK wurde beendet. Prüfe App, USB und SDK-Modus.")
        try:
            return json.loads(line)
        except (ValueError, TypeError) as exc:
            raise RuntimeError("Ungültige Antwort vom Cozmo-SDK.") from exc

    def send(self, request):
        try:
            self.process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise RuntimeError("Die Verbindung zum Cozmo-SDK ist unterbrochen.") from exc

    def command(self, request, timeout=30, interruptible=False):
        self.send(request)
        stop_event = threading.Event()
        monitor = None
        if self.interrupt_listener and interruptible:
            def watch():
                try:
                    self.interrupt_listener.listen_for_stop(stop_event, lambda: self.send({"type": "interrupt"}))
                except Exception as exc:
                    print(f"Sprachunterbrechung nicht verfügbar: {type(exc).__name__}.", file=sys.stderr, flush=True)
            monitor = threading.Thread(target=watch, daemon=True)
            monitor.start()
        try:
            response = self.receive(timeout=timeout)
            if not response.get("ok"):
                raise RuntimeError(response.get("error", "Der SDK-Befehl ist fehlgeschlagen."))
            if response.get("interrupted"):
                print("Unterbrochen.", flush=True)
            return response
        finally:
            stop_event.set()
            if monitor:
                monitor.join(timeout=2)
                if monitor.is_alive():
                    print("Das Mikrofon konnte nicht rechtzeitig freigegeben werden.", file=sys.stderr, flush=True)

    def say(self, text, interruptible=True):
        print(f"Cozmo: {text}")
        response = self.command({"type": "say", "text": text}, timeout=90, interruptible=interruptible)
        return bool(response.get("interrupted"))

    def say_acknowledgement(self, text):
        return self.say(text, interruptible=False)

    def laugh(self):
        return self.say("Ha, ha, ha!")

    def move(self, direction):
        timeout = 120 if direction in {"dock", "dance", "song"} else 30
        response = self.command({"type": "move", "direction": direction}, timeout=timeout, interruptible=True)
        self.last_move_interrupted = bool(response.get("interrupted"))
        return response["message"]

    def capability(self, capability, value=None):
        return self.command({"type": "capability", "name": capability, "value": value}, timeout=80 if capability == "enroll" else 55)

    def listening_start(self):
        self.command({"type": "listening_start"})

    def listening_stop(self):
        self.command({"type": "listening_stop"})

    @contextmanager
    def listening(self):
        self.listening_start()
        try:
            yield
        finally:
            self.listening_stop()

    @contextmanager
    def thinking(self):
        self.command({"type": "thinking_start"})
        try:
            yield
        finally:
            self.command({"type": "thinking_stop"})


@contextmanager
def connect_sdk():
    root = Path(__file__).resolve().parent.parent
    python = root / ".sdk-venv" / "bin" / "python"
    if not python.exists():
        raise RuntimeError("Die SDK-Umgebung fehlt. Siehe README.md.")
    environment = os.environ.copy()
    environment.pop("OPENAI_API_KEY", None)
    process = subprocess.Popen(
        [str(python), "-u", "-m", "cosmobot.sdk_worker"], cwd=root,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, bufsize=1, env=environment,
        start_new_session=True,
    )
    robot = SDKRobot(process)
    try:
        if robot.receive(timeout=30).get("status") != "ready":
            raise RuntimeError("Das Cozmo-SDK ist nicht bereit.")
        yield robot
    finally:
        if process.poll() is None:
            try:
                process.stdin.write('{"type":"close"}\n')
                process.stdin.flush()
                process.wait(timeout=5)
            except (BrokenPipeError, OSError, subprocess.TimeoutExpired):
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
        process.stdin.close()
        process.stdout.close()
