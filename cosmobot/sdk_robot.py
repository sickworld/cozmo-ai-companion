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
        self.last_move_interrupt_reason = None
        self.last_move_succeeded = False
        self.last_speech_interrupt_reason = None
        self._command_lock = threading.Lock()
        self._write_lock = threading.Lock()
        self._pickup_lock = threading.Lock()
        self._pickup_pending = False
        self._face_watching = False
        self._face_pending = False
        self._nudge_watching = False
        self._nudge_pending = False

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
            with self._write_lock:
                self.process.stdin.write(json.dumps(request, ensure_ascii=False) + "\n")
                self.process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise RuntimeError("Die Verbindung zum Cozmo-SDK ist unterbrochen.") from exc

    def command(self, request, timeout=30, interruptible=False, exploration=False):
        with self._command_lock:
            return self._command(request, timeout, interruptible, exploration)

    def _command(self, request, timeout=30, interruptible=False, exploration=False):
        self.send(request)
        stop_event = threading.Event()
        monitor = None
        interrupt_reason = []
        if self.interrupt_listener and interruptible:
            def watch():
                try:
                    def interrupt(reason):
                        interrupt_reason.append(reason)
                        self.send({"type": "interrupt"})
                    if exploration:
                        self.interrupt_listener.listen_for_exploration_interrupt(stop_event, interrupt)
                    else:
                        self.interrupt_listener.listen_for_stop(stop_event, lambda: interrupt("stop"))
                except Exception as exc:
                    print(f"Sprachunterbrechung nicht verfügbar: {type(exc).__name__}.", file=sys.stderr, flush=True)
                    if exploration:
                        interrupt_reason.append("monitor_error")
                        self.send({"type": "interrupt"})
            monitor = threading.Thread(target=watch, daemon=True)
            monitor.start()
        try:
            response = self.receive(timeout=timeout)
            if not response.get("ok"):
                raise RuntimeError(response.get("error", "Der SDK-Befehl ist fehlgeschlagen."))
            robot_reason = response.get("interrupt_reason")
            if interrupt_reason:
                response["interrupt_reason"] = interrupt_reason[0]
            if response.get("interrupted"):
                reasons = {"pickup": "Hochheben", "wake": "Aktivierungswort", "stop": "Stopp",
                           "monitor_error": "Mikrofonüberwachung nicht verfügbar"}
                reason = response.get("interrupt_reason")
                detail = reasons.get(reason, "Grund nicht gemeldet")
                if robot_reason and reason != robot_reason:
                    detail += "; zusätzlich " + reasons.get(robot_reason, "Roboterereignis")
                sys.stdout.write("Unterbrochen: " + detail + ".\n")
                sys.stdout.flush()
            return response
        finally:
            stop_event.set()
            if monitor:
                monitor.join(timeout=2)
                if monitor.is_alive():
                    print("Das Mikrofon konnte nicht rechtzeitig freigegeben werden.", file=sys.stderr, flush=True)

    def say(self, text, interruptible=True):
        print(f"Cozmo: {text}")
        self.last_speech_interrupt_reason = None
        response = self.command({"type": "say", "text": text}, timeout=90, interruptible=interruptible, exploration=interruptible)
        self.last_speech_interrupt_reason = response.get("interrupt_reason")
        return bool(response.get("interrupted"))

    def say_expressive(self, text, expression):
        print(f"Cozmo: {text}")
        print(f"Sprechgestik: {expression} …", flush=True)
        self.last_speech_interrupt_reason = None
        response = self.command({"type": "say", "text": text, "expression": expression}, timeout=90, interruptible=True, exploration=True)
        self.last_speech_interrupt_reason = response.get("interrupt_reason")
        return bool(response.get("interrupted"))

    def say_acknowledgement(self, text):
        return self.say(text, interruptible=False)

    def laugh(self):
        print("Cozmo: Ha, ha, ha!")
        self.last_speech_interrupt_reason = None
        response = self.command({"type": "say", "text": "Ha, ha, ha!", "delay": 0.6}, timeout=90, interruptible=True, exploration=True)
        self.last_speech_interrupt_reason = response.get("interrupt_reason")
        return bool(response.get("interrupted"))

    def move(self, direction):
        timeout = 120 if direction in {"dock", "dance", "song", "stamp", "stretch"} else 45 if direction == "highfive" else 40 if direction in {"forward_left", "forward_right"} else 30
        response = self.command({"type": "move", "direction": direction}, timeout=timeout, interruptible=True, exploration=True)
        self.last_move_interrupted = bool(response.get("interrupted"))
        self.last_move_interrupt_reason = response.get("interrupt_reason")
        self.last_move_succeeded = bool(response.get("completed"))
        return response["message"]

    def look_after_move(self, return_angle):
        return self.command({"type": "look_after_move", "return_angle": return_angle}, timeout=30, interruptible=True, exploration=True)

    def look_for_person(self):
        return self.command({"type": "look_wake"}, timeout=40, interruptible=True)

    def explore_step(self):
        if self.interrupt_listener is None:
            raise RuntimeError("Erkunden benötigt das Aktivierungswort und ein Mikrofon.")
        return self.command({"type": "explore"}, timeout=25, interruptible=True, exploration=True)

    def game_wait(self, mode, seconds, since=None):
        if self.interrupt_listener is None:
            raise RuntimeError("Das Lichtspiel benötigt das Aktivierungswort und ein Mikrofon.")
        return self.command({"type": "game_wait", "mode": mode, "seconds": seconds, "since": since},
                            timeout=15, interruptible=True, exploration=True)

    def idle_step(self, kind):
        if self.interrupt_listener is None:
            raise RuntimeError("Leerlaufaktionen benötigen das Aktivierungswort und ein Mikrofon.")
        timeout = 120 if kind in {"stamp", "stretch", "arm"} else 55 if kind == "sleep" else 30
        return self.command({"type": "idle", "kind": kind}, timeout=timeout, interruptible=True, exploration=True)

    def poll_pickup(self):
        with self._pickup_lock:
            watch_faces = self._face_watching
            watch_nudges = self._nudge_watching
        response = self.command({"type": "pickup_poll", "watch_faces": watch_faces, "watch_nudges": watch_nudges}, timeout=5)
        with self._pickup_lock:
            if response.get("pickup"):
                self._pickup_pending = True
            if response.get("person") and self._face_watching:
                self._face_pending = True
            if response.get("nudge") and self._nudge_watching:
                self._nudge_pending = True

    def watch_nudges(self, enabled):
        with self._pickup_lock:
            self._nudge_watching = enabled
            if not enabled:
                self._nudge_pending = False

    def take_nudge_event(self):
        with self._pickup_lock:
            pending = self._nudge_pending
            self._nudge_pending = False
            return pending

    def watch_faces(self, enabled):
        with self._pickup_lock:
            self._face_watching = enabled
            if not enabled:
                self._face_pending = False

    def take_face_event(self):
        with self._pickup_lock:
            pending = self._face_pending
            self._face_pending = False
            return pending

    def take_pickup_event(self):
        with self._pickup_lock:
            pending = self._pickup_pending
            self._pickup_pending = False
            return pending

    def pickup_reaction(self):
        return self.command({"type": "idle", "kind": "pickup"}, timeout=30, interruptible=True, exploration=True)

    def reactions_start(self):
        return self.command({"type": "reactions_start"}, timeout=5).get("enabled", False)

    def freeplay_start(self):
        return self.command({"type": "freeplay_start"}, timeout=5).get("enabled", False)

    def reactions_stop(self):
        self.command({"type": "reactions_stop"}, timeout=5)

    def grumble(self, wtf=False):
        return self.command({"type": "idle", "kind": "wtf" if wtf else "grumble"}, timeout=30, interruptible=True, exploration=True)

    def capability(self, capability, value=None):
        return self.command({"type": "capability", "name": capability, "value": value}, timeout=80 if capability == "enroll" else 55)

    def listening_start(self):
        self.command({"type": "listening_start"})

    def listening_stop(self):
        self.command({"type": "listening_stop"})

    def listening_cue(self):
        return bool(self.command({"type": "listening_cue"}, timeout=7).get("played"))

    def interruption_reaction(self):
        return bool(self.command({"type": "interrupted_face"}, timeout=8).get("shown"))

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
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, bufsize=1, env=environment,
        start_new_session=True,
    )
    def relay_diagnostics():
        for line in process.stderr:
            sys.stderr.write(line)
            sys.stderr.flush()

    diagnostic_thread = threading.Thread(target=relay_diagnostics, daemon=True)
    diagnostic_thread.start()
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
        diagnostic_thread.join(timeout=3)
        process.stderr.close()
