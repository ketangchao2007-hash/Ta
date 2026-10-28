"""Persistent local speech-to-text worker for Ta.

The worker keeps faster-whisper loaded between turns. Ta sends JSON requests
through stdin and receives one JSON result through stdout per request.
"""

import argparse
import json
import sys

import torch
from faster_whisper import WhisperModel


def load_model(model_path):
    if torch.cuda.is_available():
        try:
            return WhisperModel(model_path, device="cuda", compute_type="int8_float16")
        except Exception:
            pass
    return WhisperModel(model_path, device="cpu", compute_type="int8")


def transcribe(model, audio_path, language):
    segments, info = model.transcribe(
        audio_path,
        language=language,
        beam_size=5,
        vad_filter=True,
        vad_parameters={"min_silence_duration_ms": 500},
        condition_on_previous_text=False,
    )
    text = "".join(segment.text for segment in segments).strip()
    return text, info.language


def write_json(value):
    print(json.dumps(value, ensure_ascii=False), flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", required=True)
    parser.add_argument("--language", default="zh")
    args = parser.parse_args()

    model = load_model(args.model)
    write_json({"ready": True})

    for line in sys.stdin:
        try:
            request = json.loads(line)
            text, language = transcribe(
                model,
                request["audio"],
                request.get("language") or args.language,
            )
            write_json({"ok": True, "text": text, "language": language})
        except Exception as exc:
            write_json({"ok": False, "error": str(exc)})


if __name__ == "__main__":
    main()
