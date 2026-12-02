# Troubleshooting

## Startup and connection

- Confirm the Cozmo app is open in SDK mode on an iPhone or iPad connected to the Mac via USB and to Cozmo's Wi-Fi. The Mac also needs internet access.
- Check Python versions: the dialogue needs Python 3.11 or newer; the older SDK was tested with Python 3.9. Install dependencies as described in the [README](../README.md).
- Run `.sdk-venv/bin/python sdk_probe.py` for an SDK connection and original-voice test. It does not intentionally drive off the charger.
- If the API does not respond, check internet access, account credit, and whether the chosen `OPENAI_MODEL` is available. The project reads `.env` only for the API key. Never share the key or file contents.

## Microphone and speech

- Allow microphone access for the terminal in macOS. Speak “Hallo Cozmo” or “Hey Cozmo” clearly near the Mac; the robot itself has no microphone.
- At startup, choose a listed microphone by number, such as a docked Jabra, or press Enter for the current macOS system default. CosmoBot logs the selected input and does not change macOS settings. Set `COSMOBOT_MIC_DEVICE=system ./start.sh`, or a device name or index, to skip the prompt. Restart to choose another input.
- A brief microphone overflow while waiting is reported and listening resumes. If an utterance was interrupted, repeat it; repeated overflows require checking the selected input, closing other demanding applications, and restarting. Stop-word recognition can be delayed by microphone latency.
- After “Ja?”, wait for `Ich höre jetzt zu …` and speak. If no `Du:` line appears, no understandable follow-up was transcribed.
- `COSMOBOT_MIC_DEBUG=1 ./start.sh` displays levels and the detection threshold without creating a diagnostic audio file. `COSMOBOT_MIC_THRESHOLD` adjusts the fixed threshold; lower values can also pick up more background noise.
- “Stopp” is recognized locally but can be masked or falsely triggered by robot speech or noise. Supervise movement and do not rely on voice stopping as an emergency stop.
- The direct PyCozmo route has experienced audio dropouts. `./start.sh` uses the official SDK and Cozmo's original voice by default.

## Camera, face, and charger

- For face enrollment, use good lighting, be the only person in view, and position your face near camera height. Off the charger Cozmo can raise its head; motors are restricted on the charger.
- `Lern mein Gesicht kennen` asks for a first name. `Wer bin ich?` reports a locally recognized name only when exactly one face is visible. Enrollment and recognition need further hardware verification.
- `Was siehst du?` requires a camera image and an image-capable model available to the API account. The image is sent to OpenAI.
- Keep the connected charger visible and within 50 cm. Terminal messages beginning `Stationssuche:` and `Andocken:` describe progress; detection or alignment can fail. The revised movement-stop and reverse docking sequence still need hardware testing.

Before sharing logs or images, redact API keys, personal information, network details, device identifiers, and other credentials.
