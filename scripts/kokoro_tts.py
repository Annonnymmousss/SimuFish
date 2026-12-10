"""Narrate one line with Kokoro, a local neural text-to-speech model.

`scripts/showcase.py --tts` calls this as `<command> <out.wav> <text>`. Kokoro
is not a project dependency (it is only for recording videos), so it lives in
its own environment:

    python3 -m venv ~/.cache/kokoro/venv
    ~/.cache/kokoro/venv/bin/pip install kokoro-onnx soundfile
    # model files (Apache-2.0), ~340 MB, from the kokoro-onnx releases:
    #   https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0
    #   kokoro-v1.0.onnx and voices-v1.0.bin  ->  ~/.cache/kokoro/

    python -m scripts.showcase demo/walkthrough.scenes.json -o demo/walkthrough.mp4 \\
        --tts "$HOME/.cache/kokoro/venv/bin/python -I scripts/kokoro_tts.py"

Set KOKORO_DIR for another model folder, KOKORO_VOICE for another voice
(default `af_heart`, the highest-rated English voice) and KOKORO_SPEED to pace it.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import soundfile
from kokoro_onnx import Kokoro


def main() -> None:
    out, text = sys.argv[1], sys.argv[2]
    models = Path(os.environ.get("KOKORO_DIR", Path.home() / ".cache" / "kokoro"))
    kokoro = Kokoro(str(models / "kokoro-v1.0.onnx"), str(models / "voices-v1.0.bin"))
    samples, rate = kokoro.create(
        text,
        voice=os.environ.get("KOKORO_VOICE", "af_heart"),
        speed=float(os.environ.get("KOKORO_SPEED", "1.0")),
        lang="en-us",
    )
    soundfile.write(out, samples, rate)


if __name__ == "__main__":
    main()
