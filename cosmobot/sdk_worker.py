"""Run the official Cozmo SDK in its own Python environment over a JSON pipe."""

import contextlib
import asyncio
import base64
import io
import json
import math
import queue
import random
import sys
import threading
import time

from .robot import speech_text

protocol_output = sys.stdout


def send(message):
    protocol_output.write(json.dumps(message, ensure_ascii=False) + "\n")
    protocol_output.flush()


def split_text(text, limit=200):
    """Keep each SDK utterance below its text limit, including UTF-8 bytes."""
    words = text.split()
    result = []
    current = ""
    for word in words:
        candidate = (current + " " + word).strip()
        if len(candidate.encode("utf-8")) <= limit:
            current = candidate
            continue
        if current:
            result.append(current)
            current = ""
        for char in word:
            if len((current + char).encode("utf-8")) > limit:
                result.append(current)
                current = ""
            current += char
    if current:
        result.append(current)
    return result


def wait_for_action(robot, action, timeout=20):
    try:
        action.wait_for_completed(timeout=timeout)
    except BaseException:
        try:
            if action.is_running:
                action.abort()
        finally:
            robot.stop_all_motors()
        raise
    return not action.has_failed


class MovementStopped(Exception):
    pass


class SDKDisconnected(Exception):
    pass


class PickupMonitor:
    """Coalesce lift events and avoid repeated reactions while held."""

    def __init__(self, clock=None, cooldown=8):
        self.lock = threading.Lock()
        self.clock = clock or time.monotonic
        self.cooldown = cooldown
        self.was_picked_up = False
        self.reacted_for_hold = False
        self.last_reaction = None
        self.pending = False

    def update(self, picked_up, falling):
        with self.lock:
            newly_picked_up = bool(picked_up and not self.was_picked_up)
            if not picked_up:
                self.reacted_for_hold = False
            elif not falling and not self.reacted_for_hold:
                now = self.clock()
                if self.last_reaction is None or now - self.last_reaction >= self.cooldown:
                    self.pending = True
                    self.reacted_for_hold = True
                    self.last_reaction = now
            self.was_picked_up = bool(picked_up)
            return newly_picked_up

    def take(self):
        with self.lock:
            pending = self.pending
            self.pending = False
            return pending


class NudgeMonitor:
    """Detect a sudden acceleration while recently stationary and explicitly armed."""

    def __init__(self, clock=None, cooldown=12, threshold=3000):
        self.lock = threading.Lock()
        self.clock = clock or time.monotonic
        self.cooldown = cooldown
        self.threshold = threshold
        self.armed_until = 0
        self.baseline = None
        self.still_since = None
        self.last_reaction = None
        self.pending_at = None

    def arm(self, enabled):
        with self.lock:
            now = self.clock()
            if not enabled or now >= self.armed_until:
                self.baseline = self.still_since = self.pending_at = None
            self.armed_until = now + 1.5 if enabled else 0

    def observe(self, robot):
        now = self.clock()
        with self.lock:
            if now >= self.armed_until:
                self.baseline = self.still_since = self.pending_at = None
                return
            voltage = getattr(robot, 'battery_voltage', None)
            unsafe = (getattr(robot, 'is_on_charger', True) or getattr(robot, 'is_picked_up', True)
                      or getattr(robot, 'is_falling', True) or getattr(robot, 'is_cliff_detected', True)
                      or getattr(robot, 'is_moving', True) or not isinstance(voltage, (int, float))
                      or isinstance(voltage, bool) or not math.isfinite(voltage) or voltage < 3.5)
            accel = getattr(robot, 'accelerometer', None)
            try:
                sample = tuple(float(getattr(accel, axis)) for axis in ('x', 'y', 'z'))
            except (TypeError, AttributeError, ValueError):
                sample = ()
            if unsafe or not sample or not all(math.isfinite(value) for value in sample):
                self.baseline = self.still_since = self.pending_at = None
                return
            if self.baseline is None:
                self.baseline, self.still_since = sample, now
                return
            difference = math.sqrt(sum((a - b) ** 2 for a, b in zip(sample, self.baseline)))
            if (now - self.still_since >= 0.8 and difference >= self.threshold
                    and (self.last_reaction is None or now - self.last_reaction >= self.cooldown)):
                self.last_reaction = self.pending_at = now
            self.baseline = tuple(0.9 * old + 0.1 * new for old, new in zip(self.baseline, sample))

    def take(self):
        with self.lock:
            now = self.clock()
            pending = self.pending_at is not None and now - self.pending_at <= 1.5 and now < self.armed_until
            self.pending_at = None
            return pending


class PersonMonitor:
    """React to a newly visible face, with hysteresis and a cooldown."""

    def __init__(self, clock=None, cooldown=45, absence=3):
        self.clock = clock or time.monotonic
        self.cooldown = cooldown
        self.absence = absence
        self.present = False
        self.last_seen = None
        self.last_reaction = None

    def observe(self, visible):
        now = self.clock()
        if visible:
            newly_visible = not self.present
            self.present = True
            self.last_seen = now
            if newly_visible and (self.last_reaction is None or now - self.last_reaction >= self.cooldown):
                self.last_reaction = now
                return True
        elif self.last_seen is not None and now - self.last_seen >= self.absence:
            self.present = False
        return False


class NativeReactions:
    """Manage native idle reactions and freeplay only during safe listening."""

    def __init__(self, robot):
        self.robot = robot
        self.lock = threading.Lock()
        self.enabled = False
        self.freeplay = False

    def unsafe_reason(self, freeplay=False):
        robot = self.robot
        voltage = getattr(robot, "battery_voltage", None)
        if getattr(robot, "is_on_charger", False):
            return "auf der Ladestation"
        if getattr(robot, "is_picked_up", False) or getattr(robot, "is_falling", False):
            return "hochgehoben oder fallend"
        if getattr(robot, "is_cliff_detected", False):
            return "Kante erkannt"
        if not isinstance(voltage, (int, float)) or isinstance(voltage, bool) or not math.isfinite(voltage) or voltage < 3.5:
            return "Akku niedrig oder unbekannt"
        if not freeplay and getattr(robot, "is_carrying_block", False):
            return "Würfel wird getragen"
        return None

    def safe(self, freeplay=False):
        return self.unsafe_reason(freeplay=freeplay) is None

    def start(self, freeplay=False):
        with self.lock:
            if self.enabled:
                if self.freeplay != freeplay:
                    raise RuntimeError("Nativer Modus muss vor dem Wechsel angehalten werden.")
                return True
            if not self.safe(freeplay=freeplay):
                return False
            self.robot.enable_all_reaction_triggers(True)
            self.enabled = True
            if freeplay:
                # Set this before the SDK call: even a partially failed start must be stopped.
                self.freeplay = True
                try:
                    self.robot.start_freeplay_behaviors()
                except Exception:
                    self._stop_locked()
                    raise
            return True

    def _stop_locked(self):
        if not self.enabled:
            return
        error = None
        try:
            if self.freeplay:
                self.robot.stop_freeplay_behaviors()
        except Exception as exc:
            error = exc
        try:
            self.robot.enable_all_reaction_triggers(False)
        except Exception as exc:
            error = error or exc
        try:
            self.robot.stop_all_motors()
        except Exception as exc:
            error = error or exc
        if error:
            # Keep the mode marked active so callers do not start another action
            # and the safety monitor can retry all cleanup operations.
            raise error
        self.enabled = False
        self.freeplay = False

    def stop(self):
        with self.lock:
            self._stop_locked()

    def stop_if_unsafe(self):
        with self.lock:
            reason = self.unsafe_reason(freeplay=self.freeplay) if self.enabled else None
            if reason:
                label = "Freeplay" if self.freeplay else "Umweltreaktionen"
                self._stop_locked()
                print(label + ": Angehalten (" + reason + ").", file=sys.stderr, flush=True)


class MotionControl:
    def __init__(self):
        self.lock = threading.Lock()
        self.stopped = threading.Event()

    def check(self):
        if self.stopped.is_set():
            raise MovementStopped()

    def start(self, action):
        with self.lock:
            self.check()
            return action()

    def stop(self, robot):
        self.mark_stopped()
        try:
            robot.abort_all_actions()
        finally:
            robot.stop_all_motors()

    def mark_stopped(self):
        with self.lock:
            self.stopped.set()


def gesture_during_speech(robot, control, done, expression):
    """Make small, interruptible gestures while a spoken answer is active."""
    from cozmo.util import degrees

    def safe():
        voltage = getattr(robot, "battery_voltage", None)
        return (voltage is not None and voltage >= 3.5
                and not any(getattr(robot, flag, False) for flag in
                            ("is_on_charger", "is_picked_up", "is_falling", "is_cliff_detected", "is_carrying_block")))

    try:
        if not safe():
            return
        initial_head = robot.head_angle.degrees
        initial_lift = robot.lift_ratio
        head_delta = {"talk": 4, "happy": 6, "curious": 5, "thoughtful": -4}[expression]
        lift_delta = {"talk": 0.08, "happy": 0.15, "curious": 0.06, "thoughtful": 0.04}[expression]
        step = 0
        while not done.is_set() and not control.stopped.is_set() and safe():
            if step % 2 == 0:
                target = max(-20, min(40, initial_head + (head_delta if step % 4 == 0 else 0)))
                start = lambda: robot.set_head_angle(degrees(target), max_speed=1.5, in_parallel=True)
            else:
                target = max(0.0, min(1.0, initial_lift + (lift_delta if step % 4 == 1 else 0)))
                start = lambda: robot.set_lift_height(target, max_speed=1.0, in_parallel=True)
            action = control.start(lambda: None if done.is_set() else start())
            if action is None:
                break
            while action.is_running and not done.wait(0.1):
                if control.stopped.is_set() or not safe():
                    break
            if action.is_running:
                try:
                    action.abort()
                except ValueError:
                    pass
            if control.stopped.is_set() or not safe():
                robot.stop_all_motors()
                break
            step += 1
            done.wait(0.35)
    except MovementStopped:
        pass
    except Exception as exc:
        print("Sprechgestik nicht verfügbar: " + type(exc).__name__ + ".", file=sys.stderr, flush=True)


def find_charger(robot, control=None):
    control = control or MotionControl()
    from cozmo.util import degrees
    search_started = time.time()

    def observe():
        # A marker may be seen briefly during a turn and leave the camera view
        # before the next stationary observation starts.
        recent = getattr(robot.world, "charger", None)
        if (recent and getattr(recent, "last_observed_time", None) is not None
                and recent.last_observed_time >= search_started
                and recent.pose and recent.pose.is_comparable(robot.pose)):
            return recent
        try:
            charger = robot.world.wait_for_observed_charger(timeout=0.5, include_existing=True)
        except asyncio.TimeoutError:
            return None
        if charger.pose and charger.pose.is_comparable(robot.pose):
            return charger
        return None

    if not wait_for_action(robot, control.start(lambda: robot.set_head_angle(degrees(0)))):
        control.check()
        return None
    print("Stationssuche: Ich drehe mich und suche die Markierung.", file=sys.stderr, flush=True)
    for step in range(13):
        control.check()
        if robot.is_picked_up or robot.is_falling or robot.is_cliff_detected:
            return None
        charger = observe()
        if charger:
            print("Stationssuche: Ladestation erkannt.", file=sys.stderr, flush=True)
            return charger
        if step == 12:
            break
        action = control.start(lambda: robot.turn_in_place(degrees(30), speed=degrees(60)))
        if not wait_for_action(robot, action, timeout=5):
            control.check()
            return None
    return None


def dock_robot(robot, control=None):
    """One bounded docking attempt using a currently visible charger pose."""
    control = control or MotionControl()
    control.check()
    if robot.is_on_charger:
        return "Ich bin schon auf der Ladestation."
    if robot.is_picked_up or robot.is_falling or robot.is_cliff_detected:
        return "Bitte stell mich auf einen sicheren, ebenen Boden."
    charger = find_charger(robot, control)
    control.check()
    # A fresh observation remains usable even if the look-around behavior turns
    # the camera away before it has finished stopping.
    if not charger or not charger.pose or not charger.pose.is_comparable(robot.pose):
        return "Ich habe meine Ladestation nicht gefunden. Bitte stell mich davor und dreh mich zu ihr."
    if robot.is_picked_up or robot.is_falling or robot.is_cliff_detected:
        return "Ich habe das Andocken abgebrochen."
    cp = charger.pose.position
    rp = robot.pose.position
    if math.hypot(cp.x - rp.x, cp.y - rp.y) > 500:
        return "Meine Ladestation ist zu weit weg. Bitte stell mich näher davor."

    from cozmo.util import Pose, degrees
    angle = charger.pose.rotation.angle_z.radians
    x = cp.x - 100 * math.cos(angle)
    y = cp.y - 100 * math.sin(angle)
    target = Pose(x, y, 0, angle_z=charger.pose.rotation.angle_z, origin_id=charger.pose.origin_id)

    try:
        print("Andocken: Ich fahre zur Startposition vor der Station.", file=sys.stderr, flush=True)
        if not wait_for_action(robot, control.start(lambda: robot.go_to_pose(target))):
            control.check()
            print("Andocken: SDK-Anfahrt fehlgeschlagen.", file=sys.stderr, flush=True)
            return "Ich konnte die Ladestation nicht sicher erreichen."
        time.sleep(0.5)  # Let the latest pose arrive before verifying the approach.
        if robot.is_picked_up or robot.is_falling or robot.is_cliff_detected or not charger.pose.is_comparable(robot.pose):
            return "Ich habe das Andocken abgebrochen."
        rp = robot.pose.position
        heading = robot.pose.rotation.angle_z.radians
        angle_error = abs(math.atan2(math.sin(heading - angle), math.cos(heading - angle)))
        position_error = math.hypot(rp.x - x, rp.y - y)
        print(f"Andocken: Anfahrt Abweichung {position_error:.0f} mm, Winkel {math.degrees(angle_error):.0f} Grad.", file=sys.stderr, flush=True)
        if position_error > 20 or angle_error > math.radians(15):
            return "Ich stehe nicht genau genug vor der Ladestation. Bitte hilf mir."
        print("Andocken: Ich drehe mich und fahre rückwärts auf die Kontakte.", file=sys.stderr, flush=True)
        if not wait_for_action(robot, control.start(lambda: robot.turn_in_place(degrees(180), speed=degrees(45)))):
            control.check()
            return "Ich konnte mich nicht zum Andocken ausrichten."
        time.sleep(0.5)
        if robot.is_picked_up or robot.is_falling or robot.is_cliff_detected or not charger.pose.is_comparable(robot.pose):
            return "Ich habe das Andocken abgebrochen."
        heading = robot.pose.rotation.angle_z.radians
        reverse_error = abs(math.atan2(math.sin(heading - angle - math.pi), math.cos(heading - angle - math.pi)))
        rp = robot.pose.position
        position_error = math.hypot(rp.x - x, rp.y - y)
        print(f"Andocken: Nach Drehung Abweichung {position_error:.0f} mm, Winkel {math.degrees(reverse_error):.0f} Grad.", file=sys.stderr, flush=True)
        if position_error > 25 or reverse_error > math.radians(15):
            return "Ich stehe nicht passend zum Andocken. Bitte hilf mir."
        # Send the reverse command under the same lock used by stop, then poll
        # the charger contacts. No motor command can be issued after stop.
        control.start(lambda: robot.drive_wheel_motors(-30, -30))
        deadline = time.monotonic() + 4
        while time.monotonic() < deadline and not robot.is_on_charger:
            control.check()
            time.sleep(0.1)
        control.check()
        return "Ich bin auf der Ladestation." if robot.is_on_charger else "Ich habe die Ladekontakte nicht erreicht. Bitte hilf mir."
    finally:
        robot.stop_all_motors()


def move_robot(robot, direction, control=None):
    control = control or MotionControl()
    control.check()
    if direction == "dock":
        return dock_robot(robot, control)
    if direction not in {"forward", "backward", "left", "right", "forward_left", "forward_right", "spin", "dance", "song", "lift_down", "stamp", "stretch", "rock", "highfive"}:
        raise ValueError("Unbekannte Bewegungsrichtung")
    if robot.is_on_charger:
        return "Bitte setz mich zuerst neben meine Ladestation auf den Boden."
    if robot.is_picked_up or robot.is_falling:
        return "Bitte setz mich zuerst sicher auf den Boden."
    if robot.is_cliff_detected:
        return "Hier erkenne ich eine Kante. Bitte setz mich an einen sicheren Platz."
    if direction == "dance":
        return dance_and_beatbox(robot, control)
    if direction == "song":
        return sing_childrens_song(robot, control)
    if direction == "highfive":
        return high_five(robot, control)
    if direction == "stamp":
        return gesture_robot(robot, control, "stamp")["message"]
    if direction == "stretch":
        return gesture_robot(robot, control, "stretch")["message"]
    if direction == "rock":
        return rock_robot(robot, control)["message"]
    if direction == "lift_down":
        if getattr(robot, "is_carrying_block", False):
            return "Bitte nimm mir zuerst den Würfel ab."
        action = control.start(lambda: robot.set_lift_height(0.0, max_speed=2.0))
        succeeded = wait_for_action(robot, action, timeout=5)
        control.check()
        return "Meine Gabel ist unten." if succeeded else "Meine Gabel konnte ich nicht absenken."
    from cozmo.util import degrees, distance_mm, speed_mmps
    if direction in {"forward_left", "forward_right"}:
        side = "links" if direction == "forward_left" else "rechts"
        angle = 90 if direction == "forward_left" else -90
        turn = control.start(lambda: robot.turn_in_place(degrees(angle), speed=degrees(45)))
        if not wait_for_action(robot, turn, timeout=15):
            control.check()
            return "Die Drehung hat leider nicht geklappt. Ich bin nicht vorgefahren."
        control.check()
        if robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected:
            return "Ich habe mich gedreht, aber die Weiterfahrt aus Sicherheitsgründen angehalten."
        drive = control.start(lambda: robot.drive_straight(distance_mm(50), speed_mmps(40), should_play_anim=False))
        if not wait_for_action(robot, drive, timeout=15):
            control.check()
            return "Ich habe mich gedreht, aber die Weiterfahrt hat nicht geklappt."
        control.check()
        return f"Ich habe mich nach {side} gedreht und bin ein Stück vorgefahren."
    if direction in {"forward", "backward"}:
        distance = 50 if direction == "forward" else -50
        action = control.start(lambda: robot.drive_straight(distance_mm(distance), speed_mmps(40), should_play_anim=False))
    else:
        angle = 360 if direction == "spin" else (90 if direction == "left" else -90)
        action = control.start(lambda: robot.turn_in_place(degrees(angle), speed=degrees(45)))
    succeeded = wait_for_action(robot, action, timeout=15)
    control.check()
    if not succeeded:
        return "Die Bewegung hat leider nicht geklappt."
    return {"forward": "Ich bin ein Stück vorgefahren.", "backward": "Ich bin ein Stück zurückgefahren.",
            "left": "Ich habe mich nach links gedreht.", "right": "Ich habe mich nach rechts gedreht.",
            "spin": "Ich habe mich im Kreis gedreht."}[direction]


def movement_completed(direction, message):
    """Only unambiguous SDK results allow another planned movement."""
    expected = {
        "forward": "Ich bin ein Stück vorgefahren.",
        "backward": "Ich bin ein Stück zurückgefahren.",
        "left": "Ich habe mich nach links gedreht.",
        "right": "Ich habe mich nach rechts gedreht.",
        "forward_left": "Ich habe mich nach links gedreht und bin ein Stück vorgefahren.",
        "forward_right": "Ich habe mich nach rechts gedreht und bin ein Stück vorgefahren.",
        "spin": "Ich habe mich im Kreis gedreht.",
        "dance": "Das hat Spaß gemacht!",
        "stamp": "Ich habe gestampft.",
        "highfive": "Fist Bump abgeschlossen.",
    }
    return expected.get(direction) == message and direction in expected


def look_after_movement(robot, control, return_angle):
    """Reorient after a requested movement and look toward one visible face."""
    from cozmo.util import degrees

    if not isinstance(return_angle, (int, float)) or not math.isfinite(return_angle) or abs(return_angle) > 180:
        raise ValueError("Ungültiger Rückblickwinkel")

    def safe():
        control.check()
        voltage = robot.battery_voltage
        return not (robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected
                    or voltage is None or voltage < 3.5)

    def run(action):
        try:
            deadline = time.monotonic() + 10
            while action.is_running:
                if not safe() or time.monotonic() >= deadline:
                    action.abort()
                    robot.stop_all_motors()
                    return False
                time.sleep(0.1)
            control.check()
            return safe() and not action.has_failed
        finally:
            if action.is_running:
                try:
                    action.abort()
                finally:
                    robot.stop_all_motors()

    if not safe():
        return {"message": "Ausgelassen: Standort oder Akku erlauben keine Drehung."}
    faces = list(robot.world.visible_faces)
    if len(faces) > 1:
        return {"message": "Ausgelassen: Mehrere Gesichter sind sichtbar."}
    if not faces and abs(return_angle) >= 1:
        print("Rückblick: Ich drehe mich ungefähr in meine vorherige Richtung.", file=sys.stderr, flush=True)
        if not run(control.start(lambda: robot.turn_in_place(degrees(return_angle), speed=degrees(35)))):
            return {"message": "Angehalten oder fehlgeschlagen."}
        # Give the SDK a moment to deliver face observations after the turn.
        time.sleep(0.3)
        if not safe():
            return {"message": "Aus Sicherheitsgründen angehalten."}
        faces = list(robot.world.visible_faces)
    if len(faces) != 1:
        return {"message": "Kein einzelnes Gesicht erkannt."}
    if not safe():
        return {"message": "Aus Sicherheitsgründen ausgelassen."}
    success = run(control.start(lambda: robot.turn_towards_face(faces[0])))
    return {"message": "Ich schaue zur erkannten Person." if success else "Angehalten oder fehlgeschlagen."}


def look_for_person(robot, control):
    """Search a small arc for a face after the wake word interrupted an action."""
    from cozmo.util import degrees

    def safe():
        control.check()
        voltage = robot.battery_voltage
        return not (robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected
                    or getattr(robot, "is_carrying_block", False) or voltage is None or voltage < 3.5)

    def run(start):
        if not safe():
            return False
        try:
            action = control.start(start)
        except (MovementStopped, SDKDisconnected):
            raise
        except Exception as exc:
            print("Gesichtssuche: SDK-Aktion nicht verfügbar (" + type(exc).__name__ + ").", file=sys.stderr, flush=True)
            return False
        try:
            deadline = time.monotonic() + 8
            while action.is_running:
                if not safe() or time.monotonic() >= deadline:
                    return False
                time.sleep(0.1)
            return safe() and not action.has_failed
        finally:
            if action.is_running:
                try:
                    action.abort()
                finally:
                    robot.stop_all_motors()

    if not safe():
        return {"message": "Gesichtssuche ausgelassen: Standort oder Akku erlauben keine Drehung."}
    faces = list(robot.world.visible_faces)
    if len(faces) > 1:
        return {"message": "Mehrere Gesichter sichtbar; ich bleibe stehen."}
    if not faces:
        print("Gesichtssuche: Ich hebe den Kopf …", file=sys.stderr, flush=True)
        if not run(lambda: robot.set_head_angle(degrees(30), max_speed=2.0)):
            return {"message": "Gesichtssuche beim Anheben des Kopfes angehalten."}
        time.sleep(0.3)
    for angle in (0, 30, -60, 30):
        if angle:
            print(f"Gesichtssuche: Drehung um {angle} Grad …", file=sys.stderr, flush=True)
            if not run(lambda: robot.turn_in_place(degrees(angle), speed=degrees(35))):
                return {"message": "Gesichtssuche angehalten oder fehlgeschlagen."}
            time.sleep(0.3)
        if not safe():
            return {"message": "Gesichtssuche aus Sicherheitsgründen angehalten."}
        faces = list(robot.world.visible_faces)
        if len(faces) > 1:
            return {"message": "Mehrere Gesichter sichtbar; ich bleibe stehen."}
        if faces:
            if run(lambda: robot.turn_towards_face(faces[0])):
                return {"message": "Ich schaue zur erkannten Person."}
            return {"message": "Ausrichtung angehalten oder fehlgeschlagen."}
    return {"message": "Ich konnte kein einzelnes Gesicht erkennen."}


def explore_step(robot, control):
    """Perform one short, supervised autonomous action or pause exploration."""
    from cozmo.util import degrees, distance_mm, speed_mmps

    def unsafe_reason():
        control.check()
        voltage = robot.battery_voltage
        if robot.is_on_charger:
            return "charger"
        if robot.is_picked_up or robot.is_falling:
            return "held"
        if getattr(robot, "is_carrying_block", False):
            return "cube"
        if robot.is_cliff_detected:
            return "cliff"
        if not isinstance(voltage, (int, float)) or isinstance(voltage, bool) or not math.isfinite(voltage) or voltage < 3.5:
            return "battery"
        return None

    def paused(reason, message):
        return {"paused": True, "temporary": reason in {"charger", "held", "cube"}, "message": message}

    reason = unsafe_reason()
    if reason:
        return paused(reason, "Ich pausiere das Erkunden. Bitte prüfe meinen Standort und Akku.")
    faces = list(robot.world.visible_faces)
    if len(faces) > 1:
        return {"paused": False, "message": "Ich sehe mehrere Gesichter und bleibe kurz stehen."}
    direction = random.choice(("look", "forward", "left", "right") if faces else ("forward", "left", "right"))
    try:
        if direction == "look":
            print("Erkunden: Ich drehe mich zu einem sichtbaren Gesicht …", file=sys.stderr, flush=True)
            action = control.start(lambda: robot.turn_towards_face(faces[0]))
        elif direction == "forward":
            print("Erkunden: Ich fahre langsam ungefähr 5 cm vor …", file=sys.stderr, flush=True)
            action = control.start(lambda: robot.drive_straight(distance_mm(50), speed_mmps(25), should_play_anim=False))
        else:
            angle = 30 if direction == "left" else -30
            print("Erkunden: Ich drehe mich ein Stück nach " + ("links" if direction == "left" else "rechts") + " …", file=sys.stderr, flush=True)
            action = control.start(lambda: robot.turn_in_place(degrees(angle), speed=degrees(30)))
    except (MovementStopped, SDKDisconnected):
        raise
    except Exception as exc:
        print("Erkunden: SDK-Aktion konnte nicht gestartet werden (" + type(exc).__name__ + ").", file=sys.stderr, flush=True)
        return paused(None, "Ich pausiere das Erkunden, weil die Bewegung nicht gestartet werden konnte.")
    deadline = time.monotonic() + 10
    try:
        while action.is_running:
            reason = unsafe_reason()
            if reason or time.monotonic() >= deadline:
                action.abort()
                robot.stop_all_motors()
                return paused(reason, "Ich habe das Erkunden angehalten.")
            if not faces and list(robot.world.visible_faces):
                action.abort()
                robot.stop_all_motors()
                return {"paused": False, "message": "Ich habe ein Gesicht entdeckt und halte an."}
            time.sleep(0.1)
        control.check()
        reason = unsafe_reason()
        if reason or action.has_failed:
            return paused(reason, "Ich pausiere das Erkunden. Bitte prüfe meinen Standort und Akku.")
        return {"paused": False, "message": "Ich habe mich umgeschaut." if direction == "look" else "Ich erkunde ein bisschen."}
    finally:
        if action.is_running:
            try:
                action.abort()
            finally:
                robot.stop_all_motors()


def high_five(robot, control):
    """Use the SDK fist-bump animations and look for movement of the lift."""
    from cozmo.anim import Triggers

    def safe():
        control.check()
        voltage = robot.battery_voltage
        return not (robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected
                    or getattr(robot, "is_carrying_block", False) or voltage is None or voltage < 3.5)

    def perform(start, timeout, label):
        if not safe():
            print(f"Fist Bump: {label} nicht gestartet; Sicherheitsprüfung fehlgeschlagen.", file=sys.stderr, flush=True)
            return False
        action = control.start(start)
        try:
            deadline = time.monotonic() + timeout
            while action.is_running:
                if not safe():
                    print(f"Fist Bump: {label} wegen unsicherem Zustand abgebrochen.", file=sys.stderr, flush=True)
                    return False
                if time.monotonic() >= deadline:
                    print(f"Fist Bump: {label} nach {timeout} Sekunden abgebrochen (Timeout).", file=sys.stderr, flush=True)
                    return False
                time.sleep(0.1)
            if not safe():
                print(f"Fist Bump: {label} beendet; Sicherheitsprüfung fehlgeschlagen.", file=sys.stderr, flush=True)
                return False
            if action.has_failed:
                reason = getattr(action, "failure_reason", None)
                print(f"Fist Bump: {label} vom SDK als fehlgeschlagen gemeldet" + (f" ({reason})" if reason else "") + ".", file=sys.stderr, flush=True)
                return False
            return True
        finally:
            if action.is_running:
                try:
                    action.abort()
                finally:
                    robot.stop_all_motors()

    if not safe():
        return "High Five ausgelassen: Bitte prüfe Standort, Akku und Würfel."
    def lower_lift():
        if not safe():
            return False
        print("Fist Bump: Gabel wird abgesenkt …", file=sys.stderr, flush=True)
        return perform(lambda: robot.set_lift_height(0.0, max_speed=1.5), 8, "Gabel absenken")

    print("Fist Bump: Einladungsanimation startet …", file=sys.stderr, flush=True)
    animation_started = time.monotonic()
    if not perform(lambda: robot.play_anim_trigger(Triggers.FistBumpRequestOnce, ignore_body_track=True), 12, "Einladung"):
        lower_lift()
        return "Der Fist Bump hat gerade nicht geklappt."
    print(f"Fist Bump: Einladung beendet ({time.monotonic() - animation_started:.1f} s).", file=sys.stderr, flush=True)
    baseline = getattr(robot, "lift_ratio", None)
    if not isinstance(baseline, (int, float)) or not math.isfinite(baseline):
        lower_lift()
        return "Ich kann meine Gabelposition für das High Five gerade nicht auslesen."
    print("Fist Bump: Warte bis zu 8 Sekunden auf eine leichte Gabelbewegung …", file=sys.stderr, flush=True)
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        if not safe():
            return "High Five angehalten: Bitte stell mich sicher ab."
        position = getattr(robot, "lift_ratio", None)
        if isinstance(position, (int, float)) and math.isfinite(position) and abs(position - baseline) >= 0.05:
            print("Fist Bump: Gabelbewegung erkannt; Erfolgsanimation startet …", file=sys.stderr, flush=True)
            if not perform(lambda: robot.play_anim_trigger(Triggers.FistBumpSuccess, ignore_body_track=True), 12, "Erfolgsanimation"):
                lower_lift()
                return "Ich habe eine Gabelbewegung erkannt, aber die High-Five-Animation hat nicht geklappt."
            if not lower_lift():
                return "Fist Bump erkannt, aber meine Gabel konnte ich nicht absenken."
            return "Fist Bump abgeschlossen."
        time.sleep(0.1)
    if not lower_lift():
        return "Meine Gabel konnte ich nicht absenken."
    return "Lass mich nicht hängen! Versuch es noch einmal."


def gesture_robot(robot, control, kind):
    """Make an interruptible expressive gesture with the lift and head."""
    from cozmo.anim import Triggers
    from cozmo.util import degrees

    def unsafe():
        control.check()
        voltage = robot.battery_voltage
        return (robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected
                or getattr(robot, "is_carrying_block", False) or voltage is None or voltage < 3.5)

    def wait(actions, timeout):
        try:
            deadline = time.monotonic() + timeout
            while any(action.is_running for action in actions):
                if unsafe() or time.monotonic() >= deadline:
                    return False
                time.sleep(0.1)
            control.check()
            return not unsafe()
        finally:
            running = [action for action in actions if action.is_running]
            for action in running:
                try:
                    action.abort()
                except ValueError:
                    pass
            if running:
                robot.stop_all_motors()

    if kind == "stamp":
        trigger = Triggers.CodeLabFrustrated
        poses = ((1.0, 25), (0.0, 5), (1.0, 25), (0.0, 5))
        label, success, lift_speed = "Stampfen", "Ich habe gestampft.", 2.0
    elif kind == "stretch":
        trigger = Triggers.CodeLabCurious
        poses = ((0.0, 5), (1.0, 30), (0.3, 15))
        label, success, lift_speed = "Strecken", "Ich habe mich gestreckt.", 0.8
    elif kind == "arm":
        trigger = Triggers.CodeLabCurious
        poses = ((1.0, 20), (0.0, 10))
        label, success, lift_speed = "Gabelbewegung", "Ich habe meine Gabel bewegt.", 1.4
    else:
        raise ValueError("Unbekannte Geste")
    if unsafe():
        return {"message": f"{label} ausgelassen: Bitte prüfe Standort, Akku und Würfel."}
    animation = control.start(lambda: robot.play_anim_trigger(
        trigger, ignore_body_track=True, ignore_head_track=True, ignore_lift_track=True))
    if not wait([animation], 12) or animation.has_failed:
        return {"failed": True, "message": f"{label} angehalten oder fehlgeschlagen."}
    for height, angle in poses:
        if unsafe():
            return {"failed": True, "message": f"{label} angehalten."}
        actions = []
        try:
            lift = control.start(lambda: robot.set_lift_height(height, max_speed=lift_speed))
            actions.append(lift)
            if unsafe():
                return {"failed": True, "message": f"{label} angehalten."}
            head = control.start(lambda: robot.set_head_angle(degrees(angle), in_parallel=True))
            actions.append(head)
            if not wait(actions, 8):
                return {"failed": True, "message": f"{label} angehalten."}
            for action, motion_part in ((lift, "lift"), (head, "head")):
                if not action.has_failed:
                    continue
                control.check()
                if getattr(action, "failure_reason", (None, None))[0] != "tracks_locked" or unsafe():
                    return {"failed": True, "message": f"Kopf oder Gabel konnten bei {label} nicht bewegt werden."}
                if motion_part == "lift":
                    retry = control.start(lambda: robot.set_lift_height(height, max_speed=lift_speed))
                else:
                    retry = control.start(lambda: robot.set_head_angle(degrees(angle)))
                actions.append(retry)
                if not wait([retry], 8) or retry.has_failed:
                    control.check()
                    return {"failed": True, "message": f"Kopf oder Gabel konnten bei {label} nicht bewegt werden."}
        finally:
            running = [action for action in actions if action.is_running]
            for action in running:
                try:
                    action.abort()
                except ValueError:
                    pass
            if running:
                robot.stop_all_motors()
    return {"message": success}


def rock_robot(robot, control):
    """Rock forward and back in four small, interruptible wheel movements."""
    from cozmo.util import distance_mm, speed_mmps

    def unsafe():
        control.check()
        voltage = robot.battery_voltage
        return (robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected
                or getattr(robot, "is_carrying_block", False) or voltage is None or voltage < 3.5)

    if unsafe():
        return {"message": "Wippen ausgelassen: Bitte prüfe Standort, Akku und Würfel."}
    for distance in (10, -10, 10, -10):
        if unsafe():
            return {"failed": True, "message": "Ich habe das Wippen angehalten."}
        action = control.start(lambda: robot.drive_straight(distance_mm(distance), speed_mmps(25), should_play_anim=False))
        try:
            deadline = time.monotonic() + 5
            while action.is_running:
                if unsafe() or time.monotonic() >= deadline:
                    action.abort()
                    robot.stop_all_motors()
                    return {"failed": True, "message": "Ich habe das Wippen angehalten."}
                time.sleep(0.1)
            control.check()
            if unsafe() or action.has_failed:
                return {"failed": True, "message": "Ich habe das Wippen angehalten."}
        finally:
            if action.is_running:
                try:
                    action.abort()
                finally:
                    robot.stop_all_motors()
    return {"message": "Ich habe vor und zurück gewippt."}


def pickup_reaction(robot, control, trigger):
    """Try a face and a spoken complaint without letting either stall the session."""
    face_failed = False
    print("Hochheben: Gesichtsausdruck startet …", file=sys.stderr, flush=True)
    try:
        animation = control.start(lambda: robot.play_anim_trigger(
            trigger, ignore_body_track=True, ignore_head_track=True, ignore_lift_track=True))
        if not wait_for_action(robot, animation, timeout=4):
            face_failed = True
            print("Hochheben: Gesichtsausdruck fehlgeschlagen; versuche den Spruch.", file=sys.stderr, flush=True)
        control.check()
    except (MovementStopped, SDKDisconnected):
        raise
    except Exception as exc:
        face_failed = True
        print("Hochheben: Gesichtsausdruck nicht verfügbar (" + type(exc).__name__ + "); versuche den Spruch.", file=sys.stderr, flush=True)

    control.check()
    phrase = random.choice(("Hey! Setz mich wieder runter!", "What the fuck? Ich bin doch kein Paket!",
                            "He! Meine Ketten gehören auf den Boden!"))
    print("Hochheben: Spruch startet …", file=sys.stderr, flush=True)
    try:
        action = control.start(lambda: robot.say_text(phrase, use_cozmo_voice=True))
        if not wait_for_action(robot, action, timeout=8):
            control.check()
            return {"failed": True, "message": "Der Spruch beim Hochheben hat nicht geklappt."}
        control.check()
    except (MovementStopped, SDKDisconnected):
        raise
    except Exception as exc:
        print("Hochheben: Spruch nicht verfügbar (" + type(exc).__name__ + ").", file=sys.stderr, flush=True)
        return {"failed": True, "message": "Die Reaktion beim Hochheben konnte nicht vollständig ausgeführt werden."}
    return {"failed": False, "message": "Spruch abgeschlossen; Gesichtsausdruck ausgelassen." if face_failed else "Reaktion abgeschlossen."}


def show_interrupted_face(robot):
    """Finish the brief display action before allowing the next SDK action."""
    from PIL import Image, ImageDraw
    from cozmo.oled_face import convert_image_to_screen_data

    image = Image.new("1", (128, 32))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((24, 13, 51, 28), radius=5, fill=1)
    draw.rounded_rectangle((77, 13, 104, 28), radius=5, fill=1)
    draw.line((23, 5, 52, 12), fill=1, width=3)
    draw.line((76, 12, 105, 5), fill=1, width=3)
    action = robot.display_oled_face_image(convert_image_to_screen_data(image), 700, in_parallel=True)
    try:
        action.wait_for_completed(timeout=3)
        return not action.has_failed
    finally:
        if action.is_running:
            action.abort()
            action.wait_for_completed(timeout=3)


def cube_game_wait(robot, control, mode, seconds, since=None):
    """Wait for a random start or a cube tap without moving the robot."""
    if mode not in {'delay', 'tap'} or not isinstance(seconds, (int, float)) or isinstance(seconds, bool) or not 0 < seconds <= 6:
        raise ValueError('Ungültige Spielzeit')
    if mode == 'tap' and (not isinstance(since, (int, float)) or isinstance(since, bool) or not math.isfinite(since)):
        raise ValueError('Ungültiger Spielstart')
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        control.check()
        if mode == 'tap':
            cubes = list(robot.world.connected_light_cubes)
            if not cubes:
                return {'tapped': False, 'message': 'Der Würfel ist nicht mehr verbunden.'}
            if any(isinstance(getattr(cube, 'last_tapped_time', None), (int, float)) and cube.last_tapped_time >= since for cube in cubes):
                return {'tapped': True, 'message': 'Würfelberührung erkannt.'}
        time.sleep(0.05)
    control.check()
    return {'tapped': False, 'message': 'Zeit abgelaufen.' if mode == 'tap' else 'Bereit.'}


def grumble_reaction(robot, control, trigger, wtf=False):
    """Keep a failed facial animation from blocking an idle complaint."""
    face_failed = False
    print("Schimpfen: Gesichtsausdruck startet …", file=sys.stderr, flush=True)
    try:
        animation = control.start(lambda: robot.play_anim_trigger(
            trigger, ignore_body_track=True, ignore_head_track=True, ignore_lift_track=True))
        face_failed = not wait_for_action(robot, animation, timeout=4)
        control.check()
        if face_failed:
            print("Schimpfen: Gesichtsausdruck fehlgeschlagen; versuche den Spruch.", file=sys.stderr, flush=True)
    except (MovementStopped, SDKDisconnected):
        raise
    except Exception as exc:
        face_failed = True
        print("Schimpfen: Gesichtsausdruck nicht verfügbar (" + type(exc).__name__ + "); versuche den Spruch.", file=sys.stderr, flush=True)
    control.check()
    phrase = "What the fuck?" if wtf else random.choice(("Ach, verflixt noch mal!", "So ein Quatsch!", "Mensch, ist das langweilig!", "What the fuck?"))
    print("Schimpfen: Spruch startet …", file=sys.stderr, flush=True)
    try:
        action = control.start(lambda: robot.say_text(phrase, use_cozmo_voice=True))
        succeeded = wait_for_action(robot, action, timeout=8)
        control.check()
    except (MovementStopped, SDKDisconnected):
        raise
    except Exception as exc:
        print("Schimpfen: Spruch nicht verfügbar (" + type(exc).__name__ + ").", file=sys.stderr, flush=True)
        return {"failed": True, "recoverable": True, "message": "Der Spruch beim Schimpfen hat nicht geklappt."}
    if not succeeded:
        return {"failed": True, "recoverable": True, "message": "Der Spruch beim Schimpfen hat nicht geklappt."}
    return {"failed": False, "message": "Spruch abgeschlossen; Gesichtsausdruck ausgelassen." if face_failed else ""}


def idle_step(robot, control, kind):
    """Perform one brief, interruptible idle action."""
    if kind in {"stamp", "stretch", "arm"}:
        return gesture_robot(robot, control, kind)
    if kind == "rock":
        return rock_robot(robot, control)
    from cozmo.anim import Triggers
    from cozmo.util import degrees

    control.check()
    if kind == "nudge":
        if (robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected
                or robot.battery_voltage is None or robot.battery_voltage < 3.5):
            return {"message": "Schubs-Reaktion wegen Lage oder Akku ausgelassen."}
        phrase = random.choice(("Hey, wer schubst denn da?", "Huch! Ich bin doch kein Spielball!",
                                "He! Meine Räder waren gerade gemütlich!"))
        print("Schubs: Cozmo: " + phrase, file=sys.stderr, flush=True)
        action = control.start(lambda: robot.say_text(phrase, play_excited_animation=False, use_cozmo_voice=True))
        if not wait_for_action(robot, action, timeout=8):
            return {"failed": True, "recoverable": True, "message": "Schubs-Reaktion konnte nicht abgespielt werden."}
        control.check()
        return {"message": "Schubs-Reaktion abgeschlossen."}
    if kind == "pickup":
        return pickup_reaction(robot, control, Triggers.CodeLabFrustrated)
    if kind in {"grumble", "wtf"}:
        return grumble_reaction(robot, control, Triggers.CodeLabFrustrated, wtf=(kind == "wtf"))
    elif kind == "hum":
        action = control.start(lambda: robot.say_text("Hm, hm, hmm.", use_cozmo_voice=True))
    elif kind == "comment":
        phrase = random.choice(("Piep! Ich bin noch da!", "Ich übe mein freundlichstes Robotergesicht!",
                                "Hallo? Bin ich hier der einzige Roboter mit Terminen?",
                                "Ich glaube, meine Räder schlafen gleich ein!",
                                "Was für ein ruhiger Tag für einen Roboter."))
        action = control.start(lambda: robot.say_text(phrase, use_cozmo_voice=True))
    elif kind in {"blink", "curious", "happy", "sneeze", "sleep"}:
        if kind == "sleep":
            action = control.start(lambda: robot.play_anim_trigger(
                Triggers.CodeLabSleep, loop_count=3, ignore_body_track=True,
                ignore_head_track=True, ignore_lift_track=True))
        else:
            trigger = getattr(Triggers, {"blink": "CodeLabBlink", "curious": "CodeLabCurious",
                                         "happy": "CodeLabHappy", "sneeze": "CodeLabSneeze"}[kind])
            action = control.start(lambda: robot.play_anim_trigger(
                trigger, ignore_body_track=True, ignore_head_track=True, ignore_lift_track=True))
    elif kind in {"head_up", "head_down"}:
        voltage = robot.battery_voltage
        if (robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected
                or voltage is None or voltage < 3.5):
            return {"message": "Kopfbewegung ausgelassen: Ladestation, Lage oder Akkustand erlauben sie gerade nicht."}
        angle = 20 if kind == "head_up" else 0
        action = control.start(lambda: robot.set_head_angle(degrees(angle)))
    else:
        raise ValueError("Unbekannte Leerlaufaktion")
    try:
        if kind in {"head_up", "head_down"}:
            deadline = time.monotonic() + 8
            while action.is_running:
                control.check()
                if (robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected
                        or robot.battery_voltage is None or robot.battery_voltage < 3.5
                        or time.monotonic() >= deadline):
                    action.abort()
                    robot.stop_all_motors()
                    return {"failed": True, "message": "Ich habe meine Bewegung angehalten."}
                time.sleep(0.1)
            control.check()
            succeeded = not action.has_failed
        else:
            succeeded = wait_for_action(robot, action, timeout=45 if kind == "sleep" else 12)
            control.check()
        return {"failed": not succeeded, "message": "" if succeeded else "Meine kleine Aktion hat nicht geklappt."}
    finally:
        if action.is_running:
            try:
                action.abort()
            finally:
                robot.stop_all_motors()


def sing_childrens_song(robot, control):
    """Play the melody of Alle meine Entchen, moving the lift and head per phrase."""
    from cozmo.song import NoteDurations, NoteTypes, SongNote
    from cozmo.util import degrees

    if getattr(robot, "is_carrying_block", False):
        return "Bitte nimm mir zuerst den Würfel ab."

    # Each phrase is short so movement can follow the melody and stopping remains responsive.
    phrases = (
        (("C2", "Quarter"), ("D2", "Quarter"), ("E2", "Quarter"), ("F2", "Quarter"), ("G2", "Half"), ("G2", "Half")),
        (("A2", "Quarter"), ("A2", "Quarter"), ("A2", "Quarter"), ("A2", "Quarter"), ("G2", "Whole")),
        (("A2", "Quarter"), ("A2", "Quarter"), ("A2", "Quarter"), ("A2", "Quarter"), ("G2", "Whole")),
        (("F2", "Quarter"), ("F2", "Quarter"), ("F2", "Quarter"), ("F2", "Quarter"), ("E2", "Half"), ("E2", "Half")),
        (("D2", "Quarter"), ("D2", "Quarter"), ("D2", "Quarter"), ("D2", "Quarter"), ("C2", "Whole")),
    )

    def safe():
        control.check()
        return not (robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected)

    for index, phrase in enumerate(phrases):
        if not safe():
            return "Ich habe das Lied angehalten. Bitte stell mich sicher auf den Boden."
        notes = [SongNote(getattr(NoteTypes, pitch), getattr(NoteDurations, duration)) for pitch, duration in phrase]
        height = 1.0 if index % 2 == 0 else 0.0
        angle = degrees(30 if index % 2 == 0 else 0)
        actions = []
        try:
            song = control.start(lambda: robot.play_song(notes))
            actions.append(song)
            if not safe():
                return "Ich habe das Lied angehalten. Bitte stell mich sicher auf den Boden."
            lift = control.start(lambda: robot.set_lift_height(height, max_speed=2.0, in_parallel=True))
            actions.append(lift)
            if not safe():
                return "Ich habe das Lied angehalten. Bitte stell mich sicher auf den Boden."
            head = control.start(lambda: robot.set_head_angle(angle, in_parallel=True))
            actions.append(head)
            if not wait_for_action(robot, song, timeout=20):
                control.check()
                if not getattr(getattr(robot, "conn", None), "is_connected", True):
                    raise SDKDisconnected("Die Verbindung zur Cozmo-App wurde getrennt. Bitte iPad und USB prüfen.")
                return "Das Lied konnte ich leider nicht abspielen."
            control.check()
            for action, label in ((lift, "Gabel"), (head, "Kopf")):
                if wait_for_action(robot, action, timeout=5):
                    control.check()
                    continue
                control.check()
                if getattr(action, "failure_reason", (None, None))[0] != "tracks_locked":
                    return f"Beim Lied konnte ich meinen {label} nicht bewegen."
                if not safe():
                    return "Ich habe das Lied angehalten. Bitte stell mich sicher auf den Boden."
                if label == "Gabel":
                    retry = control.start(lambda: robot.set_lift_height(height, max_speed=2.0))
                else:
                    retry = control.start(lambda: robot.set_head_angle(angle))
                actions.append(retry)
                if not wait_for_action(robot, retry, timeout=5):
                    control.check()
                    return f"Beim Lied konnte ich meinen {label} nicht bewegen."
                control.check()
        finally:
            for action in actions:
                if action.is_running:
                    try:
                        action.abort()
                    except ValueError:
                        pass
    return "Das war Alle meine Entchen!"


def dance_and_beatbox(robot, control):
    """Try speech, lift, and turns together; retry locked motion tracks in order."""
    from cozmo.util import degrees
    if getattr(robot, "is_carrying_block", False):
        return "Bitte nimm mir zuerst den Würfel ab."
    def safe():
        control.check()
        return not (robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected)

    def completed(action, label, timeout):
        if wait_for_action(robot, action, timeout=timeout):
            control.check()
            return True
        control.check()
        if not getattr(getattr(robot, "conn", None), "is_connected", True):
            raise SDKDisconnected("Die Verbindung zur Cozmo-App wurde getrennt. Bitte iPad und USB prüfen.")
        code, reason = getattr(action, "failure_reason", (None, None))
        print(f"Tanz: {label} fehlgeschlagen ({code or 'unbekannt'}: {reason or 'kein Grund vom SDK'}).",
              file=sys.stderr, flush=True)
        return False

    for index in range(4):
        if not safe():
            return "Ich habe meinen Tanz angehalten. Bitte stell mich sicher auf den Boden."
        print(f"Tanz: {index + 1}/4 – Beatbox, Gabel und Drehung …", file=sys.stderr, flush=True)
        # Avoid sibilant beat syllables that may resemble the stop word to the microphone.
        actions = []
        try:
            beat = control.start(lambda: robot.say_text("Bumm, bumm, ka, ka!", use_cozmo_voice=True))
            actions.append(beat)
            if not safe():
                return "Ich habe meinen Tanz angehalten. Bitte stell mich sicher auf den Boden."
            height = 1.0 if index % 2 == 0 else 0.0
            lift = control.start(lambda: robot.set_lift_height(height, max_speed=2.0, in_parallel=True))
            actions.append(lift)
            if not safe():
                return "Ich habe meinen Tanz angehalten. Bitte stell mich sicher auf den Boden."
            turn = control.start(lambda: robot.turn_in_place(degrees(90), speed=degrees(45), in_parallel=True))
            actions.append(turn)
            if not completed(beat, "Beatbox", 15):
                return "Meine Beatbox hat leider nicht geklappt."
            retries = []
            for action, label, timeout in ((lift, "Gabel", 5), (turn, "Drehung", 8)):
                if not completed(action, label, timeout):
                    if getattr(action, "failure_reason", (None, None))[0] != "tracks_locked":
                        return f"Bei {label} hat mein Tanz leider nicht geklappt."
                    retries.append(label)
            for label in retries:
                if not safe():
                    return "Ich habe meinen Tanz angehalten. Bitte stell mich sicher auf den Boden."
                print(f"Tanz: Spur belegt; {label} folgt einzeln.", file=sys.stderr, flush=True)
                if label == "Gabel":
                    action = control.start(lambda: robot.set_lift_height(height, max_speed=2.0))
                    timeout = 5
                else:
                    action = control.start(lambda: robot.turn_in_place(degrees(90), speed=degrees(45)))
                    timeout = 8
                actions.append(action)
                if not completed(action, label, timeout):
                    return f"Bei {label} hat mein Tanz leider nicht geklappt."
        finally:
            for action in actions:
                if action.is_running:
                    try:
                        action.abort()
                    except ValueError:
                        pass
    return "Das hat Spaß gemacht!"


def robot_capability(robot, name, value=None):
    if name == "battery":
        voltage = robot.battery_voltage
        if voltage is None:
            return {"message": "Meinen Akkustand kann ich gerade nicht auslesen.", "low": False,
                    "voltage": None, "charging": False, "on_charger": robot.is_on_charger}
        charging = robot.is_charging
        low = voltage < 3.5 and not robot.is_on_charger
        state = " Ich lade gerade." if charging else (" Mein Akku ist niedrig." if low else "")
        return {"message": f"Mein Akku hat {voltage:.1f} Volt.".replace(".", ",", 1) + state, "low": low,
                "voltage": voltage, "charging": charging, "on_charger": robot.is_on_charger}
    if name in {"look", "auto_look", "identify", "enroll", "forget_face"}:
        faces = list(robot.world.visible_faces)
        if not faces and name != "auto_look":
            behavior = None
            observed = None
            try:
                if not (robot.is_on_charger or robot.is_picked_up or robot.is_falling):
                    from cozmo.robot import MAX_HEAD_ANGLE
                    if not robot.is_carrying_block:
                        wait_for_action(robot, robot.set_lift_height(0.0), timeout=5)
                    wait_for_action(robot, robot.set_head_angle(MAX_HEAD_ANGLE), timeout=5)
                if name == "look" and not (robot.is_on_charger or robot.is_picked_up or robot.is_falling or robot.is_cliff_detected):
                    from cozmo.behavior import BehaviorTypes
                    behavior = robot.start_behavior(BehaviorTypes.FindFaces)
                print("Gesichtssuche: Bitte allein und gut beleuchtet vor Cozmos Kamera schauen.", file=sys.stderr, flush=True)
                observed = robot.world.wait_for_observed_face(timeout=10, include_existing=True)
            except asyncio.TimeoutError:
                pass
            finally:
                if behavior is not None:
                    behavior.stop()
            faces = list(robot.world.visible_faces)
            if not faces and observed is not None and observed.time_since_last_seen <= 1:
                faces = [observed]
        if len(faces) != 1:
            return {"message": "Ich sehe kein einzelnes Gesicht. Bitte geh allein und gut beleuchtet nah vor meine Kamera."}
        face = faces[0]
        if name == "identify":
            return {"message": f"Ich glaube, du bist {face.name}." if face.name else "Ich sehe dich, kenne deinen Namen aber noch nicht.", "name": face.name or None}
        if name == "forget_face":
            if not face.name:
                return {"message": "Für dieses Gesicht habe ich keinen Namen gespeichert."}
            face.erase_enrolled_face()
            return {"message": "Ich habe das Löschen deines Gesichts veranlasst."}
        if name == "enroll":
            if not isinstance(value, str) or not value.isascii() or not value.isalpha() or len(value) > 24:
                return {"message": "Bitte nenne einen einfachen Namen aus Buchstaben."}
            if face.name:
                return {"message": f"Ich kenne dieses Gesicht bereits als {face.name}."}
            behavior = face.name_face(value)
            try:
                behavior.wait_for_completed(timeout=35)
            except asyncio.TimeoutError:
                behavior.stop()
                return {"message": "Das Einlernen hat zu lange gedauert. Bitte versuch es erneut."}
            for _ in range(10):
                if any(f.name.lower() == value.lower() for f in robot.world.visible_faces):
                    return {"message": f"Ich habe dein Gesicht als {value} gelernt."}
                time.sleep(0.2)
            return {"message": "Ich konnte das Einlernen noch nicht bestätigen. Bitte frag mich, wer du bist."}
        if robot.is_on_charger:
            return {"message": "Ich sehe dich. Auf der Ladestation kann ich mich nicht drehen.", "looked": False, "name": face.name or None}
        if robot.is_picked_up or robot.is_falling or robot.is_cliff_detected:
            return {"message": "Bitte stell mich sicher auf den Boden.", "looked": False}
        action = robot.turn_towards_face(face)
        looked = wait_for_action(robot, action, timeout=8)
        return {"message": "Ich schaue dich an." if looked else "Ich konnte mich nicht zu dir drehen.", "looked": looked, "name": face.name or None}
    if name == "cube_status":
        return {"count": len(list(robot.world.connected_light_cubes))}
    if name in {"cubes_on", "cubes_off"}:
        from cozmo import lights
        cubes = list(robot.world.connected_light_cubes)
        if not cubes:
            return {"message": "Ich habe keine verbundenen Würfel. Bitte prüfe ihre Batterien."}
        for cube in cubes:
            cube.set_lights(lights.blue_light if name == "cubes_on" else lights.off_light)
        return {"message": "Meine Würfel leuchten." if name == "cubes_on" else "Meine Würfel sind aus."}
    if name in {"happy", "curious"}:
        from cozmo.anim import Triggers
        trigger = Triggers.CodeLabHappy if name == "happy" else Triggers.CodeLabSurprise
        lock_motors = robot.is_on_charger or robot.is_picked_up or robot.is_falling
        action = robot.play_anim_trigger(trigger, ignore_body_track=True,
                                         ignore_head_track=lock_motors,
                                         ignore_lift_track=lock_motors)
        return {"message": ("Juhu!" if name == "happy" else "Ich bin neugierig!") if wait_for_action(robot, action, timeout=20) else "Das hat gerade nicht geklappt."}
    if name == "vision":
        from cozmo.world import EvtNewCameraImage
        original_stream = robot.camera.image_stream_enabled
        try:
            robot.camera.image_stream_enabled = True
            event = robot.world.wait_for(EvtNewCameraImage, timeout=10)
            image = event.image.raw_image
            buffer = io.BytesIO()
            image.convert("RGB").save(buffer, format="JPEG", quality=85)
            return {"image": base64.b64encode(buffer.getvalue()).decode("ascii")}
        except asyncio.TimeoutError:
            return {"message": "Ich bekomme gerade kein Kamerabild."}
        finally:
            robot.camera.image_stream_enabled = original_stream
    raise ValueError("Unbekannte Funktion")


def serve(robot):
    thinking_action = None
    listening_head_action = None
    requests = queue.Queue()
    speech_lock = threading.Lock()
    speech_state = {"active": False, "action": None, "interrupted": False, "motion": None,
                    "pending_explore": None, "pending_idle_kind": None,
                    "pickup_interrupted": False, "idle_kind": None}
    pickup_monitor = PickupMonitor()
    nudge_monitor = NudgeMonitor()
    person_monitor = PersonMonitor()
    face_warning = False
    pickup_shutdown = threading.Event()
    native_reactions = NativeReactions(robot)

    def on_robot_state(evt, **kwargs):
        nudge_monitor.observe(robot)

    try:
        from cozmo.robot import EvtRobotStateUpdated
        robot.add_event_handler(EvtRobotStateUpdated, on_robot_state)
        print("Schubs-Erkennung: Beschleunigungssensor aktiv während des Wartens.", file=sys.stderr, flush=True)
    except Exception as exc:
        print("Schubs-Erkennung nicht verfügbar: " + type(exc).__name__ + ".", file=sys.stderr, flush=True)

    def watch_pickup():
        warned = False
        reaction_warned = False
        while not pickup_shutdown.wait(0.2):
            try:
                native_reactions.stop_if_unsafe()
            except Exception as exc:
                if not reaction_warned:
                    print("Umweltreaktionen konnten nicht sicher angehalten werden: " + type(exc).__name__, file=sys.stderr, flush=True)
                    reaction_warned = True
            try:
                newly_picked = pickup_monitor.update(bool(getattr(robot, "is_picked_up", False)),
                                                     bool(getattr(robot, "is_falling", False)))
                if not newly_picked:
                    continue
                with speech_lock:
                    if ((speech_state["active"] and speech_state["idle_kind"] == "pickup") or
                            (not speech_state["active"] and speech_state["pending_idle_kind"] == "pickup")):
                        # The pickup reaction uses face and voice only; repeated sensor changes
                        # while it is being held must not cancel the reaction itself.
                        continue
                    motion = speech_state["motion"] if speech_state["active"] else speech_state["pending_explore"]
                    if motion is not None:
                        speech_state["pickup_interrupted"] = True
                        if speech_state["active"]:
                            speech_state["interrupted"] = True
                        motion.mark_stopped()
                if motion is not None:
                    motion.stop(robot)
            except Exception as exc:
                if not warned:
                    print("Hochhebeerkennung fehlgeschlagen: " + type(exc).__name__, file=sys.stderr, flush=True)
                    warned = True

    def read_requests():
        for line in sys.stdin:
            try:
                request = json.loads(line)
            except (TypeError, ValueError):
                requests.put(line)
                continue
            if not isinstance(request, dict):
                requests.put(line)
                continue
            if request.get("type") != "interrupt":
                if request.get("type") in {"explore", "idle", "look_after_move", "look_wake", "game_wait"}:
                    with speech_lock:
                        speech_state["pending_explore"] = MotionControl()
                        speech_state["pending_idle_kind"] = request.get("kind") if request.get("type") == "idle" else None
                requests.put(line)
                continue
            with speech_lock:
                action = speech_state["action"] if speech_state["active"] else None
                motion = speech_state["motion"] if speech_state["active"] else speech_state["pending_explore"]
                if speech_state["active"]:
                    speech_state["interrupted"] = True
                if motion is not None:
                    motion.mark_stopped()
            if motion is not None:
                try:
                    motion.stop(robot)
                except Exception as exc:
                    print("Bewegungsstopp fehlgeschlagen: " + type(exc).__name__, file=sys.stderr, flush=True)
            elif action is not None:
                try:
                    if action.is_running:
                        action.abort()
                except Exception as exc:
                    print("Sprachunterbrechung fehlgeschlagen: " + type(exc).__name__, file=sys.stderr, flush=True)
        requests.put(None)

    threading.Thread(target=read_requests, daemon=True).start()
    pickup_thread = threading.Thread(target=watch_pickup, daemon=True)
    pickup_thread.start()
    send({"status": "ready"})
    while True:
        line = requests.get()
        if line is None:
            break
        try:
            request = json.loads(line)
            if request.get("type") == "close":
                break
            if request.get("type") == "pickup_poll":
                nudge_monitor.arm(bool(request.get("watch_nudges")))
                person = False
                if request.get("watch_faces"):
                    try:
                        person = person_monitor.observe(next(iter(robot.world.visible_faces), None) is not None)
                        face_warning = False
                    except Exception as exc:
                        if not face_warning:
                            print("Gesichtserkennung nicht verfügbar: " + type(exc).__name__ + ".", file=sys.stderr, flush=True)
                            face_warning = True
                response = {"ok": True, "pickup": pickup_monitor.take(), "person": person}
                if request.get("watch_nudges"):
                    response["nudge"] = nudge_monitor.take()
                send(response)
                continue
            if request.get("type") in {"reactions_start", "freeplay_start"}:
                freeplay = request.get("type") == "freeplay_start"
                enabled = native_reactions.start(freeplay=freeplay)
                label = "Freeplay" if freeplay else "Umweltreaktionen"
                reason = native_reactions.unsafe_reason(freeplay=freeplay) if not enabled else None
                print(label + ": " + ("aktiv." if enabled else "pausiert (" + (reason or "Zustand geändert") + ")."), file=sys.stderr, flush=True)
                send({"ok": True, "enabled": enabled})
                continue
            if request.get("type") == "reactions_stop":
                native_reactions.stop()
                send({"ok": True})
                continue
            if request.get("type") in {"move", "explore", "idle", "look_after_move", "look_wake", "game_wait"}:
                with speech_lock:
                    motion = speech_state["pending_explore"] if request.get("type") in {"explore", "idle", "look_after_move", "look_wake", "game_wait"} else MotionControl()
                    if request.get("type") in {"explore", "idle", "look_after_move", "look_wake", "game_wait"}:
                        speech_state["pending_explore"] = None
                        speech_state["pending_idle_kind"] = None
                    was_pending_pickup = speech_state["pickup_interrupted"] and motion.stopped.is_set()
                    speech_state.update(active=True, action=None, interrupted=False, motion=motion,
                                        pickup_interrupted=was_pending_pickup,
                                        idle_kind=request.get("kind") if request.get("type") == "idle" else None)
                try:
                    try:
                        if request.get("type") == "explore":
                            result = explore_step(robot, motion)
                            message = result["message"]
                        elif request.get("type") == "idle":
                            result = idle_step(robot, motion, request.get("kind"))
                            message = result["message"]
                        elif request.get("type") == "look_after_move":
                            result = look_after_movement(robot, motion, request.get("return_angle"))
                            message = result["message"]
                        elif request.get("type") == "look_wake":
                            result = look_for_person(robot, motion)
                            message = result["message"]
                        elif request.get("type") == "game_wait":
                            result = cube_game_wait(robot, motion, request.get("mode"), request.get("seconds"), request.get("since"))
                            message = result["message"]
                        else:
                            result = {}
                            message = move_robot(robot, request.get("direction"), motion)
                    except MovementStopped:
                        result = {}
                        message = "Angehalten."
                    except (TimeoutError, asyncio.TimeoutError):
                        if request.get("type") != "idle":
                            raise
                        print("Leerlauf: SDK-Aktion hat zu lange gedauert und wurde beendet.", file=sys.stderr, flush=True)
                        result = {"failed": True, "recoverable": True}
                        message = "Meine Leerlaufaktion hat zu lange gedauert."
                    with speech_lock:
                        was_interrupted = motion.stopped.is_set()
                        pickup_interrupted = speech_state["pickup_interrupted"]
                        speech_state.update(active=False, motion=None)
                    if was_interrupted:
                        message = "Angehalten."
                    if request.get("type") == "move":
                        result["completed"] = not was_interrupted and movement_completed(request.get("direction"), message)
                    if was_interrupted and pickup_interrupted:
                        result["interrupt_reason"] = "pickup"
                    send({"ok": True, **result, "message": message, "interrupted": was_interrupted})
                finally:
                    with speech_lock:
                        speech_state.update(active=False, motion=None, pickup_interrupted=False, idle_kind=None)
                continue
            if request.get("type") == "capability":
                response = robot_capability(robot, request.get("name"), request.get("value"))
                send({"ok": True, **response})
                continue
            if request.get("type") == "interrupted_face":
                try:
                    shown = show_interrupted_face(robot)
                    send({"ok": True, "shown": shown})
                except Exception as exc:
                    print("Unterbrechungsgesicht nicht verfügbar: " + type(exc).__name__ + ".", file=sys.stderr, flush=True)
                    send({"ok": True, "shown": False})
                continue
            if request.get("type") == "listening_cue":
                action = None
                played = False
                try:
                    from cozmo.song import NoteDurations, NoteTypes, SongNote
                    notes = [SongNote(NoteTypes.G2, NoteDurations.Quarter),
                             SongNote(NoteTypes.C3, NoteDurations.Quarter)]
                    action = robot.play_song(notes, in_parallel=True)
                    action.wait_for_completed(timeout=4)
                    played = not action.has_failed
                except Exception as exc:
                    print("Hörsignal von Cozmo fehlgeschlagen: " + type(exc).__name__ + ".", file=sys.stderr, flush=True)
                finally:
                    if action is not None and action.is_running:
                        try:
                            action.abort()
                        except ValueError:
                            pass
                send({"ok": True, "played": played})
                continue
            if request.get("type") in {"thinking_start", "listening_start"}:
                from PIL import Image, ImageDraw
                from cozmo.oled_face import convert_image_to_screen_data
                image = Image.new("1", (128, 32))
                draw = ImageDraw.Draw(image)
                if request["type"] == "thinking_start":
                    # Raised eyebrows suggest concentration.
                    draw.rounded_rectangle((22, 12, 49, 28), radius=5, fill=1)
                    draw.rounded_rectangle((78, 9, 105, 25), radius=5, fill=1)
                    draw.line((22, 8, 48, 6), fill=1, width=2)
                    draw.line((79, 3, 104, 5), fill=1, width=2)
                else:
                    # Open eyes and little sound waves indicate active listening.
                    draw.rounded_rectangle((27, 8, 54, 27), radius=6, fill=1)
                    draw.rounded_rectangle((74, 8, 101, 27), radius=6, fill=1)
                    draw.arc((8, 9, 20, 25), 270, 90, fill=1, width=2)
                    draw.arc((108, 9, 120, 25), 90, 270, fill=1, width=2)
                thinking_action = robot.display_oled_face_image(convert_image_to_screen_data(image), 30000)
                if request["type"] == "listening_start" and not (robot.is_on_charger or robot.is_picked_up or robot.is_falling):
                    from cozmo.util import degrees
                    listening_head_action = robot.set_head_angle(degrees(30), in_parallel=True)
                send({"ok": True})
                continue
            if request.get("type") in {"thinking_stop", "listening_stop"}:
                if thinking_action is not None and thinking_action.is_running:
                    thinking_action.abort()
                    thinking_action.wait_for_completed(timeout=5)
                thinking_action = None
                if request["type"] == "listening_stop" and listening_head_action is not None:
                    if listening_head_action.is_running:
                        try:
                            listening_head_action.wait_for_completed(timeout=3)
                        except asyncio.TimeoutError:
                            if listening_head_action.is_running:
                                listening_head_action.abort()
                    listening_head_action = None
                send({"ok": True})
                continue
            if request.get("type") != "say" or not isinstance(request.get("text"), str):
                send({"ok": False, "error": "Unbekannter SDK-Befehl."})
                continue
            expression = request.get("expression")
            if expression is not None and expression not in {"talk", "happy", "curious", "thoughtful"}:
                raise ValueError("Unbekannte Sprechgestik")
            speech_motion = MotionControl() if expression else None
            with speech_lock:
                speech_state.update(active=True, action=None, interrupted=False, motion=speech_motion, pickup_interrupted=False)
            try:
                delay = request.get("delay", 0)
                if not isinstance(delay, (int, float)) or not 0 <= delay <= 2:
                    raise ValueError("Ungültige Sprechpause")
                deadline = time.monotonic() + delay
                while time.monotonic() < deadline:
                    with speech_lock:
                        if speech_state["interrupted"]:
                            break
                    time.sleep(min(0.05, max(0, deadline - time.monotonic())))
                for segment in split_text(speech_text(request["text"])):
                    with speech_lock:
                        if speech_state["interrupted"]:
                            break
                        # Slightly slower speech improves intelligibility while keeping Cozmo's voice.
                        action = robot.say_text(segment, use_cozmo_voice=True, duration_scalar=1.12)
                        speech_state["action"] = action
                    gestures_done = threading.Event()
                    gesture_thread = None
                    if speech_motion:
                        gesture_thread = threading.Thread(target=gesture_during_speech,
                                                          args=(robot, speech_motion, gestures_done, expression), daemon=True)
                        gesture_thread.start()
                    try:
                        action.wait_for_completed(timeout=60)
                    finally:
                        gestures_done.set()
                        if gesture_thread:
                            gesture_thread.join(timeout=3)
                            if gesture_thread.is_alive():
                                speech_motion.stop(robot)
                                raise RuntimeError("Sprechgestik konnte nicht rechtzeitig beendet werden.")
                    with speech_lock:
                        speech_state["action"] = None
                        interrupted = speech_state["interrupted"]
                    if interrupted:
                        break
                    if action.has_failed:
                        raise RuntimeError("Cozmo konnte die Sprachausgabe nicht ausführen.")
                with speech_lock:
                    interrupted = speech_state["interrupted"]
                    pickup_interrupted = speech_state["pickup_interrupted"]
                response = {"ok": True, "interrupted": interrupted}
                if interrupted and pickup_interrupted:
                    response["interrupt_reason"] = "pickup"
                send(response)
            finally:
                with speech_lock:
                    speech_state.update(active=False, action=None, motion=None, pickup_interrupted=False)
        except SDKDisconnected as exc:
            send({"ok": False, "error": str(exc)})
        except Exception as exc:
            send({"ok": False, "error": "SDK-Befehl fehlgeschlagen: " + type(exc).__name__})
    pickup_shutdown.set()
    pickup_thread.join(timeout=1)
    native_reactions.stop()


def main():
    # Keep SDK log messages off the machine-readable protocol stream.
    with contextlib.redirect_stdout(sys.stderr):
        import cozmo
        cozmo.robot.Robot.drive_off_charger_on_connect = False
        cozmo.run_program(serve)


if __name__ == "__main__":
    from .terminal_log import TimestampStream

    sys.stderr = TimestampStream(sys.stderr)
    main()
