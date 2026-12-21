"""Write deterministic original demo PCM without any third-party recordings."""
from pathlib import Path
import struct
import wave

target = Path(__file__).resolve().parent / "demo-source.wav"
samples = []
for i in range(9600):
    # Integer-only cyclic waves; deliberately a synthetic technical fixture.
    amplitude = min(i, 120, 9599 - i)
    a = ((i % 73) - 36) * amplitude
    b = ((i % 97) - 48) * amplitude
    samples.append((a + b) // 2)
with target.open("xb") as file:
    with wave.open(file, "wb") as out:
        out.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        out.writeframes(struct.pack("<9600h", *samples))
print("Generated examples/demo-source.wav")
