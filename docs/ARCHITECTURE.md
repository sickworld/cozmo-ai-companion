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
| `commands.py`, `movement.py` | Narrow German command patterns; other text goes to dialogue |
| `sdk_robot.py`, `sdk_worker.py` | Process bridge, SDK actions, camera, faces, battery, and movement |
| `robot.py` | Console adapter and experimental direct PyCozmo route |
| `tests/test_cosmobot.py` | Hardware-free tests with fakes |

## Audio and conversation

Vosk recognizes “Hallo Cozmo” and “Hey Cozmo” locally. After detection, up to three seconds preceding the detected wake phrase and the subsequent utterance are sent to OpenAI for transcription. A follow-up recording starts after each answer; if no speech begins within twelve seconds, the bot returns to wake-word listening. Other people, noise, and false activations can trigger recordings.

During SDK speech and explicit driving commands, Vosk listens locally for “Stopp”. The worker handles interruption on a separate input thread. A movement interruption cancels actions, stops the motors, and prevents new motor starts through a shared lock. After interruption the bot waits for a new wake phrase. Recognition and stopping are not guaranteed and do not provide a safety-rated emergency stop. A running AI request cannot be interrupted by voice.

The explicitly selected `--eingabe automatisch` mode does not use a wake word: detected ambient speech is sent for transcription. The normal start scripts use `--eingabe aktivierung` instead.

The dialogue sends text and up to six conversation turns to the Responses API with `store=False`. Explicitly saved notes and a locally recognized name may be included as context. For a vision command, one JPEG is passed over the SDK bridge to the image request; the application does not persist the image in a project file or conversation history. API requests can incur charges, and the provider's data-handling terms still apply.

## Faces, battery, and motors

SDK face recognition uses locally observed faces. Enrollment is explicit and stored through the SDK on the robot. Before a normal answer, Cozmo may orient toward exactly one visible face; it does not turn while on the charger, picked up, falling, or detecting a cliff. This is a one-time orientation, not continuous tracking.

The battery reading comes from `battery_voltage`, not a calibrated percentage. While waiting, it is checked approximately every 60 seconds. Notes are stored in the Git-ignored `.cosmobot-memory.json` with owner-only permissions.

Driving uses fixed, short distances and angles. Charger search turns up to one complete circle, uses a recently observed charger pose, and checks alignment and charging contacts. Localization, camera visibility, and voice stopping can fail; supervise hardware tests on a clear surface. The README records what has and has not been tested on hardware.
