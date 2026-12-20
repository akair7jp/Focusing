"""切替音 switch.wav を生成する（自作のチャイム音）。"""
import math
import struct
import wave

RATE = 44100
notes = [(880.0, 0.18), (1318.5, 0.30)]  # A5 -> E6
frames = []
for freq, dur in notes:
    n = int(RATE * dur)
    for i in range(n):
        t = i / RATE
        env = math.exp(-3.0 * t / dur)
        sample = int(12000 * env * math.sin(2 * math.pi * freq * t))
        frames.append(struct.pack("<h", sample))
with wave.open("switch.wav", "wb") as w:
    w.setnchannels(1)
    w.setsampwidth(2)
    w.setframerate(RATE)
    w.writeframes(b"".join(frames))
