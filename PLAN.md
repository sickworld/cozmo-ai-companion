# Research and project decisions

CosmoBot is an independent experiment for Anki Cozmo. See the [README](README.md) for current usage and [Architecture](docs/ARCHITECTURE.md) for the data flow.

## Connection approaches

| Foundation | Route | Assessment |
| --- | --- | --- |
| [Official Cozmo SDK](https://github.com/anki/cozmo-python-sdk) | Mac → USB → Cozmo app → Wi-Fi → robot | Default route. Uses the app's voice and actions; requires a compatible iPhone or iPad. |
| [PyCozmo](https://github.com/zayfod/pycozmo) | Mac → Cozmo Wi-Fi | Experimental route without the app; uses macOS speech and has exhibited audio dropouts. |

SDK 1.4.12 and app 3.6.x are listed in the [SDK version table](https://cozmosdk.anki.bot/sdk-versions.html). The older SDK runs in its own Python 3.9 environment; the dialogue and OpenAI client use a newer environment. Update the app or firmware only through the appropriate vendor-supported process.

[Cozmo.AI](https://github.com/c64-dev/Cozmo.AI) and [CozmoGPT](https://github.com/BedEpicCool/CozmoGPT) are additional sources of inspiration, not runtime dependencies. The local wake word uses [Vosk](https://alphacephei.com/vosk/), and the dialogue uses the OpenAI Responses API.

## Status and limits

- An earlier version was exercised on hardware for dialogue, short movements, docking, and speech interruption.
- Dance and beatbox have since been tested successfully with Cozmo.
- Newer face and camera features, battery warnings, and movement cancellation need further hardware testing. See the README for current limitations.
- Charger detection, speech activation, and obstacle avoidance are not guaranteed. “Stopp” is a voice feature, not a safety-rated emergency stop.
- API calls use a separately billed account and an independent session; no chat history is imported from other applications.
