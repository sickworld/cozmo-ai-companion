"""Run a text conversation using a simulated or physical Cozmo."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
import math
import re
import random
import sys
import threading
import time

from .conversation import DemoConversation, openai_conversation
from .commands import capability_command, enrollment_name_reply
from .games import game_intent, run_game
from .hue import flash_light, handle_hue, handle_scene, hue_intent, scene_intent
from .local_info import local_info
from .movement import movement_command
from .memory import Memory
from .motion_intent import interpret_motion, needs_motion_model
from .personality import Personality
from .robot import ConsoleRobot, connect_robot
from .routines import routine_intent, run_routine
from .sdk_robot import connect_sdk
from .settings import setting
from .timers import TimerDue, Timers, timer_intent, timer_message
from .voice import NoSpeechDetected, transcribe, transcribe_recording
from .weather import air_intent, handle_air, handle_weather, weather_intent
from .wakeword import ExplorationStopped, IdleTick, PersonDetected, PickupDetected, WakeListener, strip_wake

IDLE_ACTION_LABELS = {
    "hum": "summen",
    "blink": "blinzeln",
    "curious": "neugierig schauen",
    "happy": "fröhlich schauen",
    "sneeze": "niesen",
    "head_up": "Kopf anheben",
    "head_down": "Kopf senken",
    "grumble": "schimpfen",
    "comment": "einen Spruch sagen",
    "stamp": "stampfen",
    "stretch": "sich strecken",
    "arm": "Gabel bewegen",
    "rock": "vor und zurück wippen",
    "sleep": "ein Schläfchen halten",
}

MOVEMENT_LABELS = {
    "forward": "vorwärts fahren", "backward": "rückwärts fahren", "left": "nach links drehen",
    "right": "nach rechts drehen", "forward_left": "nach links fahren", "forward_right": "nach rechts fahren",
    "spin": "im Kreis drehen", "dance": "tanzen", "song": "Kinderlied spielen",
    "lift_down": "Gabel senken", "stamp": "stampfen", "stretch": "sich strecken",
    "rock": "vor und zurück wippen", "highfive": "Fist Bump", "dock": "zur Ladestation fahren",
}

RETURNABLE_MOVEMENTS = {
    "forward": 0, "backward": 0, "left": 90, "right": -90,
    "forward_left": 90, "forward_right": -90, "spin": 360, "dance": 360,
}


class FreeplayTick(Exception):
    """Freeplay listening reached its periodic battery check."""


class NudgeDetected(Exception):
    """A possible nudge occurred while waiting for the wake phrase."""


def return_angle_for(actions):
    """Approximate the reverse of the commanded turns, within half a rotation."""
    heading = sum(RETURNABLE_MOVEMENTS[action] for action in actions)
    return (-heading + 180) % 360 - 180


class BatteryTracker:
    """Keep the highest sampled voltage for this process only."""

    def __init__(self):
        self.highest = None

    def observe(self, battery):
        voltage = battery.get("voltage")
        if isinstance(voltage, (int, float)) and not isinstance(voltage, bool) and math.isfinite(voltage) and voltage > 0:
            self.highest = voltage if self.highest is None else max(self.highest, voltage)
            return voltage
        return None

    def log(self, battery):
        voltage = self.observe(battery)
        maximum = f"{self.highest:.2f} V".replace(".", ",") if self.highest is not None else "noch kein Messwert"
        if voltage is None:
            print(f"Akku: Messwert nicht verfügbar (höchster Messwert seit Start: {maximum}).", flush=True)
            return
        state = "lädt" if battery.get("charging") else ("auf Ladestation" if battery.get("on_charger") else "nicht auf Ladestation")
        if battery.get("low"):
            state += ", niedrig"
        current = f"{voltage:.2f}".replace(".", ",")
        print(f"Akku: {current} V ({state}); höchster Messwert seit Start: {maximum}.", flush=True)


def joke_requested(text, previous_joke=False):
    """Recognize requests for a joke and short follow-ups in the same conversation."""
    text = text.lower().strip(" .!?")
    if re.search(r"\b(?:kein(?:en|e|em|er|es)?|nicht|ohne)\b", text):
        return False
    if previous_joke and re.fullmatch(r"(?:ja[, ]+)?(?:bitte\s+)?(?:noch\s+)?(?:einen|einen\s+weiteren|mehr)(?:\s+bitte)?", text):
        return True
    return bool(re.search(r"\bwitz(?:e|en)?\b", text) and
                re.search(r"\b(?:erzähl(?:e|st)?|sag(?:e|st)?|mach(?:e|st)?|kenn(?:st|e)?|hast|will|möchte|noch)\b", text))


def choose_idle_action(exploring, idling, previous_idle, idle_intervals, quiet_intervals):
    if exploring and (not idling or random.random() < 0.5):
        return "explore"
    if not idling:
        return None
    options = [kind for kind in ("hum", "blink", "curious", "happy", "sneeze", "head_up", "head_down", "stamp", "stretch", "arm", "rock") if kind != previous_idle]
    if idle_intervals + 1 >= 5 and previous_idle != "grumble":
        options.append("grumble")
    if idle_intervals + 1 >= 5 and previous_idle != "comment":
        options.append("comment")
    if quiet_intervals + 1 >= 16 and previous_idle != "sleep":
        options.extend(["sleep"] * 3)
    return random.choice(options)


def choose_idle_wait():
    """Mix short pauses with occasional longer rests for a less regular rhythm."""
    roll = random.random()
    bounds = (3, 5) if roll < 0.25 else (5, 10) if roll < 0.85 else (10, 16)
    return random.uniform(*bounds)


def acknowledge_interrupted_action(robot):
    """Acknowledge wake, then look for the person before reopening conversation."""
    if not hasattr(robot, "look_for_person"):
        robot.say_acknowledgement("Ja? Sag mir bitte noch einmal, was du möchtest.")
        return None
    robot.say_acknowledgement("Ja?")
    print("Gesichtssuche: Ich schaue nach dir …", flush=True)
    result = robot.look_for_person()
    if result.get("interrupted"):
        print("Gesichtssuche: unterbrochen.", flush=True)
        return result.get("interrupt_reason") or "stop"
    print("Gesichtssuche: " + result.get("message", "abgeschlossen."), flush=True)
    robot.say_acknowledgement("Sag mir bitte noch einmal, was du möchtest.")
    return None


def transcribe_wake(client, recording, robot):
    """Overlap a likely wake-only acknowledgement with full transcription."""
    def recognize():
        started = time.monotonic()
        text = strip_wake(transcribe_recording(client, recording))
        return text, time.monotonic() - started

    if not getattr(recording, "wake_only_likely", False):
        text, elapsed = recognize()
        return text, elapsed, False, False
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(recognize)
        print("Aktivierung: Bestätigung und Spracherkennung laufen parallel …", flush=True)
        started = time.monotonic()
        interrupted = bool(getattr(robot, "say_acknowledgement", robot.say)("Ja?"))
        print(f"Aktivierung: Antwort beendet ({time.monotonic() - started:.1f} s).", flush=True)
        text, elapsed = future.result()
    return text, elapsed, True, interrupted


def react_to_interrupted_speech(robot, reason):
    if reason not in {"wake", "stop"} or not hasattr(robot, "interruption_reaction"):
        return
    print("Unterbrechung: Cozmo schaut kurz verärgert …", flush=True)
    if not robot.interruption_reaction():
        print("Unterbrechungsgesicht konnte nicht angezeigt werden.", flush=True)


def listen_for_wake(listener, robot, seconds, exploring=False, idling=False, planned_action=None, pause_seconds=None, on_wait_check=None):
    """Show feedback without blocking the microphone stream."""
    thread = None
    errors = []
    poll_stop = threading.Event()
    poll_thread = None
    native_started = False
    freeplay_started = False

    def on_wake():
        nonlocal thread
        if not hasattr(robot, "listening_start"):
            return

        def show():
            try:
                if native_started:
                    robot.reactions_stop()
                robot.listening_start()
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=show, daemon=True)
        thread.start()

    try:
        if exploring and hasattr(robot, "freeplay_start") and hasattr(robot, "reactions_stop"):
            freeplay_started = native_started = bool(robot.freeplay_start())
        elif idling and hasattr(robot, "reactions_start") and hasattr(robot, "reactions_stop"):
            native_started = bool(robot.reactions_start())
        options = {"on_wake": on_wake, "idle_seconds": pause_seconds if pause_seconds is not None else 60 if freeplay_started else choose_idle_wait() if exploring or idling else (60 if hasattr(robot, "capability") else None)}
        if hasattr(robot, "poll_pickup") and hasattr(robot, "take_pickup_event"):
            if hasattr(robot, "watch_faces"):
                robot.watch_faces(idling and not freeplay_started)
            if hasattr(robot, "watch_nudges"):
                robot.watch_nudges(idling)
            def poll():
                while not poll_stop.wait(0.5):
                    try:
                        robot.poll_pickup()
                    except Exception as exc:
                        print("Hochhebeerkennung nicht verfügbar: " + type(exc).__name__, file=sys.stderr, flush=True)
                        return

            def check_pickup():
                if robot.take_pickup_event() and idling:
                    raise PickupDetected()
                if idling and hasattr(robot, "take_nudge_event") and robot.take_nudge_event():
                    raise NudgeDetected()
                if idling and not freeplay_started and hasattr(robot, "take_face_event") and robot.take_face_event():
                    raise PersonDetected()
                if on_wait_check:
                    on_wait_check()

            poll_thread = threading.Thread(target=poll, daemon=True)
            poll_thread.start()
            options["on_idle_check"] = check_pickup
        elif on_wait_check:
            options["on_idle_check"] = on_wait_check
        if pause_seconds is not None:
            options["stop_exploration"] = True
            print(f"Leerlauf: Kurze Pause; erneuter Start frühestens in {math.ceil(pause_seconds)} Sekunden.", flush=True)
        elif exploring or idling:
            options["stop_exploration"] = True
            label = "erkunden" if planned_action == "explore" else IDLE_ACTION_LABELS.get(planned_action)
            if freeplay_started:
                print("Freeplay: Cozmo entscheidet selbst; Akkuprüfung in etwa 60 Sekunden.", flush=True)
            elif label:
                print(f"Leerlauf: Geplant: {label} nach etwa {round(options['idle_seconds'])} Sekunden ohne Ansprache; Zustand wird vorher geprüft.", flush=True)
            else:
                print(f"Leerlauf: Warte auf 'Hallo Cozmo'; nächste Aktion nach etwa {round(options['idle_seconds'])} Sekunden ohne Ansprache.", flush=True)
        elif hasattr(robot, "idle_step"):
            print("Leerlauf: Eigenständige Aktionen sind aus; sag 'Hey Cozmo, sei wieder lebendig'.", flush=True)
        try:
            recording = listener.listen(seconds, **options)
        except IdleTick:
            if freeplay_started:
                raise FreeplayTick() from None
            raise
        print("Aktivierung: Aufnahme beendet; Zuhör-Anzeige wird geschlossen …", flush=True)
        return recording
    finally:
        poll_stop.set()
        if poll_thread:
            poll_thread.join(timeout=6)
            if poll_thread.is_alive():
                print("Hochhebeerkennung konnte nicht rechtzeitig beendet werden.", file=sys.stderr, flush=True)
        if hasattr(robot, "watch_faces"):
            robot.watch_faces(False)
        if hasattr(robot, "watch_nudges"):
            robot.watch_nudges(False)
        if thread:
            thread.join()
        try:
            if thread and not errors:
                robot.listening_stop()
        finally:
            if native_started:
                robot.reactions_stop()
        if errors:
            raise RuntimeError("Zuhör-Anzeige konnte nicht gestartet werden.") from errors[0]


def main(argv=None):
    parser = argparse.ArgumentParser(description="Ein Gespräch mit Cozmo starten")
    parser.add_argument("--ki", choices=["demo", "openai"], default="demo")
    parser.add_argument("--roboter", choices=["demo", "cozmo", "sdk"], default="demo")
    parser.add_argument("--eingabe", choices=["text", "sprache", "automatisch", "aktivierung"], default="text")
    parser.add_argument("--dauer", type=int, default=6, help="Aufnahmedauer in Sekunden (1–20)")
    args = parser.parse_args(argv)
    if not 1 <= args.dauer <= 20:
        parser.error("--dauer muss zwischen 1 und 20 Sekunden liegen")
    if args.eingabe in {"sprache", "automatisch", "aktivierung"} and args.ki != "openai":
        parser.error("Spracheingabe benötigt --ki openai")
    try:
        conversation = DemoConversation() if args.ki == "demo" else openai_conversation()
        memory = Memory()
        if hasattr(conversation, "memory"):
            conversation.memory = memory
        listener = WakeListener() if args.eingabe == "aktivierung" else None
        if args.roboter == "demo":
            robot_context = nullcontext(ConsoleRobot())
        elif args.roboter == "sdk":
            robot_context = connect_sdk()
        else:
            robot_context = connect_robot()
        with robot_context as robot:
            if listener and hasattr(robot, "interrupt_listener"):
                robot.interrupt_listener = listener
            automatic = args.eingabe in {"automatisch", "aktivierung"}
            followup = False
            low_battery_announced = False
            pending_enrollment_until = 0
            previous_joke = False
            exploring = bool(listener and hasattr(robot, "explore_step"))
            exploration_requested = exploring
            idle_enabled = bool(listener and hasattr(robot, "idle_step"))
            resume_until = 0.0

            def pause_autonomy():
                nonlocal resume_until
                if exploring or idle_enabled:
                    resume_until = time.monotonic() + 8.0
                    print("Leerlauf: Stopp erkannt; eigenständige Aktionen pausieren mindestens 8 Sekunden.", flush=True)

            previous_idle = None
            idle_intervals = 0
            quiet_intervals = 0
            personality = Personality()
            battery_tracker = BatteryTracker()
            timers = Timers()
            if automatic:
                print("Bereit. Sag 'Hallo Cozmo'. Mit Ctrl+C beenden." if listener else
                      "Bereit. Ich höre automatisch zu. Mit Ctrl+C beenden.", flush=True)
                if exploring:
                    print("Erkunden: Cozmo kann selbst aktiv werden; mit 'Stopp' beenden.", flush=True)
            else:
                print("Bereit. /ende beendet das Gespräch.")
            if listener and hasattr(robot, "capability"):
                battery_tracker.log(robot.capability("battery"))
            while True:
                in_resume_pause = False
                try:
                    timers.check()
                    if listener and hasattr(robot, "poll_pickup") and hasattr(robot, "take_pickup_event"):
                        robot.poll_pickup()
                        if robot.take_pickup_event() and idle_enabled:
                            raise PickupDetected()
                    if listener and followup:
                        print("Mikrofon wird geöffnet …", flush=True)
                        with robot.listening() if hasattr(robot, "listening") else nullcontext():
                            recording_options = {"announce": False, "wait_seconds": 12}
                            if hasattr(robot, "listening_cue"):
                                recording_options["ready_cue"] = robot.listening_cue
                            if timers.items:
                                recording_options["on_wait_check"] = timers.check
                            text = transcribe(conversation.client, args.dauer, **recording_options)
                        if text:
                            print(f"Du: {text}", flush=True)
                        else:
                            followup = False
                            print("Keine Sprache erkannt. Ich warte wieder auf 'Hallo Cozmo'.", flush=True)
                    elif listener:
                        # Native Freeplay owns exploration when available. If it is
                        # temporarily unsafe to start, do not launch the separate
                        # explorer: it could turn a brief pickup/cliff state into a
                        # persistent exploration shutdown before Freeplay can retry.
                        custom_exploring = exploring and not hasattr(robot, "freeplay_start")
                        planned_action = choose_idle_action(custom_exploring, idle_enabled, previous_idle, idle_intervals, quiet_intervals)
                        pause_remaining = max(0.0, resume_until - time.monotonic())
                        in_resume_pause = pause_remaining > 0
                        listen_options = {"exploring": exploring and not in_resume_pause, "idling": idle_enabled and not in_resume_pause, "planned_action": planned_action}
                        if in_resume_pause:
                            listen_options["pause_seconds"] = pause_remaining
                        if timers.items:
                            listen_options["on_wait_check"] = timers.check
                        with listen_for_wake(listener, robot, args.dauer, **listen_options) as recording:
                            print("Aktivierung: Spracherkennung startet …", flush=True)
                            text, elapsed, acknowledged, ack_interrupted = transcribe_wake(conversation.client, recording, robot)
                            print(f"Aktivierung: Spracherkennung abgeschlossen ({elapsed:.1f} s).", flush=True)
                        if ack_interrupted:
                            followup = False
                            print("Ich warte wieder auf 'Hallo Cozmo' oder 'Hey Cozmo'.", flush=True)
                            continue
                        if not text:
                            idle_intervals = 0
                            quiet_intervals = 0
                            if acknowledged:
                                interrupted = False
                            else:
                                acknowledgement_started = time.monotonic()
                                interrupted = getattr(robot, "say_acknowledgement", robot.say)("Ja?")
                                print(f"Aktivierung: Antwort beendet ({time.monotonic() - acknowledgement_started:.1f} s).", flush=True)
                            if not hasattr(robot, "listening_cue"):
                                time.sleep(0.3)
                            followup = not interrupted
                            if interrupted:
                                print("Ich warte wieder auf 'Hallo Cozmo' oder 'Hey Cozmo'.", flush=True)
                            continue
                        if text:
                            print(f"Du: {text}", flush=True)
                    elif automatic:
                        text = transcribe(conversation.client, args.dauer, announce=False)
                        if text:
                            print(f"Du: {text}", flush=True)
                    else:
                        try:
                            text = input("Enter für Aufnahme, /ende zum Beenden: " if args.eingabe == "sprache" else "Du: ").strip()
                        except EOFError:
                            break
                        if text.lower() in {"/ende", "/quit"}:
                            break
                    if args.eingabe == "sprache":
                        if text:
                            print("Bitte Enter drücken oder /ende eingeben.")
                            continue
                        text = transcribe(conversation.client, args.dauer)
                        if text:
                            print(f"Du: {text}")
                    if not text:
                        continue
                    idle_intervals = 0
                    quiet_intervals = 0
                    movement = movement_command(text)
                    if not movement:
                        personality.conversation()
                    memory_answer = memory.handle(text)
                    capability, value = capability_command(text)
                    timer_request = timer_intent(text) if not movement and memory_answer is None and capability is None else None
                    available = not movement and memory_answer is None and capability is None and timer_request is None
                    game_request = game_intent(text) if available else None
                    routine_request = routine_intent(text) if available and game_request is None else None
                    scene_request = scene_intent(text) if available and game_request is None and routine_request is None else None
                    air_request = air_intent(text) if available and game_request is None and routine_request is None and scene_request is None else None
                    hue_request = hue_intent(text) if available and game_request is None and routine_request is None and scene_request is None and air_request is None else None
                    weather_request = weather_intent(text) if available and game_request is None and routine_request is None and scene_request is None and air_request is None and hue_request is None else None
                    local_answer = local_info(text) if available and game_request is None and routine_request is None and scene_request is None and air_request is None and hue_request is None and weather_request is None else None
                    wants_joke = joke_requested(text, previous_joke)
                    previous_joke = False
                    already_spoken = False
                    wake_followup = False
                    speech_expression = None
                    action_interrupted = False
                    action_interruption_reason = None
                    conscience_action = None
                    if pending_enrollment_until and time.monotonic() <= pending_enrollment_until:
                        if capability is None and not movement and memory_answer is None:
                            name = enrollment_name_reply(text)
                            if name:
                                capability, value = "enroll", name
                        pending_enrollment_until = 0
                    planned_actions = None
                    movement_succeeded = False
                    clarify_motion = False
                    if (not movement and memory_answer is None and capability is None and timer_request is None and game_request is None and routine_request is None and scene_request is None and air_request is None and hue_request is None and weather_request is None and local_answer is None and not pending_enrollment_until
                            and hasattr(robot, "move") and hasattr(conversation, "client") and hasattr(conversation, "model")):
                        try:
                            if needs_motion_model(text):
                                print("KI: Bewegungswunsch wird geprüft …", flush=True)
                            plan = interpret_motion(conversation.client, conversation.model, text)
                        except Exception as exc:
                            print("Bewegungswunsch konnte nicht eingeordnet werden: " + type(exc).__name__, file=sys.stderr, flush=True)
                            plan = {"intent": "clarify", "actions": []}
                        if plan and plan["intent"] == "execute":
                            planned_actions = plan["actions"]
                            movement = planned_actions[0]
                            print(f"Bewegung: {len(planned_actions)} begrenzte Aktion(en) erkannt.", flush=True)
                        elif plan and plan["intent"] == "clarify":
                            clarify_motion = True
                    if memory_answer is not None:
                        answer = memory_answer
                    elif timer_request is not None:
                        answer = timers.handle(timer_request)
                        if timer_request['action'] == 'start' and answer.startswith('Okay, ich erinnere dich'):
                            conscience_action = 'timer'
                    elif game_request is not None:
                        print("Lichtspiel: Runde wird vorbereitet …", flush=True)
                        result = run_game(robot, game_request['name'])
                        action_interrupted = bool(result.get('interrupted'))
                        action_interruption_reason = result.get('interrupt_reason')
                        already_spoken = action_interrupted
                        answer = result.get('message') or 'Das Lichtspiel wurde beendet.'
                    elif routine_request is not None:
                        print("Routine: Anfrage wird bearbeitet …", flush=True)
                        answer = run_routine(routine_request)
                    elif scene_request is not None:
                        print("Hue: Szene wird geprüft …", flush=True)
                        answer = handle_scene(text, scene_request)
                    elif air_request is not None:
                        print("Luftqualität: Daten werden abgerufen …", flush=True)
                        answer = handle_air(air_request)
                    elif hue_request is not None:
                        print("Hue: Anfrage wird bearbeitet …", flush=True)
                        answer = handle_hue(text, hue_request)
                        print("Hue: " + answer, flush=True)
                        if answer.startswith('Die Hue Bridge hat den Befehl für ') and answer.endswith(' angenommen.'):
                            conscience_action = {'on': 'light_on', 'off': 'light_off'}.get(hue_request[0])
                        answer = personality.hue(hue_request, answer)
                    elif weather_request is not None:
                        print("Wetter: Daten werden abgerufen …", flush=True)
                        answer = handle_weather(weather_request)
                    elif local_answer is not None:
                        answer = local_answer
                    elif clarify_motion:
                        answer = "Ich bin mir bei der Bewegung nicht sicher und bleibe stehen. Sag mir bitte eine klare Richtung."
                    elif movement:
                        if planned_actions:
                            answers = []
                            movement_succeeded = True
                            for index, direction in enumerate(planned_actions):
                                print(f"Bewegung {index + 1}/{len(planned_actions)}: {MOVEMENT_LABELS[direction]} …", flush=True)
                                answer = robot.move(direction)
                                print(f"Bewegung: {answer}", flush=True)
                                answers.append(answer)
                                if getattr(robot, "last_move_interrupted", False) or not getattr(robot, "last_move_succeeded", False):
                                    movement_succeeded = False
                                    if not getattr(robot, "last_move_interrupted", False) and index + 1 < len(planned_actions):
                                        answers.append("Die weiteren Bewegungen habe ich nicht ausgeführt.")
                                    break
                            answer = " ".join(answers)
                        else:
                            print(f"Bewegung: {MOVEMENT_LABELS.get(movement, movement)} …", flush=True)
                            answer = robot.move(movement) if hasattr(robot, "move") else "Bewegungen sind nur mit dem offiziellen SDK verfügbar."
                            print(f"Bewegung: {answer}", flush=True)
                            movement_succeeded = bool(getattr(robot, "last_move_succeeded", False))
                            if movement == "highfive" and movement_succeeded:
                                already_spoken = True
                            answer = personality.movement(movement, answer, getattr(robot, "last_move_interrupted", False))
                            answer = personality.friendly_movement(movement, answer)
                    elif capability == "explore_on":
                        if listener and hasattr(robot, "explore_step"):
                            resume_until = 0.0
                            exploring = True
                            exploration_requested = True
                            answer = "Ich erkunde ein bisschen. Sag Stopp, wenn ich aufhören soll."
                        else:
                            answer = "Zum Erkunden brauche ich den SDK-Modus mit Aktivierungswort und Mikrofon."
                    elif capability == "explore_off":
                        if re.fullmatch(r"stopp?[.!?]*", text.strip(), re.IGNORECASE):
                            pause_autonomy()
                            answer = "Ich mache kurz Pause."
                        else:
                            exploring = False
                            exploration_requested = False
                            answer = "Ich höre mit dem Erkunden auf."
                    elif capability == "idle_off":
                        resume_until = 0.0
                        idle_enabled = False
                        exploring = False
                        answer = "Okay, ich bleibe ruhig."
                    elif capability == "idle_on":
                        if listener and hasattr(robot, "idle_step"):
                            resume_until = 0.0
                            idle_enabled = True
                            exploring = exploration_requested
                            if exploring:
                                print("Erkunden: Eigenständige Aktivitäten wieder aktiv.", flush=True)
                            answer = "Na klar, ich bin wieder lebendig!"
                        else:
                            answer = "Dafür brauche ich den SDK-Modus mit Aktivierungswort."
                    elif capability in {"grumble", "wtf"}:
                        if hasattr(robot, "grumble"):
                            result = robot.grumble(wtf=True) if capability == "wtf" else robot.grumble()
                            action_interrupted = bool(result.get("interrupted"))
                            action_interruption_reason = result.get("interrupt_reason")
                            already_spoken = action_interrupted or not result.get("failed")
                            answer = "Das Schimpfen hat gerade nicht geklappt."
                        else:
                            answer = "Zum Schimpfen brauche ich das offizielle Cozmo-SDK."
                    elif capability == "enroll_help":
                        pending_enrollment_until = time.monotonic() + 30
                        answer = "Wie heißt du? Sag mir bitte nur deinen Vornamen."
                    elif capability:
                        if not hasattr(robot, "capability"):
                            answer = "Diese Funktion benötigt das offizielle Cozmo-SDK."
                        elif capability == "vision":
                            print("Kamerabild wird für diese Frage an OpenAI gesendet …", flush=True)
                            image = robot.capability("vision")
                            if image.get("image") and hasattr(conversation, "describe_image"):
                                with robot.thinking() if hasattr(robot, "thinking") else nullcontext():
                                    answer = conversation.describe_image(image["image"], text)
                            else:
                                answer = image.get("message", "Ich kann das Bild gerade nicht auswerten.")
                        else:
                            result = robot.capability(capability, value)
                            if capability == "battery":
                                battery_tracker.observe(result)
                            answer = result.get("message", "Das hat leider nicht geklappt.")
                            if capability == "identify":
                                greeting = personality.greeting(result.get("name"))
                                if greeting:
                                    answer += " " + greeting
                    else:
                        face_info = {}
                        if hasattr(robot, "capability"):
                            face_info = robot.capability("auto_look")
                            if hasattr(conversation, "recognized_name"):
                                conversation.recognized_name = face_info.get("name")
                        print("KI: Antwort wird erstellt …", flush=True)
                        with robot.thinking() if hasattr(robot, "thinking") else nullcontext():
                            answer = conversation.reply(text)
                        speech_expression = getattr(conversation, "last_expression", None)
                        print("KI: Antwort erhalten.", flush=True)
                        greeting = personality.greeting(face_info.get("name"))
                        if greeting:
                            answer = greeting + " " + answer
                        if hasattr(robot, "capability") and any(word.strip(".,!?") in {"danke", "freu", "super"} for word in text.lower().split()):
                            robot.capability("happy")
                    actions_to_return = planned_actions or ([movement] if movement else [])
                    if (movement_succeeded and actions_to_return and all(action in RETURNABLE_MOVEMENTS for action in actions_to_return)
                            and hasattr(robot, "look_after_move") and not getattr(robot, "last_move_interrupted", False)):
                        print("Rückblick: Ich suche dich wieder …", flush=True)
                        look_result = robot.look_after_move(return_angle_for(actions_to_return))
                        print("Rückblick: " + look_result.get("message", "abgeschlossen."), flush=True)
                        if look_result.get("interrupted"):
                            action_interrupted = True
                            action_interruption_reason = look_result.get("interrupt_reason")
                            answer = "Angehalten."
                    if movement_succeeded and not action_interrupted and not getattr(robot, "last_move_interrupted", False) and not already_spoken:
                        conscience_action = 'move'
                    if conscience_action:
                        aside = personality.conscience(conscience_action)
                        if aside:
                            print("Gewissen: " + aside, flush=True)
                            answer += " " + aside
                    stopped_move = bool(movement and (action_interrupted or getattr(robot, "last_move_interrupted", False)))
                    stopped_move_reason = action_interruption_reason or (getattr(robot, "last_move_interrupt_reason", None) if stopped_move else None)
                    say_answer = getattr(robot, "say_acknowledgement", robot.say) if stopped_move else robot.say
                    if speech_expression and hasattr(robot, "say_expressive") and not already_spoken and not stopped_move:
                        interrupted = bool(robot.say_expressive(answer, speech_expression))
                    elif stopped_move and stopped_move_reason == "wake":
                        interrupted = True
                    else:
                        interrupted = (action_interrupted if already_spoken else bool(say_answer(answer))) or stopped_move
                    answer_interrupted = interrupted
                    if interrupted:
                        reason = stopped_move_reason or action_interruption_reason
                        if reason is None and not already_spoken and not stopped_move:
                            reason = getattr(robot, "last_speech_interrupt_reason", None)
                        if not stopped_move and not already_spoken:
                            react_to_interrupted_speech(robot, reason)
                        if reason == "wake" and listener:
                            search_interruption = acknowledge_interrupted_action(robot)
                            wake_followup = search_interruption is None
                            if search_interruption == "stop":
                                pause_autonomy()
                            elif search_interruption and search_interruption != "pickup":
                                exploring = False
                                idle_enabled = False
                        elif reason == "stop":
                            pause_autonomy()
                        elif reason != "pickup":
                            exploring = False
                            idle_enabled = False
                    if not interrupted and wants_joke and not movement and memory_answer is None and capability is None:
                        previous_joke = True
                        if hasattr(robot, "laugh"):
                            interrupted = bool(robot.laugh())
                            if interrupted:
                                laugh_reason = getattr(robot, "last_speech_interrupt_reason", None)
                                react_to_interrupted_speech(robot, laugh_reason)
                                if laugh_reason == "wake" and listener:
                                    search_interruption = acknowledge_interrupted_action(robot)
                                    wake_followup = search_interruption is None
                                    if search_interruption == "stop":
                                        pause_autonomy()
                                    elif search_interruption and search_interruption != "pickup":
                                        exploring = False
                                        idle_enabled = False
                                elif laugh_reason == "stop":
                                    pause_autonomy()
                                else:
                                    exploring = False
                                    idle_enabled = False
                    if answer_interrupted and not movement and memory_answer is None and capability in {None, "vision"} and hasattr(conversation, "mark_interrupted"):
                        conversation.mark_interrupted()
                    if not interrupted and hasattr(robot, "capability"):
                        battery = robot.capability("battery")
                        battery_tracker.observe(battery)
                        if battery.get("low") and not low_battery_announced:
                            interrupted = bool(robot.say(personality.battery_warning()))
                            low_battery_announced = True
                        elif not battery.get("low"):
                            low_battery_announced = False
                    if automatic:
                        # The ready cue drains speaker audio before accepting follow-up speech.
                        time.sleep(0.15 if listener and hasattr(robot, "listening_cue") else 0.6)
                        if listener:
                            followup = wake_followup or not interrupted
                            if interrupted and not wake_followup:
                                print("Ich warte wieder auf 'Hallo Cozmo' oder 'Hey Cozmo'.", flush=True)
                except TimerDue:
                    reminder = timers.pop_due()
                    followup = False
                    if reminder is not None:
                        print("Timer: Erinnerung fällig.", flush=True)
                        timer_light = setting('COSMOBOT_TIMER_LIGHT')
                        if timer_light:
                            _, message = flash_light(timer_light)
                            print("Timer: " + message, flush=True)
                        if robot.say(timer_message(reminder)):
                            reason = getattr(robot, "last_speech_interrupt_reason", None)
                            react_to_interrupted_speech(robot, reason)
                            if reason == "wake" and listener:
                                search_interruption = acknowledge_interrupted_action(robot)
                                followup = search_interruption is None
                                if search_interruption == "stop":
                                    pause_autonomy()
                                elif search_interruption and search_interruption != "pickup":
                                    exploring = False
                                    idle_enabled = False
                            elif reason == "stop":
                                pause_autonomy()
                            elif reason != "pickup":
                                exploring = False
                                idle_enabled = False
                except FreeplayTick:
                    battery = robot.capability("battery")
                    battery_tracker.log(battery)
                    if battery.get("low"):
                        exploring = False
                        if not low_battery_announced:
                            print("Freeplay: Akku niedrig; eigenständiges Erkunden pausiert.", flush=True)
                            robot.say(personality.battery_warning())
                            low_battery_announced = True
                    else:
                        low_battery_announced = False
                except IdleTick:
                    if in_resume_pause:
                        print("Leerlauf: Pause beendet; ich prüfe, ob ich wieder aktiv werden kann.", flush=True)
                        continue
                    battery = robot.capability("battery")
                    battery_tracker.log(battery)
                    if battery.get("low"):
                        exploring = False
                        if not low_battery_announced:
                            print("Leerlauf: Akku niedrig; eigenständige Aktionen pausieren.", flush=True)
                    if battery.get("low") and not low_battery_announced:
                        robot.say(personality.battery_warning())
                        low_battery_announced = True
                        time.sleep(0.6)
                    elif not battery.get("low"):
                        low_battery_announced = False
                    do_explore = planned_action == "explore" and exploring
                    do_idle = planned_action not in {None, "explore"} and idle_enabled and not battery.get("low")
                    if do_explore or do_idle:
                        idle_intervals += 1
                        quiet_intervals += 1
                        if do_explore:
                            print("Erkunden: Aktion gestartet …", flush=True)
                            result = robot.explore_step()
                        else:
                            previous_idle = planned_action
                            print(f"Leerlauf: {IDLE_ACTION_LABELS[previous_idle]} …", flush=True)
                            result = robot.idle_step(previous_idle)
                            if previous_idle in {"grumble", "comment"}:
                                idle_intervals = 0
                            if previous_idle == "sleep":
                                quiet_intervals = 0
                        prefix = "Erkunden" if do_explore else "Leerlauf"
                        reason = result.get("interrupt_reason")
                        if reason == "wake":
                            # The wake phrase may have included words while the action was ending.
                            print(f"{prefix}: Aktivierungswort erkannt; Aktion unterbrochen.", flush=True)
                            search_interruption = acknowledge_interrupted_action(robot)
                            followup = search_interruption is None
                            if search_interruption == "stop":
                                pause_autonomy()
                            elif search_interruption and search_interruption != "pickup":
                                exploring = False
                                idle_enabled = False
                        elif reason or result.get("interrupted"):
                            if reason == "stop":
                                pause_autonomy()
                            elif reason != "pickup":
                                exploring = False
                                idle_enabled = False
                            detail = "Mikrofonüberwachung nicht verfügbar" if reason == "monitor_error" else "Hochheben erkannt" if reason == "pickup" else "unterbrochen"
                            print(f"{prefix}: {detail}; Aktion beendet.", flush=True)
                        elif result.get("paused") and do_explore:
                            if not result.get("temporary"):
                                exploring = False
                            print(f"Erkunden: {result.get('message') or 'Aktion pausiert.'}", flush=True)
                        elif result.get("failed") and not do_explore:
                            if result.get("recoverable"):
                                print(f"Leerlauf: {result.get('message') or 'Aktion fehlgeschlagen.'} Ich versuche später etwas anderes.", flush=True)
                            else:
                                idle_enabled = False
                                print(f"Leerlauf: {result.get('message') or 'Aktion fehlgeschlagen.'} Leerlaufaktionen beendet.", flush=True)
                        else:
                            print(f"{prefix}: {result.get('message') or 'Aktion abgeschlossen.'}", flush=True)
                except (PersonDetected, NudgeDetected) as event:
                    quiet_intervals = 0
                    nudge = isinstance(event, NudgeDetected)
                    label = "Schubs" if nudge else "Person erkannt"
                    print("Möglicher Schubs erkannt: Cozmo reagiert …" if nudge else "Person erkannt: Cozmo freut sich …", flush=True)
                    result = robot.idle_step("nudge" if nudge else "happy")
                    reason = result.get("interrupt_reason")
                    if reason == "wake":
                        print(f"{label}: Aktivierungswort erkannt; Reaktion unterbrochen.", flush=True)
                        search_interruption = acknowledge_interrupted_action(robot)
                        followup = search_interruption is None
                        if search_interruption == "stop":
                            pause_autonomy()
                        elif search_interruption and search_interruption != "pickup":
                            exploring = False
                            idle_enabled = False
                    elif reason or result.get("interrupted"):
                        if reason == "stop":
                            pause_autonomy()
                        elif reason != "pickup":
                            exploring = False
                            idle_enabled = False
                        print(f"{label}: Reaktion unterbrochen.", flush=True)
                    elif result.get("failed"):
                        print(f"{label}: Reaktion fehlgeschlagen.", flush=True)
                    else:
                        print(f"{label}: Reaktion abgeschlossen.", flush=True)
                except PickupDetected:
                    idle_intervals = 0
                    quiet_intervals = 0
                    print("Hochheben erkannt: Cozmo schimpft …", flush=True)
                    result = robot.pickup_reaction()
                    if result.get("interrupted"):
                        reason = result.get("interrupt_reason")
                        if reason == "wake":
                            search_interruption = acknowledge_interrupted_action(robot)
                            followup = search_interruption is None
                            if search_interruption == "stop":
                                pause_autonomy()
                            elif search_interruption and search_interruption != "pickup":
                                exploring = False
                                idle_enabled = False
                        elif reason == "monitor_error":
                            exploring = False
                            idle_enabled = False
                            followup = False
                            print("Hochheben: Mikrofonüberwachung nicht verfügbar; eigenständige Aktionen sind ausgeschaltet.", flush=True)
                        elif reason == "stop":
                            followup = False
                            pause_autonomy()
                            print("Hochheben: Schimpfen gestoppt; eigenständige Aktionen bleiben aktiviert und starten wieder, sobald es sicher ist.", flush=True)
                        else:
                            followup = False
                            print("Hochheben: Unterbrochen; eigenständige Aktionen bleiben aktiv.", flush=True)
                    detail = result.get("message") or ("Reaktion unterbrochen." if result.get("interrupted") else "Reaktion abgeschlossen.")
                    print("Hochheben: " + detail, flush=True)
                except ExplorationStopped:
                    pause_autonomy()
                    robot.say_acknowledgement("Ich mache kurz Pause.")
                except NoSpeechDetected as exc:
                    if followup:
                        followup = False
                        print("Keine Sprache erkannt. Ich warte wieder auf 'Hallo Cozmo'.", flush=True)
                    elif not automatic:
                        print(f"Gespräch fehlgeschlagen: {exc}", file=sys.stderr)
                except RuntimeError as exc:
                    print(f"Gespräch fehlgeschlagen: {exc}", file=sys.stderr)
                    if automatic:
                        return 1
                except Exception as exc:
                    print(f"Gespräch fehlgeschlagen: {type(exc).__name__}. Bitte Verbindung und Konfiguration prüfen.", file=sys.stderr)
                    if automatic:
                        return 1
    except (RuntimeError, OSError) as exc:
        print(f"Start fehlgeschlagen: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nBeendet.")
    return 0


if __name__ == "__main__":
    from .terminal_log import DiagnosticLog, TeeStream, TimestampStream, open_diagnostic_log

    original_stdout, original_stderr = sys.stdout, sys.stderr
    log_stream = None
    try:
        try:
            log_path, log_stream = open_diagnostic_log()
            log = DiagnosticLog(log_stream)
            sys.stdout = TimestampStream(TeeStream(original_stdout, log))
            sys.stderr = TimestampStream(TeeStream(original_stderr, log))
            print(f"Diagnose: Logdatei {log_path} (enthält Gesprächsinhalte).", flush=True)
        except OSError:
            sys.stdout = TimestampStream(original_stdout)
            sys.stderr = TimestampStream(original_stderr)
            print("Diagnose: Logdatei konnte nicht erstellt werden; Ausgabe nur im Terminal.", file=sys.stderr, flush=True)
        raise SystemExit(main())
    finally:
        sys.stdout, sys.stderr = original_stdout, original_stderr
        if log_stream is not None:
            log_stream.close()
