# CosmoBot

[Deutsche Anleitung](README.de.md) · [Architecture](docs/ARCHITECTURE.md) · [Troubleshooting](docs/TROUBLESHOOTING.md) · [Contributing](CONTRIBUTING.md)

CosmoBot connects an Anki Cozmo to a Mac and OpenAI for German voice conversations. The Mac listens for a local wake phrase; Cozmo speaks using the official SDK and app. Cozmo itself has no microphone. The project also supports small movement commands, charger navigation, on-demand camera descriptions, local notes, and SDK face enrollment.

**Hardware status:** An earlier version was tested with an iPhone, the official SDK, voice dialogue, short movements, docking, and interruption of speech. The newer movement-stop and docking changes, camera questions, face enrollment, and automatic battery warnings have automated coverage but still need further hardware testing. Voice stopping is not a guaranteed emergency stop.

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

## Start a conversation

1. Connect the iPhone or iPad to Cozmo's Wi-Fi and to the Mac via USB.
2. Open the Cozmo app, enter its settings, swipe to the SDK page, and select **Enable SDK**.
3. Keep the app in SDK mode and run `./start.sh`.
4. Say **“Hallo Cozmo”** or **“Hey Cozmo”** followed by a question in German. Allow microphone access for the terminal if macOS asks.

If you say only the wake phrase, Cozmo replies “Ja?”; wait until the terminal shows `Ich höre jetzt zu …` before speaking. After an answer, the bot waits up to twelve seconds for another utterance. After a longer pause, or after a recognized “Stopp”, it waits for a new wake phrase. Press Ctrl+C to exit.

During speech and explicit driving commands, say **“Stopp”** to request an interruption. This uses the Mac microphone and local Vosk recognition. It can miss a word or react to robot speech or noise; supervise the robot and do not rely on voice recognition as a safety stop.

For a push-to-talk session instead, run `.venv/bin/python -m cosmobot --ki openai --roboter sdk --eingabe sprache` and press Enter before each recording. Type `/ende` to exit.

## German command examples

These commands are deliberately specific. Other wording is handled as conversation and does not necessarily perform a robot action.

| Say after the wake phrase | Behavior |
| --- | --- |
| `fahr vor`, `fahr zurück` | Drive approximately 5 cm in the chosen direction. |
| `dreh dich nach links`, `dreh dich nach rechts` | Turn approximately 90 degrees. |
| `dreh dich im Kreis` | Turn once in place, up to 360 degrees. |
| `tanz`, `tanz und beatboxe` | Try beatbox phrases, lift movements, and quarter-turns in parallel; retry locked SDK tracks sequentially. |
| `sing ein Kinderlied`, `spiel alle meine Entchen` | Play the melody of “Alle meine Entchen” with Cozmo's singing voice while moving its lift and head; retry locked tracks between phrases. The SDK does not sing lyrics. Hardware testing is still needed. |
| `Gabel runter` | Lower Cozmo's lift when he is not carrying a cube. |
| `fahr zur Station`, `fahr zum Dock`, `geh nach Hause` | Search for the charger, align, and attempt to back onto it. `verzieh dich` and `verpiss dich` are also recognized. |
| `was siehst du?` | Capture one camera image and send it to OpenAI for a description. |
| `wie viel Akku hast du?` | Report the voltage provided by the SDK, not a calculated percentage. |
| `lern mein Gesicht kennen` | Ask for a first name and enroll the single visible face through the SDK. `lerne mein Gesicht als Alex` is also supported. |
| `wer bin ich?`, `Gesicht scannen`, `vergiss mein Gesicht` | Ask for the locally recognized name or request deletion of the currently recognized face. Scanning does not enroll a new face. |
| `schau mich an`, `freu dich`, `sei neugierig` | Look towards a visible face or play a short expression. |
| `merk dir, ich mag Kaffee` | Save an explicit local note. Use `was hast du dir gemerkt?` to read notes and `vergiss alles, was du dir gemerkt hast` to clear them. |
| `bring deine Würfel zum Leuchten`, `mach deine Würfel aus` | Control connected cubes. Working cube batteries are required. |

Before a normal answer, Cozmo attempts to orient toward one visible face. This is a one-time orientation, not continuous tracking; it does not turn while on the charger or when picked up, falling, or detecting a cliff. Off the charger, it raises its head while listening. The charger search turns in steps up to one full circle; the station must be visible to its camera and within 50 cm. Dance and beatbox have been tested successfully with Cozmo. Use a clear, level surface, stay nearby, and keep the charger connected to power.

After a request such as `Erzähl mir einen Witz`, Cozmo says “Ha, ha, ha!” in its voice after the AI-generated joke. `Noch einen` asks for another; laughter is skipped if the answer is interrupted.

The bot checks battery voltage approximately once per minute while waiting and warns once below 3.5 V when not on the charger. This voltage threshold is not a calibrated battery percentage.

## Privacy and data handling

- Wake-word and stop recognition run locally. After wake detection, audio is sent to OpenAI for transcription, including up to three seconds immediately before the detected wake phrase. During the follow-up window, other nearby speech or noise can also trigger a recording.
- The optional `--eingabe automatisch` mode has no wake word and sends detected ambient speech for transcription. The supplied start scripts use wake-word mode instead.
- The camera sends a single image to OpenAI only after a matching vision command. The application does not save that image as a project file or keep it in the conversation history.
- Face enrollment is an explicit command using the Cozmo SDK and is saved on the robot. Recognition can be wrong. A locally recognized name may be included in subsequent AI conversation context.
- Explicit notes are stored in the Git-ignored `.cosmobot-memory.json` with owner-only permissions; up to 20 notes are kept. They may be sent to OpenAI as context for normal AI requests. Audio, keys, models, local environments, diagnostics, and notes are ignored by Git.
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

## License

Project code is available under the [MIT License](LICENSE). Dependencies, models, the Cozmo SDK, and the Cozmo app have their own licenses and terms. CosmoBot is an independent community project and is not affiliated with Anki or OpenAI; product names are used to describe compatibility.
