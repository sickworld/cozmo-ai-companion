"""Play a short synthetic tone on Cozmo to isolate speaker and firmware issues."""

import math
from pathlib import Path
import struct
import tempfile
import wave

from .robot import connect_robot


def create_tone(path):
    rate = 22050
    frames = bytearray()
    for index in range(rate):
        # Fade in and out to avoid clicks.
        amplitude = min(1.0, index / 2205, (rate - index - 1) / 2205)
        value = int(12000 * amplitude * math.sin(2 * math.pi * 440 * index / rate))
        frames.extend(struct.pack("<h", value))
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(1)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(frames)


def main():
    with tempfile.TemporaryDirectory(prefix="cosmobot-test-") as temp_dir:
        tone = Path(temp_dir) / "ton.wav"
        create_tone(tone)
        with connect_robot() as robot:
            print("Spiele einen kurzen Testton auf Cozmo ab …", flush=True)
            robot.client.play_audio(str(tone))
            robot.client.wait_for(robot.pycozmo.event.EvtAudioCompleted, timeout=15.0)
            print("Testton gesendet.")


if __name__ == "__main__":
    main()
