"""Record one fixed test sentence locally for comparison with the source audio."""

from pathlib import Path
import tempfile
import time
import wave

import sounddevice

from .robot import connect_robot, prepare_speech, prioritize_audio


def main():
    root = Path(__file__).resolve().parent.parent / ".diagnostics"
    root.mkdir(mode=0o700, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="aufnahme-", dir=root))
    text = (
        "Hallo Alex! Heute erzähle ich dir etwas über Fledermäuse. "
        "Fledermäuse sind Säugetiere, und ihre Flügel bestehen aus Haut zwischen langen Fingern. "
        "Viele Arten orientieren sich im Dunkeln mit Echoortung. "
        "Sie stoßen hohe Rufe aus und hören auf das Echo, das von Gegenständen zurückkommt. "
        "Viele Fledermäuse fressen Insekten, andere mögen Früchte oder Nektar. "
        "Ich finde diese kleinen Flugkünstler ziemlich faszinierend!"
    )
    print("Der Mac nimmt jetzt einen kurzen lokalen Audiotest auf.", flush=True)
    reference, padded = prepare_speech(text, directory)
    with wave.open(str(padded), "rb") as source:
        duration = source.getnframes() / source.getframerate()
    with connect_robot() as robot:
        rate = 16000
        samples = sounddevice.rec(int((duration + 3) * rate), samplerate=rate, channels=1, dtype="int16")
        try:
            time.sleep(0.5)
            print("Cozmo spricht den Testsatz …", flush=True)
            with prioritize_audio(robot.client, robot.pycozmo):
                robot.client.play_audio(str(padded))
                robot.client.wait_for(robot.pycozmo.event.EvtAudioCompleted, timeout=60)
            sounddevice.wait()
        finally:
            sounddevice.stop()
        with wave.open(str(directory / "aufnahme.wav"), "wb") as recording:
            recording.setnchannels(1)
            recording.setsampwidth(2)
            recording.setframerate(rate)
            recording.writeframes(samples.tobytes())
    print("Aufnahme fertig. Die Dateien liegen lokal im Diagnoseordner.")


if __name__ == "__main__":
    main()
