# Architecture and data flow

## Overview

```mermaid
flowchart LR
    M[Mac microphone] --> W[Local Vosk wake word]
    W --> R[Recording and pause detection]
    R --> STT[OpenAI transcription]
    STT --> C[Dialogue and command parser]
    C --> AI[OpenAI Responses API]
    C --> SDK[SDK worker: Python 3.9]
    SDK --> APP[Cozmo app on iPhone or iPad]
    APP --> ROBOT[Cozmo over Wi-Fi]
    ROBOT -->|Single image on request| SDK
    SDK -->|Single image on request| AI
```

The main process uses Python 3.11+ and handles the microphone, configuration, and local notes. The SDK worker runs from `.sdk-venv` and communicates over JSON lines on stdin/stdout; SDK logs go to stderr. `OPENAI_API_KEY` is removed from the worker environment. Both processes run with the user's filesystem permissions: the worker is not a security sandbox for `.env`.

## Modules

| File | Responsibility |
| --- | --- |
| `__main__.py` | Main loop, modes, command routing, and conversation state |
| `wakeword.py`, `voice.py` | Local wake/stop recognition, recording, and transcription |
| `conversation.py`, `memory.py` | Responses API, bounded history, and explicitly saved local notes |
| `personality.py` | Occasional context-specific remarks with cooldowns |
| `motion_intent.py` | Classify some flexible movement requests and validate bounded action plans |
| `commands.py`, `movement.py` | Narrow German command patterns; other text goes to dialogue |
| `hue.py`, `hue_setup.py` | Local Hue v2 commands, pairing and certificate pinning |
| `timers.py`, `routines.py`, `games.py` | In-memory reminders, optional routines and Hue/cube reaction game |
| `audio_input.py`, `audio_select.py` | Input selection and interactive launcher menu |
| `weather.py`, `local_info.py`, `settings.py` | Open-Meteo queries, local date/time and optional configuration |
| `sdk_robot.py`, `sdk_worker.py` | Process bridge, SDK actions, camera, faces, battery, and movement |
| `robot.py` | Console adapter and experimental direct PyCozmo route |
| `tests/` | Hardware-free tests with fakes |

## Audio and conversation

Vosk recognizes “Hallo Cozmo” and “Hey Cozmo” locally. After detection, up to three seconds preceding the detected wake phrase and the subsequent utterance are sent to OpenAI for transcription. When local speech activity suggests a wake-only utterance, the robot acknowledges in parallel with full transcription; the hint never discards recorded audio. In SDK mode the follow-up microphone opens before a robot tone, drains audio while the tone plays, and begins voice detection after it ends. If the robot cannot play the tone, the Mac attempts a fallback. A follow-up recording starts after each answer; if no speech begins within twelve seconds, the bot returns to wake-word listening. Other people, noise, and false activations can trigger recordings.

During monitored SDK speech and movement, Vosk listens locally for “Stopp” and the wake phrase. The worker handles interruption on a separate input thread. A movement interruption cancels actions, stops the motors, and prevents new motor starts through a shared lock. After “Stopp” the bot waits at least eight seconds before resuming previously enabled autonomous activities, subject to safety checks; wake and stop recognition remain active during the pause. “Sei ruhig” disables autonomous activity until re-enabled. After a wake interruption it acknowledges, searches a small arc for one face when safe, and asks the user to repeat the request. Recognition and stopping are not guaranteed and do not provide a safety-rated emergency stop. A running AI request cannot be interrupted by voice.

The SDK worker watches the pickup and falling flags, stops an active controlled movement on pickup, and queues at most one reaction per hold with a short cooldown. While waiting for the wake phrase, the main process polls this event without stopping microphone capture; SDK requests are serialized to keep responses matched. The reaction uses face and speech with body, head, and lift animation tracks disabled; repeated pickup sensor edges do not cancel that motor-free response, while an explicit interruption still does. A pickup during another operation can be handled after that operation. Idle actions, including a sleep animation after a longer quiet period, can be interrupted by the wake phrase.

While wake-word listening is active, the SDK worker also examines robot-state acceleration updates from Cozmo's head for sudden changes after a stationary settling period. The monitor has a short arming lease, safety gates and a cooldown, and clears stale events; it is not a touch sensor and can miss or misclassify disturbances. A possible nudge stops native Freeplay before an interruptible, motor-free spoken reaction. The threshold requires physical calibration.

During wake-word listening, exploration enables the SDK's autonomous Freeplay chooser as well as native environmental reaction triggers. The worker stops both before listening feedback or another SDK action, on stop, pickup, shutdown or after roughly 60 seconds for a battery check; the next waiting period may start them again. A background check stops Freeplay and the motors if the robot is on the charger, picked up, falling, detects a cliff, or has low or unknown battery voltage. Carrying a cube is allowed during Freeplay. Without Freeplay, the existing scheduled idle actions and face reaction remain available. The app and firmware decide which native behaviors actually run; handoff, physical behavior and wake recognition still require hardware testing.

The explicitly selected `--eingabe automatisch` mode does not use a wake word: detected ambient speech is sent for transcription. The normal start scripts use `--eingabe aktivierung` instead.

The dialogue sends text and up to six conversation turns to the Responses API with `store=False`. Explicitly saved notes and a locally recognized name may be included as context. For a vision command, one JPEG is passed over the SDK bridge to the image request; the application does not persist the image in a project file or conversation history. API requests can incur charges, and the provider's data-handling terms still apply.

An additional Responses API request classifies some directly addressed movement phrases that did not match a local command. Its structured output is checked against a local allowlist and limited to three fixed-size actions. A sequence stops after an interruption or any step not explicitly confirmed successful by the SDK worker. Unclear, negated, conditional, or quantified phrases fail closed; model interpretation can still be wrong.

Hue, weather and local clock intents are handled before movement interpretation and the general dialogue. Hue actions require an unambiguous exact target, limited intent and a valid CLIP v2 confirmation. Hue pairing is explicit, pins the initially accepted bridge certificate, and stores the application key in an owner-only Git-ignored file; neither key nor Hue inventory is sent to OpenAI. Open-Meteo receives the location and coordinates only for weather queries. Clock and date are local.

The launcher can select an input device for the process without changing macOS settings. Timers use a monotonic clock and are checked by the main loop, including while waiting for the wake word; ongoing speech, network requests and active speech capture can delay announcements. Optional Hue alerts target one already-on light and do not change its power state. The reaction game polls the SDK cube tap timestamp during an interruptible wait. The playful inner voice uses local bounded comments and a cooldown; it is not a separate AI request.

## Faces, battery, and motors

SDK face recognition uses locally observed faces. Enrollment is explicit and stored through the SDK on the robot. Before a normal answer, Cozmo may orient toward exactly one visible face; it does not turn while on the charger, picked up, falling, or detecting a cliff. This is a one-time orientation, not continuous tracking.

The battery reading comes from `battery_voltage`, not a calibrated percentage. It is logged at startup and checked about once a minute during Freeplay, or roughly every 3–16 seconds (usually 3–10 seconds) for scheduled idle or exploration actions. The main process tracks the maximum of sampled readings in memory until restart; it is not a rated voltage. Notes are stored in the Git-ignored `.cosmobot-memory.json` with owner-only permissions.

Explicit driving uses fixed, short distances and angles; native Freeplay chooses its own movements. Charger search turns up to one complete circle, uses a recently observed charger pose, and checks alignment and charging contacts. Localization, camera visibility, and voice stopping can fail; supervise hardware tests on a clear surface. The README records what has and has not been tested on hardware.
