"""Run a text conversation using a simulated or physical Cozmo."""

import argparse
from contextlib import nullcontext
import re
import sys
import threading
import time

from .conversation import DemoConversation, openai_conversation
from .commands import capability_command, enrollment_name_reply
from .movement import movement_command
from .memory import Memory
from .robot import ConsoleRobot, connect_robot
from .sdk_robot import connect_sdk
from .voice import NoSpeechDetected, transcribe, transcribe_recording
from .wakeword import IdleTick, WakeListener, strip_wake


def joke_requested(text, previous_joke=False):
    """Recognize requests for a joke and short follow-ups in the same conversation."""
    text = text.lower().strip(" .!?")
    if re.search(r"\b(?:kein(?:en|e|em|er|es)?|nicht|ohne)\b", text):
        return False
    if previous_joke and re.fullmatch(r"(?:ja[, ]+)?(?:bitte\s+)?(?:noch\s+)?(?:einen|einen\s+weiteren|mehr)(?:\s+bitte)?", text):
        return True
    return bool(re.search(r"\bwitz(?:e|en)?\b", text) and
                re.search(r"\b(?:erzähl(?:e|st)?|sag(?:e|st)?|mach(?:e|st)?|kenn(?:st|e)?|hast|will|möchte|noch)\b", text))


def listen_for_wake(listener, robot, seconds):
    """Show feedback without blocking the microphone stream."""
    thread = None
    errors = []

    def on_wake():
        nonlocal thread
        if not hasattr(robot, "listening_start"):
            return

        def show():
            try:
                robot.listening_start()
            except Exception as exc:
                errors.append(exc)

        thread = threading.Thread(target=show, daemon=True)
        thread.start()

    try:
        return listener.listen(seconds, on_wake=on_wake, idle_seconds=60 if hasattr(robot, "capability") else None)
    finally:
        if thread:
            thread.join()
            if errors:
                raise RuntimeError("Zuhör-Anzeige konnte nicht gestartet werden.") from errors[0]
            robot.listening_stop()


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
            if automatic:
                print("Bereit. Sag 'Hallo Cozmo'. Mit Ctrl+C beenden." if listener else
                      "Bereit. Ich höre automatisch zu. Mit Ctrl+C beenden.", flush=True)
            else:
                print("Bereit. /ende beendet das Gespräch.")
            while True:
                try:
                    if listener and followup:
                        print("Mikrofon wird geöffnet …", flush=True)
                        with robot.listening() if hasattr(robot, "listening") else nullcontext():
                            text = transcribe(conversation.client, args.dauer, announce=False, wait_seconds=12)
                        if text:
                            print(f"Du: {text}", flush=True)
                        else:
                            followup = False
                            print("Keine Sprache erkannt. Ich warte wieder auf 'Hallo Cozmo'.", flush=True)
                    elif listener:
                        with listen_for_wake(listener, robot, args.dauer) as recording:
                            text = strip_wake(transcribe_recording(conversation.client, recording))
                        if not text:
                            interrupted = getattr(robot, "say_acknowledgement", robot.say)("Ja?")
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
                    movement = movement_command(text)
                    memory_answer = memory.handle(text)
                    capability, value = capability_command(text)
                    wants_joke = joke_requested(text, previous_joke)
                    previous_joke = False
                    if pending_enrollment_until and time.monotonic() <= pending_enrollment_until:
                        if capability is None and not movement and memory_answer is None:
                            name = enrollment_name_reply(text)
                            if name:
                                capability, value = "enroll", name
                        pending_enrollment_until = 0
                    if memory_answer is not None:
                        answer = memory_answer
                    elif movement:
                        answer = robot.move(movement) if hasattr(robot, "move") else "Bewegungen sind nur mit dem offiziellen SDK verfügbar."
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
                            answer = robot.capability(capability, value).get("message", "Das hat leider nicht geklappt.")
                    else:
                        if hasattr(robot, "capability"):
                            face_info = robot.capability("auto_look")
                            if hasattr(conversation, "recognized_name"):
                                conversation.recognized_name = face_info.get("name")
                        with robot.thinking() if hasattr(robot, "thinking") else nullcontext():
                            answer = conversation.reply(text)
                        if hasattr(robot, "capability") and any(word.strip(".,!?") in {"danke", "freu", "super"} for word in text.lower().split()):
                            robot.capability("happy")
                    stopped_move = bool(movement and getattr(robot, "last_move_interrupted", False))
                    say_answer = getattr(robot, "say_acknowledgement", robot.say) if stopped_move else robot.say
                    interrupted = bool(say_answer(answer)) or stopped_move
                    if not interrupted and wants_joke and not movement and memory_answer is None and capability is None:
                        previous_joke = True
                        if hasattr(robot, "laugh"):
                            interrupted = bool(robot.laugh())
                    if interrupted and not movement and memory_answer is None and capability in {None, "vision"} and hasattr(conversation, "mark_interrupted"):
                        conversation.mark_interrupted()
                    if not interrupted and hasattr(robot, "capability"):
                        battery = robot.capability("battery")
                        if battery.get("low") and not low_battery_announced:
                            interrupted = bool(robot.say("Mein Akku ist niedrig. Ich sollte bald auf meine Ladestation."))
                            low_battery_announced = True
                        elif not battery.get("low"):
                            low_battery_announced = False
                    if automatic:
                        # Let the robot's speaker fall silent before reopening the microphone.
                        time.sleep(0.6)
                        if listener:
                            followup = not interrupted
                            if interrupted:
                                print("Ich warte wieder auf 'Hallo Cozmo' oder 'Hey Cozmo'.", flush=True)
                except IdleTick:
                    battery = robot.capability("battery")
                    if battery.get("low") and not low_battery_announced:
                        robot.say("Mein Akku ist niedrig. Ich sollte bald auf meine Ladestation.")
                        low_battery_announced = True
                        time.sleep(0.6)
                    elif not battery.get("low"):
                        low_battery_announced = False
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
    raise SystemExit(main())
