import os
import sys
from pathlib import Path

import torch
from faster_whisper import WhisperModel
from modelscope import snapshot_download


def main():
    if len(sys.argv) < 3:
        print(
            "usage: transcribe_voice.py <wav_dir> <output_list> "
            "[model_size] [speaker] [model_root]"
        )
        raise SystemExit(2)

    sys.stdout.reconfigure(encoding="utf-8")
    wav_dir = Path(sys.argv[1])
    output_list = Path(sys.argv[2])
    model_size = sys.argv[3] if len(sys.argv) > 3 else "medium"
    speaker = sys.argv[4] if len(sys.argv) > 4 else "speaker"

    default_gpt_dir = Path(os.environ.get("GPT_SOVITS_DIR") or Path.cwd())
    model_root = (
        Path(sys.argv[5])
        if len(sys.argv) > 5
        else default_gpt_dir / "tools" / "asr" / "models"
    )
    model_dir = model_root / f"faster-whisper-{model_size}"

    if not (model_dir / "model.bin").exists():
        print(f"downloading faster-whisper-{model_size} from ModelScope ...")
        snapshot_download(
            "XXXXRT/faster-whisper",
            local_dir=str(model_root),
            allow_patterns=[f"faster-whisper-{model_size}/*"],
        )

    device = "cuda" if torch.cuda.is_available() else "cpu"
    print(f"loading model from {model_dir}, device={device}")
    model = WhisperModel(str(model_dir), device=device, compute_type="int8")

    files = sorted([p for p in wav_dir.glob("*.wav")])
    lines = []
    for i, path in enumerate(files, 1):
        try:
            segments, _info = model.transcribe(
                str(path),
                language="zh",
                beam_size=5,
                vad_filter=True,
                vad_parameters={"min_silence_duration_ms": 700},
            )
            text = "".join(segment.text for segment in segments).strip()
            if not text:
                text = ""
            lines.append(f"{path.resolve()}|{speaker}|ZH|{text}")
            print(f"[{i}/{len(files)}] {path.name}: {text[:80]}")
        except Exception as exc:  # noqa: BLE001
            lines.append(f"{path.resolve()}|{speaker}|ZH|")
            print(f"[{i}/{len(files)}] ERROR {path.name}: {exc}")

    output_list.parent.mkdir(parents=True, exist_ok=True)
    output_list.write_text("\n".join(lines), encoding="utf-8")
    print(f"WROTE {output_list} lines={len(lines)}")


if __name__ == "__main__":
    main()
