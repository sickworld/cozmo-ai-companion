"""Run the official Cozmo SDK in its own Python environment over a JSON pipe."""

import contextlib
import asyncio
import base64
import io
import json
import math
import queue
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
    if direction not in {"forward", "backward", "left", "right", "spin", "dance", "song", "lift_down"}:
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
    if direction == "lift_down":
        if getattr(robot, "is_carrying_block", False):
            return "Bitte nimm mir zuerst den Würfel ab."
        action = control.start(lambda: robot.set_lift_height(0.0, max_speed=2.0))
        succeeded = wait_for_action(robot, action, timeout=5)
        control.check()
        return "Meine Gabel ist unten." if succeeded else "Meine Gabel konnte ich nicht absenken."
    from cozmo.util import degrees, distance_mm, speed_mmps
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
            return {"message": "Meinen Akkustand kann ich gerade nicht auslesen.", "low": False}
        charging = robot.is_charging
        low = voltage < 3.5 and not robot.is_on_charger
        state = " Ich lade gerade." if charging else (" Mein Akku ist niedrig." if low else "")
        return {"message": f"Mein Akku hat {voltage:.1f} Volt.".replace(".", ",", 1) + state, "low": low}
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
            return {"message": f"Ich glaube, du bist {face.name}." if face.name else "Ich sehe dich, kenne deinen Namen aber noch nicht."}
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
    speech_state = {"active": False, "action": None, "interrupted": False, "motion": None}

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
                requests.put(line)
                continue
            with speech_lock:
                action = speech_state["action"] if speech_state["active"] else None
                motion = speech_state["motion"] if speech_state["active"] else None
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
    send({"status": "ready"})
    while True:
        line = requests.get()
        if line is None:
            break
        try:
            request = json.loads(line)
            if request.get("type") == "close":
                break
            if request.get("type") == "move":
                motion = MotionControl()
                with speech_lock:
                    speech_state.update(active=True, action=None, interrupted=False, motion=motion)
                try:
                    try:
                        message = move_robot(robot, request.get("direction"), motion)
                    except MovementStopped:
                        message = "Angehalten."
                    with speech_lock:
                        was_interrupted = motion.stopped.is_set()
                        speech_state.update(active=False, motion=None)
                    if was_interrupted:
                        message = "Angehalten."
                    send({"ok": True, "message": message, "interrupted": was_interrupted})
                finally:
                    with speech_lock:
                        speech_state.update(active=False, motion=None)
                continue
            if request.get("type") == "capability":
                response = robot_capability(robot, request.get("name"), request.get("value"))
                send({"ok": True, **response})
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
            with speech_lock:
                speech_state.update(active=True, action=None, interrupted=False, motion=None)
            try:
                for segment in split_text(speech_text(request["text"])):
                    with speech_lock:
                        if speech_state["interrupted"]:
                            break
                        # Slightly slower speech improves intelligibility while keeping Cozmo's voice.
                        action = robot.say_text(segment, use_cozmo_voice=True, duration_scalar=1.12)
                        speech_state["action"] = action
                    action.wait_for_completed(timeout=60)
                    with speech_lock:
                        speech_state["action"] = None
                        interrupted = speech_state["interrupted"]
                    if interrupted:
                        break
                    if action.has_failed:
                        raise RuntimeError("Cozmo konnte die Sprachausgabe nicht ausführen.")
                with speech_lock:
                    interrupted = speech_state["interrupted"]
                send({"ok": True, "interrupted": interrupted})
            finally:
                with speech_lock:
                    speech_state.update(active=False, action=None)
        except SDKDisconnected as exc:
            send({"ok": False, "error": str(exc)})
        except Exception as exc:
            send({"ok": False, "error": "SDK-Befehl fehlgeschlagen: " + type(exc).__name__})


def main():
    # Keep SDK log messages off the machine-readable protocol stream.
    with contextlib.redirect_stdout(sys.stderr):
        import cozmo
        cozmo.robot.Robot.drive_off_charger_on_connect = False
        cozmo.run_program(serve)


if __name__ == "__main__":
    main()
