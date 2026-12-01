"""Robot adapters; speech synthesis is performed locally by macOS."""

from contextlib import contextmanager
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile
import wave


class ConsoleRobot:
    def say(self, text):
        print(f"Cozmo: {text}")


def speech_text(text):
    # Drop common emoji, modifiers, joiners and keycap sequences before macOS reads them aloud.
    text = re.sub(r"[#*0-9]\ufe0f?\u20e3", "", text)
    text = re.sub(
        r"[\U0001f000-\U0001faff\u2600-\u27bf\u2300-\u23ff"
        r"\u2190-\u21ff\ufe0e\ufe0f\u200d\u20e3]", "", text,
    )
    text = re.sub(r"[ \t]+([.,!?;:])", r"\1", text)
    return re.sub(r"[ \t]{2,}", " ", text).strip()


def pad_audio(source, target, lead=2.0, tail=0.8):
    with wave.open(str(source), "rb") as audio:
        params = audio.getparams()
        frames = audio.readframes(audio.getnframes())
    if params.nchannels != 1 or params.sampwidth != 2 or params.framerate != 22050:
        raise RuntimeError("Das erzeugte Sprachformat wird von Cozmo nicht unterstützt.")
    with wave.open(str(target), "wb") as padded:
        padded.setparams(params)
        padded.writeframes(b"\0\0" * round(params.framerate * lead) + frames + b"\0\0" * round(params.framerate * tail))


@contextmanager
def prioritize_audio(client, pycozmo):
    """Keep the last face on screen and avoid sending display frames during speech."""
    connection = client.conn
    original_send = connection.send
    face_enabled = client.anim_controller.procedural_face_enabled

    def send_without_display(packet):
        if not isinstance(packet, pycozmo.protocol_encoder.DisplayImage):
            original_send(packet)

    client.enable_procedural_face(False)
    connection.send = send_without_display
    try:
        yield
    finally:
        connection.send = original_send
        client.enable_procedural_face(face_enabled)


def raise_pitch(source, target, pitch, robotic=True):
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("Für den Stimmeffekt wird ffmpeg benötigt. Setze COSMOBOT_PITCH=1.0 und COSMOBOT_ROBOTIC=0 für die normale Stimme.")
    rate = round(22050 * pitch)
    filters = f"asetrate={rate},aresample=22050,atempo={22050 / rate:.8f}"
    if robotic:
        filters += ",tremolo=f=35:d=0.25"
    subprocess.run(
        [ffmpeg, "-nostdin", "-loglevel", "error", "-y", "-i", str(source),
         "-af", filters,
         "-ac", "1", "-c:a", "pcm_s16le", str(target)],
        check=True,
    )


def prepare_speech(spoken, directory):
    source = Path(directory) / "speech.aiff"
    target = Path(directory) / "speech.wav"
    cute_target = Path(directory) / "speech-cute.wav"
    padded_target = Path(directory) / "speech-padded.wav"
    voice = os.environ.get("COSMOBOT_VOICE", "Anna")
    # A leading space keeps model output from being interpreted as an option.
    subprocess.run(["/usr/bin/say", "-v", voice, "-o", str(source), " " + spoken], check=True)
    subprocess.run(
        ["/usr/bin/afconvert", "-f", "WAVE", "-d", "LEI16@22050", "-c", "1", str(source), str(target)],
        check=True,
    )
    with wave.open(str(target), "rb") as audio:
        if audio.getnframes() == 0:
            raise RuntimeError("Die macOS-Stimme hat keine Audiodaten erzeugt. Prüfe COSMOBOT_VOICE.")
    try:
        pitch = float(os.environ.get("COSMOBOT_PITCH", "1.18"))
    except ValueError as exc:
        raise RuntimeError("COSMOBOT_PITCH muss eine Zahl zwischen 1.0 und 1.5 sein.") from exc
    if not 1.0 <= pitch <= 1.5:
        raise RuntimeError("COSMOBOT_PITCH muss zwischen 1.0 und 1.5 liegen.")
    robotic = os.environ.get("COSMOBOT_ROBOTIC", "1") != "0"
    if pitch != 1.0 or robotic:
        raise_pitch(target, cute_target, pitch, robotic=robotic)
        target = cute_target
    pad_audio(target, padded_target)
    return target, padded_target


class CozmoRobot:
    def __init__(self, client, pycozmo):
        self.client = client
        self.pycozmo = pycozmo

    def say(self, text):
        print(f"Cozmo: {text}")
        spoken = speech_text(text)
        if not spoken:
            return
        with tempfile.TemporaryDirectory(prefix="cosmobot-") as temp_dir:
            target, padded_target = prepare_speech(spoken, temp_dir)
            if os.environ.get("COSMOBOT_DEBUG_AUDIO") == "1":
                print("Vergleich: zuerst der Mac, danach Cozmo.", flush=True)
                subprocess.run(["/usr/bin/afplay", str(target)], check=True)
            with prioritize_audio(self.client, self.pycozmo):
                self.client.play_audio(str(padded_target))
                self.client.wait_for(self.pycozmo.event.EvtAudioCompleted, timeout=60.0)


@contextmanager
def connect_robot():
    try:
        import pycozmo
    except ImportError as exc:
        raise RuntimeError("PyCozmo fehlt. Installiere die Projektabhängigkeiten.") from exc
    # The upstream context manager owns connection, initialization and cleanup.
    with pycozmo.connect() as client:
        client.set_volume(40000)
        yield CozmoRobot(client, pycozmo)
