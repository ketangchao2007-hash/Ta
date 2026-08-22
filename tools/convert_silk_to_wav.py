import json
import sys
import tempfile
import wave
from pathlib import Path

import pysilk


def convert_one(silk_path: Path, wav_path: Path, sample_rate: int = 24000):
    with tempfile.NamedTemporaryFile(suffix=".pcm", delete=False) as tmp:
        tmp_pcm = Path(tmp.name)
    try:
        with silk_path.open("rb") as fin, tmp_pcm.open("wb") as fout:
            pysilk.decode(fin, fout, sample_rate)

        pcm = tmp_pcm.read_bytes()
        if not pcm:
            raise RuntimeError("解码后没有音频数据")

        with wave.open(str(wav_path), "wb") as wf:
            wf.setnchannels(1)
            wf.setsampwidth(2)
            wf.setframerate(sample_rate)
            wf.writeframes(pcm)
        return len(pcm)
    finally:
        tmp_pcm.unlink(missing_ok=True)


def main():
    if len(sys.argv) < 3:
        print("usage: convert_silk_to_wav.py <silk_dir> <wav_dir>")
        raise SystemExit(2)

    silk_dir = Path(sys.argv[1])
    wav_dir = Path(sys.argv[2])
    wav_dir.mkdir(parents=True, exist_ok=True)

    converted = []
    errors = []
    for silk_path in sorted(silk_dir.glob("*.silk")):
        wav_path = wav_dir / (silk_path.stem + ".wav")
        try:
            pcm_len = convert_one(silk_path, wav_path)
            converted.append(
                {
                    "source": silk_path.name,
                    "wav": wav_path.name,
                    "pcm_bytes": pcm_len,
                    "duration_seconds": round(pcm_len / 2 / 24000, 3),
                }
            )
        except Exception as exc:  # noqa: BLE001
            errors.append({"file": silk_path.name, "error": str(exc)})

    index = {
        "total": len(converted),
        "errors": errors,
        "files": converted,
    }
    (wav_dir / "转换索引.json").write_text(
        json.dumps(index, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps({"converted": len(converted), "errors": len(errors)}, ensure_ascii=False))


if __name__ == "__main__":
    main()
