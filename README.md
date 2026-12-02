# CosmoBot

[Deutsche Anleitung](README.de.md) · [Architecture](docs/ARCHITECTURE.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Contributing](CONTRIBUTING.md)

CosmoBot connects an Anki Cozmo to a Mac and OpenAI for German voice conversations. The Mac listens for a local wake phrase; Cozmo speaks using the official SDK and app. Cozmo itself has no microphone. The project also supports small movement commands, charger navigation, on-demand camera descriptions, local notes, and SDK face enrollment.

**Hardware status:** An earlier version was tested with an iPhone, the official SDK, voice dialogue, short movements, docking, and interruption of speech. Dance and beatbox were also tested successfully. Freeplay and its voice interruption, newer movement-stop and docking changes, camera questions, face enrollment, battery warnings, the song, exploration, idle actions, and humorous reactions still need hardware testing. Voice stopping is not a guaranteed emergency stop.

## Quick start

After the one-time [setup](#setup-on-macos):

Native autonomous Freeplay is enabled by default in SDK wake-word mode once Cozmo is safely off its charger. Put Cozmo on a clear, level surface away from edges and obstacles and stay nearby. `Stopp` ends the current action and pauses autonomy for at least eight seconds; `Sei ruhig` disables autonomous actions until explicitly re-enabled.

1. Place Cozmo on its powered charger, connect the iPhone or iPad to Cozmo's Wi-Fi and to the Mac via USB, and enable SDK mode in the Cozmo app.
2. Leave the app open and run `./start.sh` from the project directory. Choose an input microphone from the displayed list, or press Enter for the macOS default.
3. Say **“Hey Cozmo”** and speak near the selected Mac microphone. Press **Ctrl+C** to exit.

See [command examples](#german-command-examples), [privacy](#privacy-and-data-handling), or [troubleshooting](docs/TROUBLESHOOTING.md).

Optional [Philips Hue and weather features](#hue-weather-and-time) are available. Hue pairing and one light were tested with a real bridge; a public weather example was tested with Open-Meteo.

## Requirements

- An Anki **Cozmo**, not Vector, and a compatible iPhone or iPad with the Cozmo app. The app must remain open in SDK mode and connected to Cozmo over Wi-Fi while the device is connected to the Mac over USB.
- A Mac with internet, a microphone, Python 3.11 or newer for the dialogue process, and Python 3.9 for the older SDK process. The dialogue was tested with Python 3.14 and the SDK with Python 3.9.
- An OpenAI API key with usable API credit. API usage is billed separately from ChatGPT and creates an independent conversation.
- The local German Vosk model, downloaded by the setup script (approximately 45 MB).

## Setup on macOS

From the project directory, create the two isolated environments:

```bash
python3 --version
python3.9 --version
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
python3.9 -m venv .sdk-venv
.sdk-venv/bin/python -m pip install -r requirements-sdk.txt
./setup-wakeword.sh
```

Check that `python3` is version 3.11 or newer before creating `.venv`. If Python 3.9 is installed as `/usr/bin/python3`, use that path instead of `python3.9` for the SDK environment after checking `/usr/bin/python3 --version`. The setup script installs Vosk and downloads its German model into the Git-ignored `.models/` directory.

Create a local configuration without overwriting an existing file:

```bash
cp -n .env.example .env
chmod 600 .env
```

Edit `.env` locally and add your key:

```text
OPENAI_API_KEY=YOUR_KEY_HERE
```

Never commit or share the real `.env` or its contents. A non-empty key in `.env` takes precedence over the `OPENAI_API_KEY` environment variable. The dialogue model defaults to `gpt-6-luna` and must be available to your API account. To use another available model, set an environment variable when starting, for example:

```bash
OPENAI_MODEL=gpt-4o-mini ./start.sh
```

Image descriptions use `gpt-4o-mini` by default; override it with `COSMOBOT_VISION_MODEL` if needed. These model variables are environment variables, not entries read from `.env`.

## Hue, weather, and time

Hue is optional and requires a Hue Bridge with the CLIP v2 API reachable on the Mac's local network; the older round bridge without v2 is not supported. The Cozmo app is still required for the robot. Look up the bridge's local IP in the Hue app and run the setup with that address:

```bash
.venv/bin/python -m cosmobot.hue_setup 192.168.1.50
```

Confirm the bridge address, press its button when prompted, then press Enter. Setup trusts the certificate initially presented at the specified IP, so verify the address carefully. Subsequent requests verify its fingerprint before sending credentials. The Git-ignored `.cosmobot-hue.json` stores the key and fingerprint with owner-only permissions; re-pair if the bridge or certificate changes. Do not share the key.

Examples: `Mach das Büro an`, `Schalte das Licht im Wohnzimmer aus`, `Dimme das Licht im Wohnzimmer auf 30 Prozent`, `Mach die Stehlampe blau`, and `Welche Lichter habe ich?`. Give one unambiguous Hue room or light name. Negated and ambiguous requests are not executed; repeat the full command with one clear name. A same-named room and its only light count as one target. Colors require compatible lights. A bridge acknowledgment does not guarantee every bulb physically responded.

For `Wie ist das Wetter in Berlin, Deutschland?` or `Regnet es morgen in Berlin, Deutschland?`, the location and coordinates are sent to [Open-Meteo](https://open-meteo.com/). Optionally set a default location in `.env`:

```text
COSMOBOT_WEATHER_LOCATION=Berlin, Deutschland
```

If the location is ambiguous, repeat the question with a region or country. Daily values are forecasts; the maximum hourly precipitation probability is not the chance of any rain during the entire day. Weather data: [Open-Meteo](https://open-meteo.com/), [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/); temperatures are rounded and weather codes translated. The free API is for [non-commercial use](https://open-meteo.com/en/terms). `Wie spät ist es?` and `Welcher Tag ist heute?` use the Mac's local time without a network request.

More German commands include `Welche Szenen habe ich?`, `Aktiviere Szene Lesen im Büro`, `Ist das Licht im Wohnzimmer an?`, `Welche Lichter sind an?`, and `Wie ist die Luftqualität in Berlin, Deutschland?`. Air quality is current modeled outdoor data, not an indoor measurement; UV and air quality data come from Open-Meteo and CAMS. Hue command acknowledgements include playful phrases; the terminal retains the bridge's technical response. Cozmo's playful inner voice occasionally comments on successful actions, with a cooldown.

Try `Stell einen Timer auf fünf Minuten` or `Erinnere mich in zehn Minuten an die Pizza`. Timers are kept in memory while the app runs and announced when the current operation finishes; in text mode, submit a line to let the app check them. `Stopp den Timer` after the wake phrase cancels all timers. Optionally set `COSMOBOT_TIMER_LIGHT=Arbeitszimmer` in `.env` to request a brief alert from exactly one already-on Hue light that supports it; the light is never turned on for an alert.

`Guten Morgen` and `Gute Nacht` greet you; optional exact, unique Hue scene names can be configured with `COSMOBOT_MORNING_SCENE` and `COSMOBOT_NIGHT_SCENE` in `.env`. Morning weather requires a configured default location. `Starte das Lichtspiel mit der Lampe Arbeitszimmer` starts a single reaction round with a connected Cozmo cube and the named, already-on compatible Hue light; stop can interrupt the waiting phases. The new smart features and light game still need testing together with robot hardware.

## Conversation and microphone

If you say only the wake phrase, Cozmo replies “Ja?” and, in SDK mode, plays a short rising two-note cue once the microphone is open for your question. **Speak after the cue ends.** If Cozmo cannot play it, the Mac attempts a fallback tone. `Hörsignal:` logs which cue was played. The same cue marks the follow-up window of up to twelve seconds after each answer. After a longer pause, or after a recognized “Stopp”, it waits for a new wake phrase. Press Ctrl+C to exit. The revised cue still needs hardware testing.

Wake recording ends after roughly 1.2 seconds of silence. Longer pauses can still cut off a question after the wake phrase.

When local recognition suggests the wake phrase was spoken alone, Cozmo says “Ja?” while the complete recording is transcribed online. The full audio is still transcribed if the local guess was wrong, so an attached question is retained. The tone is played while the microphone is already open; cue audio is drained before speech detection starts. The tone and timing still need hardware testing.

During an AI answer, Cozmo can gesture with its head and lift while speaking. The model selects one of four bounded gestures together with its reply, without an additional AI request. Wheels are not used; gestures stop on interruption or unsafe state and are skipped on the charger, with low or unknown battery, or while carrying a cube. The SDK may reject locked animation tracks. Hardware testing is still needed.

When interrupted while speaking by `Stopp` or the wake phrase, Cozmo can briefly show an annoyed expression on its display without moving its motors. The face action finishes before Cozmo speaks again. The terminal reports when the interruption microphone opens and when a stop or wake word is recognized. This handoff still needs hardware testing.

The start scripts ask which microphone to use; Enter selects the current macOS system input, or choose a listed device number (such as your Jabra). The selected input is logged and macOS settings are unchanged. Set `COSMOBOT_MIC_DEVICE=system ./start.sh`, or set the variable to a device name or index, to skip the prompt. Noninteractive starts also use the system input unless overridden. Restart the script to choose another input; an already-open stream does not automatically follow a device change.

Brief input overflows while waiting are reported and recovered from, though some speech may be lost. If an overflow interrupts an utterance, the bot asks you to repeat it. For repeated overflows, check the selected input and system load. Input latency depends on the device and can delay recognition of “Stopp”.

During speech and explicit driving commands, say **“Stopp”** to request an interruption. Saying the wake phrase during a monitored action interrupts it; Cozmo says `Ja?`, searches a small arc for a face when safe, then asks you to repeat your request. `Stopp` can interrupt that search. This uses the Mac microphone and two local Vosk recognizers, one focused on the stop word and the other on the wake phrase. They can miss words or react to robot speech or noise; supervise the robot and do not rely on voice recognition as a safety stop. The additional stop-word recognizer and face search still need hardware testing.

For a push-to-talk session instead, run `.venv/bin/python -m cosmobot --ki openai --roboter sdk --eingabe sprache` and press Enter before each recording. Type `/ende` to exit.

## German command examples

The examples below are recognized locally. In the OpenAI SDK mode, some other direct movement requests are interpreted using an additional API call; ordinary conversation does not itself execute robot actions.

| Say after the wake phrase | Behavior |
| --- | --- |
| `fahr vor`, `fahr zurück` | Drive approximately 5 cm in the chosen direction. |
| `dreh dich nach links`, `dreh dich nach rechts` | Turn approximately 90 degrees. |
| `links`, `rechts` | Turn approximately 90 degrees in that direction. |
| `fahr nach links`, `fahr nach rechts` | Turn 90 degrees and then drive approximately 5 cm; skip the drive if stopped, the turn fails, or an unsafe state is detected. Hardware testing is still needed. |
| `dreh dich im Kreis` | Turn once in place, up to 360 degrees. |
| `tanz`, `tanz und beatboxe` | Try beatbox phrases, lift movements, and quarter-turns in parallel; retry locked SDK tracks sequentially. |
| `stampf mal` | Simulate a stomp with a frustrated expression and rhythmic head and lift movements, without driving; not on the charger. |
| `Fist Bump`, `High Five`, `gib mir ein High Five` | Invite a gentle lift movement and play the SDK fist-bump animations; hardware testing is still needed. |
| `streck dich`, `wipp mal` | Stretch the lift and head, or rock with four short alternating wheel movements; not on the charger. |
| `sing ein Kinderlied`, `spiel alle meine Entchen` | Play the melody of “Alle meine Entchen” with Cozmo's singing voice while moving its lift and head; retry locked tracks between phrases. The SDK does not sing lyrics. Hardware testing is still needed. |
| `Gabel runter` | Lower Cozmo's lift when he is not carrying a cube. |
| `fahr zur Station`, `fahr zum Dock`, `geh nach Hause` | Search for the charger, align, and attempt to back onto it. `verzieh dich` and `verpiss dich` are also recognized. |
| `was siehst du?` | Capture one camera image and send it to OpenAI for a description. |
| `wie viel Akku hast du?` | Report the voltage provided by the SDK, not a calculated percentage. |
| `lern mein Gesicht kennen` | Ask for a first name and enroll the single visible face through the SDK. `lerne mein Gesicht als Alex` is also supported. |
| `wer bin ich?`, `Gesicht scannen`, `vergiss mein Gesicht` | Ask for the locally recognized name or request deletion of the currently recognized face. Scanning does not enroll a new face. |
| `schau mich an`, `freu dich`, `sei neugierig` | Look towards a visible face or play a short expression. |
| `schimpf mal`, `sag what the fuck`, `sei ruhig`, `sei wieder lebendig` | Grumble, say the requested phrase, disable autonomous actions, or re-enable idle actions. |
| `erkunde ein bisschen`, `beende den Erkundungsmodus` | Enable or disable supervised autonomous exploration in SDK wake-word mode. |
| `merk dir, ich mag Kaffee` | Save an explicit local note. Use `was hast du dir gemerkt?` to read notes and `vergiss alles, was du dir gemerkt hast` to clear them. |
| `bring deine Würfel zum Leuchten`, `mach deine Würfel aus` | Control connected cubes. Working cube batteries are required. |

For example, `Fahr ein bisschen vor und dreh dich dann nach rechts` can be interpreted as up to three existing movement actions. Each drive remains 5 cm and each turn 90 degrees; the next action runs only after the SDK confirms success. Ambiguous, negated, conditional, or quantified requests that were not recognized locally are not executed as a plan. The model can misunderstand a request. This new flow has automated coverage but still needs hardware testing.

After a successfully completed user-requested drive or turn, Cozmo tries to face one visible person. If no face is visible, it approximately reverses the commanded turns to face its previous direction and checks again. It may miss you or see another person; multiple visible faces, low or unknown battery, unsafe robot state, interruption, or a failed movement prevent the follow-up turn. `Rückblick:` terminal messages describe the outcome. This behavior still needs hardware testing.

Before a normal answer, Cozmo attempts to orient toward one visible face. This is a one-time orientation, not continuous tracking; it does not turn while on the charger or when picked up, falling, or detecting a cliff. Off the charger, it raises its head while listening. The charger search turns in steps up to one full circle; the station must be visible to its camera and within 50 cm. Dance and beatbox have been tested successfully with Cozmo. Use a clear, level surface, stay nearby, and keep the charger connected to power.

In SDK wake-word mode, exploration is enabled at startup. While waiting for the wake phrase, CosmoBot starts the SDK's native Freeplay mode. Cozmo can drive around and interact with its environment and cubes; the app chooses the actual behaviors. Freeplay is stopped briefly about once a minute for a battery check and restarted when conditions permit. A wake phrase stops it during the recording before Cozmo answers. The iPhone or iPad running the Cozmo app remains connected for the SDK.

`Beende den Erkundungsmodus` disables exploration and Freeplay; `Erkunde ein bisschen` re-enables them. The separate idle rocking action can still move the wheels with exploration disabled. `Stopp` ends the current action and pauses autonomous actions for at least eight seconds, then they can resume when safe; the wake phrase remains available during the pause. `Sei ruhig` disables autonomous actions until `Sei wieder lebendig` restores them, leaving explicitly disabled exploration off. A restart enables exploration again. Freeplay does not start, or is stopped by background checks, on the charger, when picked up or falling, when a cliff is detected, or when the battery voltage is low or unknown. Carrying a cube alone does not stop Freeplay. Voice recognition and obstacle detection are not guaranteed: use a clear, level surface and supervise the robot. Automated tests cover Freeplay and the handoff, but hardware testing remains outstanding.

After a request such as `Erzähl mir einen Witz`, Cozmo pauses briefly and says “Ha, ha, ha!” in its voice after the AI-generated joke. `Noch einen` asks for another; laughter is skipped if the answer or pause is interrupted.

When Freeplay is not running, CosmoBot's own idle actions can hum, blink, look curious or happy, sneeze, move the head, or simulate a stomp after roughly 3–16 seconds (usually 3–10 seconds) of idle waiting. Since Cozmo has no legs, the stomp uses a frustrated expression and rhythmic head and lift movements without driving. It stays quiet during the immediate follow-up listening window and does not move motors for these actions on the charger. `Stopp` pauses autonomy temporarily; `Sei ruhig` disables it until re-enabled. The idle actions still need hardware testing.

When a face becomes visible while waiting without Freeplay, Cozmo can play a happy expression immediately. Detection is local and does not require the face to be enrolled. A cooldown and a brief absence threshold avoid constant repetitions; wake and stop can interrupt the reaction. During Freeplay the app chooses its own face reactions. Camera position and lighting affect detection, and the behavior still needs hardware testing.

While waiting, CosmoBot also enables the SDK's built-in environmental reactions, which are disabled by the SDK by default. They are stopped along with Freeplay on wake, stop, pickup, or before CosmoBot's own actions. `Freeplay:` and `Umweltreaktionen:` messages report their state; the app's chosen Freeplay actions are not individually predicted in the log. Reactions, cube play and wake recognition during them still need testing on real hardware.

Idle actions also include stretching, moving the lift, and rocking about 1 cm forward and backward four times. Rocking may slightly change Cozmo's position. These motions are skipped on the charger, when picked up, when a cliff is detected, when battery voltage is low or unknown, or when Cozmo is carrying a cube. Use a clear, level surface and supervise the robot.

Without active Freeplay, Cozmo can play CosmoBot's short sleep animation after a longer uninterrupted wait. When picked up, it stops an active motion and can respond with a frustrated face and a spoken complaint, without driving its motors. `Stopp` during this pickup reaction stops the complaint and pauses previously enabled autonomous actions, allowing Freeplay to resume after the pause and after Cozmo is safely put down. `Sei ruhig` also disables automatic pickup reactions. It reacts at most once per lift, with a brief cooldown between reactions. A reaction may be delayed during speech or an AI request. If the face animation fails, it still attempts the complaint; if that fails too, it logs the failure. These features still need further hardware testing.

For `Fist Bump` or `High Five`, Cozmo plays the SDK's fist-bump request animation. After that animation finishes, a detected lift position change within eight seconds triggers the success animation; Cozmo then lowers the lift without a technical spoken announcement. Position change is only a proxy for touch and can be missed or triggered by other movements. The feature requires a safe position off the charger, sufficient battery, and no carried cube; `Stopp` interrupts it. Lift detection has been tried on real hardware, but the revised flow still needs hardware testing.

### Following idle activity in the terminal

During Freeplay, the terminal reports `Freeplay: aktiv.` and the next battery check; the app's chosen activities are not predicted individually. Before waiting for one of CosmoBot's own idle actions, the terminal shows the planned activity and approximate delay, for example:

```text
Leerlauf: Geplant: sich strecken nach etwa 7 Sekunden ohne Ansprache; Zustand wird vorher geprüft.
Leerlauf: sich strecken …
```

The random pause starts after the preceding action finishes, so the action duration adds to the overall interval. Speech, pickup, low battery, or an unsafe state can still interrupt or prevent the planned action; the next action is selected again when appropriate. `Unterbrochen:` reports the available interruption cause, such as pickup, stop or wake word, and indicates when the cause is unknown. `Leerlauf:` and `Erkunden:` also report actions and their results, and `Hochheben:` reports the pickup reaction. `Bewegung:` reports movement starts and results, `KI:` shows when a request is being processed, and `Rückblick:` reports the attempt to face a person again.

Terminal messages include local timestamps with milliseconds. After wake detection, additional messages show when recording ends, online transcription starts and finishes, and how long transcription took. If Cozmo responds with `Ja?`, the log also reports the duration of that speech. Recording waits for a pause so a question spoken immediately after the wake phrase is included.

About every 15 seconds during wake-word listening, `Mikrofon:` reports the peak input level and whether Vosk detected any text fragments during the listening periods. This does not prove that a particular word was understood or that the microphone was open during robot actions. The diagnostic records no ambient words or audio. `Freeplay:` pause messages identify the detected reason, such as the charger, pickup, cliff or battery.

Each start also creates a private, Git-ignored log file under `.diagnostics/` and prints its path. It contains recognized speech, Cozmo's answers and SDK messages including device information; it is not deleted automatically. Remove private content and identifiers before sharing. If the file cannot be created, CosmoBot reports that and continues with terminal output only.

### Grumbling and other remarks

`Schimpf mal` makes Cozmo show a frustrated expression and say a complaint, which may include “What the fuck?”. `Sag what the fuck` triggers that phrase directly. Without active Freeplay, Cozmo may also grumble on its own after a longer wait; `Sei ruhig` disables spontaneous grumbling along with the other idle actions. If the facial animation times out, it is aborted and Cozmo still attempts the spoken complaint. Idle timeouts are logged and the conversation continues.

Cozmo may also greet a locally recognized face, comment after several successful movements or a failed movement, or say something after a long wait. These remarks are random; reactions to faces, movement, and battery warnings share a three-minute cooldown. Battery and movement failure messages remain part of the reply.

The bot checks battery voltage periodically while waiting and warns once below 3.5 V when not on the charger. This voltage threshold is not a calibrated battery percentage.

The terminal shows the current voltage and the highest sampled voltage since startup, for example `Akku: 3,80 V (nicht auf Ladestation); höchster Messwert seit Start: 4,12 V.` The maximum resets when the process restarts and is not a rated maximum or a battery percentage. The display distinguishes active charging from being on the charger without charging and reports when no reading is available.

## Privacy and data handling

- Wake-word and stop recognition run locally. After wake detection, audio is sent to OpenAI for transcription, including up to three seconds immediately before the detected wake phrase. During the follow-up window, other nearby speech or noise can also trigger a recording.
- Some non-exact, directly addressed movement requests are sent as text to OpenAI for classification in an additional API request. Returned actions are validated locally and limited to the supported short movements.
- The optional `--eingabe automatisch` mode has no wake word and sends detected ambient speech for transcription. The SDK start scripts use wake-word mode; `start-direct.sh` uses push-to-talk.
- The camera sends a single image to OpenAI only after a matching vision command. The application does not save that image as a project file or keep it in the conversation history.
- Face enrollment is an explicit command using the Cozmo SDK and is saved on the robot. Recognition can be wrong. A locally recognized name may be included in subsequent AI conversation context.
- Explicit notes are stored in the Git-ignored `.cosmobot-memory.json` with owner-only permissions; up to 20 notes are kept. They may be sent to OpenAI as context for normal AI requests. Audio, keys, models, local environments, diagnostics, and notes are ignored by Git.
- Hue commands use the paired local bridge, with credentials stored in Git-ignored `.cosmobot-hue.json`. Weather requests send the queried location and coordinates to Open-Meteo; time and date are resolved locally.
- API requests use `store=False`; the API provider's own data-handling terms still apply. The SDK worker does not receive `OPENAI_API_KEY` as an environment variable, but it runs with the same filesystem permissions as the main process.

See [Architecture](docs/ARCHITECTURE.md) for the data flow and [Troubleshooting](docs/TROUBLESHOOTING.md) for microphone, SDK, and docking help. Redact keys, network details, device identifiers, names, and private content before sharing logs.

## Optional direct Wi-Fi mode

`./start-direct.sh` uses PyCozmo and connects the Mac directly to Cozmo's Wi-Fi, without the app. A separate internet connection is still needed for OpenAI. This experimental route uses macOS speech and `ffmpeg` for the voice effect and has exhibited audio dropouts. The official SDK route is the default and is the route used for the advanced features described above.

## Testing and contributing

Run the hardware-free tests with:

```bash
.venv/bin/python -m unittest discover -s tests -v
```

Tests use fakes and do not require a robot or API key. See [Contributing](CONTRIBUTING.md) for development and hardware-test guidance. The [research notes](PLAN.md) describe the two connection approaches.

## Project layout

- `cosmobot/` contains the conversation, voice handling, personality, and SDK integration.
- `tests/` contains hardware-free tests; `docs/` covers architecture and troubleshooting.
- `start.sh` launches SDK mode; `start-direct.sh` launches the experimental direct Wi-Fi mode.

## License

Project code is available under the [MIT License](LICENSE). Dependencies, models, the Cozmo SDK, and the Cozmo app have their own licenses and terms. CosmoBot is an independent community project and is not affiliated with Anki or OpenAI; product names are used to describe compatibility.
